"""Completed NSE-session candles built from validated, read-only LTP events."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from nifty_engine.models import Candle, MarketEvent

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
TIMEFRAMES = {"1m": 1, "5m": 5, "15m": 15}


class CandleBuildError(ValueError):
    """An LTP event cannot be safely incorporated into the candle stream."""


@dataclass(slots=True)
class _ActiveCandle:
    instrument: str
    timeframe: str
    start: datetime
    end: datetime
    open: float
    high: float
    low: float
    close: float

    def update(self, price: float) -> None:
        self.high = max(self.high, price)
        self.low = min(self.low, price)
        self.close = price

    def complete(self) -> Candle:
        return Candle(
            instrument=self.instrument,
            timeframe=self.timeframe,
            timestamp=self.start.astimezone(UTC),
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=None,
        )


class CandleBuilder:
    """Build 1m/5m/15m bars from LTP ticks using NSE's 09:15 IST session anchor.

    Bars are emitted only after their interval ends (on the first later tick or
    explicit close_session call). Empty intervals are not synthesized. Timestamps
    are provider-envelope timestamps, not asserted exchange trade timestamps.
    LTP-only feeds do not provide validated traded volume, so volume remains NULL.
    """

    def __init__(self) -> None:
        self._active: dict[tuple[str, str], _ActiveCandle] = {}
        self._last_timestamp: dict[str, datetime] = {}

    @staticmethod
    def _bucket(timestamp: datetime, minutes: int) -> tuple[datetime, datetime]:
        local = timestamp.astimezone(IST)
        session_start = datetime.combine(local.date(), SESSION_OPEN, tzinfo=IST)
        elapsed_seconds = (local - session_start).total_seconds()
        bucket_number = int(elapsed_seconds // (minutes * 60))
        start = session_start + timedelta(minutes=bucket_number * minutes)
        return start, start + timedelta(minutes=minutes)

    @staticmethod
    def _in_session(timestamp: datetime) -> bool:
        local_time = timestamp.astimezone(IST).time()
        return SESSION_OPEN <= local_time < SESSION_CLOSE

    @staticmethod
    def _ltp(event: MarketEvent) -> float | None:
        if event.payload.get("mode") != "ltp":
            return None
        value = event.payload.get("ltp")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CandleBuildError("LTP event is missing a numeric last traded price")
        price = float(value)
        if not isfinite(price) or price <= 0:
            raise CandleBuildError("LTP event contains a non-finite or non-positive price")
        return price

    def _complete_expired(
        self, instrument: str, timestamp: datetime
    ) -> list[Candle]:
        completed: list[Candle] = []
        for timeframe in TIMEFRAMES:
            key = (instrument, timeframe)
            active = self._active.get(key)
            if active is not None and timestamp >= active.end:
                completed.append(active.complete())
                del self._active[key]
        return completed

    def on_event(self, event: MarketEvent) -> list[Candle]:
        """Consume one event and return bars whose intervals have now completed.

        Non-LTP events are ignored. For each instrument, in-session event
        timestamps must be strictly increasing; late/equal timestamps fail closed.
        """
        if not event.instrument.strip():
            raise CandleBuildError("market event instrument is required")
        if event.timestamp.tzinfo is None or event.timestamp.utcoffset() is None:
            raise CandleBuildError("market event timestamp must be timezone-aware")

        price = self._ltp(event)
        if price is None:
            return []

        timestamp = event.timestamp.astimezone(UTC)
        previous = self._last_timestamp.get(event.instrument)
        if previous is not None and timestamp <= previous:
            raise CandleBuildError(
                f"duplicate or out-of-order LTP timestamp for {event.instrument}"
            )
        self._last_timestamp[event.instrument] = timestamp

        completed = self._complete_expired(event.instrument, timestamp)
        if not self._in_session(timestamp):
            return completed

        for timeframe, minutes in TIMEFRAMES.items():
            start, end = self._bucket(timestamp, minutes)
            key = (event.instrument, timeframe)
            active = self._active.get(key)
            if active is None:
                self._active[key] = _ActiveCandle(
                    event.instrument, timeframe, start, end,
                    price, price, price, price,
                )
            elif active.start == start:
                active.update(price)
            else:
                # A timestamp jump closes the prior observed bar only. No bars
                # are created for the intervening intervals without LTP events.
                completed.append(active.complete())
                self._active[key] = _ActiveCandle(
                    event.instrument, timeframe, start, end,
                    price, price, price, price,
                )
        return completed

    def close_session(self, session_date: date) -> list[Candle]:
        """Finalize observed bars for a session after the caller confirms its close.

        Call once the NSE session has ended. This is explicit so a temporary
        WebSocket disconnect or process shutdown cannot finalize a forming bar.
        """
        completed: list[Candle] = []
        for key, active in list(self._active.items()):
            if active.start.astimezone(IST).date() == session_date:
                completed.append(active.complete())
                del self._active[key]
        return sorted(
            completed,
            key=lambda candle: (
                candle.timestamp,
                candle.instrument,
                list(TIMEFRAMES).index(candle.timeframe),
            ),
        )
