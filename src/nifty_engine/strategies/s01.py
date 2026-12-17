"""Strategy 01 setup detection: EMA(9/21) cross, then MACD confirmation.

This module turns completed NIFTY spot 5-minute candles into setup events. It
does not pick a contract, size a position or simulate a fill; those are later
steps. A CONFIRMED event means "the confirmation candle has closed"; any paper
entry must use the next eligible quote, never this candle's close.

Rules (S01 spec plus the user's 2026-12-10 decisions):

* An EMA(9)/EMA(21) cross starts a pending setup in the cross direction.
* The MACD line must then cross its signal line in the same direction on one
  of the next ``confirmation_window`` (3) completed candles. A MACD cross on
  the same candle as the EMA cross does not confirm.
* If no confirming MACD cross arrives within the window, the setup expires.
* An opposite EMA cross while pending cancels the setup and starts a new one
  in the new direction.
* Only the first same-direction MACD cross confirms; the setup is then
  consumed. A MACD cross against the setup direction is ignored.
* VWAP is not part of the v1 signal (the NIFTY index has no traded volume).
* ``require_macd=False`` (user decision 2026-12-17, the approved config): an
  EMA cross confirms on its own candle's close; MACD is ignored.

Fail-closed handling, chosen as the conservative option:

* Nothing happens until EMA(21) and MACD(12,26,9) are both warm.
* A pending setup is cancelled at a new IST session; indicators carry over.
* A missing 5-minute interval inside a session cancels a pending setup, and
  crosses observed on the candle after the gap are not acted on.
* Duplicate or older candles are rejected.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from nifty_engine.indicators import EMA, IST, MACD, CrossDetector, MACDValue
from nifty_engine.models import Candle


class Direction(StrEnum):
    LONG = "LONG"  # bullish: buy a CE
    SHORT = "SHORT"  # bearish: buy a PE


class S01EventKind(StrEnum):
    SETUP_STARTED = "SETUP_STARTED"
    CONFIRMED = "CONFIRMED"
    EXPIRED = "EXPIRED"
    CANCELLED_OPPOSITE_CROSS = "CANCELLED_OPPOSITE_CROSS"
    CANCELLED_SESSION_CHANGE = "CANCELLED_SESSION_CHANGE"
    CANCELLED_DATA_GAP = "CANCELLED_DATA_GAP"


@dataclass(frozen=True, slots=True)
class S01Event:
    kind: S01EventKind
    direction: Direction
    candle_start: datetime
    setup_started_at: datetime
    candles_after_setup: int


@dataclass(frozen=True, slots=True)
class S01SignalConfig:
    spot_instrument: str
    timeframe: str = "5m"
    ema_fast: int = 9
    ema_slow: int = 21
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    confirmation_window: int = 3
    # User 2026-12-17: "forget the MACD". When False, an EMA cross confirms the
    # setup on its own candle's close and MACD plays no part.
    require_macd: bool = True

    def __post_init__(self) -> None:
        if not self.spot_instrument.strip():
            raise ValueError("spot_instrument is required")
        if self.timeframe != "5m":
            raise ValueError("S01 signals are defined on 5m candles only")
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be shorter than ema_slow")
        if self.confirmation_window < 1:
            raise ValueError("confirmation_window must be at least 1")


@dataclass(slots=True)
class _Pending:
    direction: Direction
    started_at: datetime
    candles_after: int = 0


def _direction(cross: int) -> Direction:
    return Direction.LONG if cross > 0 else Direction.SHORT


class S01SetupTracker:
    """Pure setup state machine driven by per-candle cross results.

    ``ema_cross`` and ``macd_cross`` are +1 (up), -1 (down) or 0 for the
    completed candle starting at ``candle_start``.
    """

    def __init__(self, confirmation_window: int = 3, require_macd: bool = True) -> None:
        if confirmation_window < 1:
            raise ValueError("confirmation_window must be at least 1")
        self.confirmation_window = confirmation_window
        self.require_macd = require_macd
        self.pending: _Pending | None = None

    def cancel(self, kind: S01EventKind, candle_start: datetime) -> list[S01Event]:
        if self.pending is None:
            return []
        event = self._event(kind, candle_start)
        self.pending = None
        return [event]

    def step(self, ema_cross: int, macd_cross: int, candle_start: datetime) -> list[S01Event]:
        if ema_cross not in (-1, 0, 1) or macd_cross not in (-1, 0, 1):
            raise ValueError("cross values must be -1, 0 or 1")
        events: list[S01Event] = []

        if ema_cross != 0:
            if self.pending is not None:
                self.pending.candles_after += 1
                events.extend(self.cancel(S01EventKind.CANCELLED_OPPOSITE_CROSS, candle_start))
            self.pending = _Pending(_direction(ema_cross), candle_start)
            # A MACD cross on the EMA-cross candle does not confirm.
            events.append(self._event(S01EventKind.SETUP_STARTED, candle_start))
            if not self.require_macd:
                # EMA-only mode: the cross candle's close is the confirmation.
                events.append(self._event(S01EventKind.CONFIRMED, candle_start))
                self.pending = None
            return events

        if self.pending is None:
            return events

        self.pending.candles_after += 1
        if macd_cross != 0 and _direction(macd_cross) is self.pending.direction:
            events.append(self._event(S01EventKind.CONFIRMED, candle_start))
            self.pending = None
        elif self.pending.candles_after >= self.confirmation_window:
            events.append(self._event(S01EventKind.EXPIRED, candle_start))
            self.pending = None
        return events

    def _event(self, kind: S01EventKind, candle_start: datetime) -> S01Event:
        assert self.pending is not None
        return S01Event(
            kind=kind,
            direction=self.pending.direction,
            candle_start=candle_start,
            setup_started_at=self.pending.started_at,
            candles_after_setup=self.pending.candles_after,
        )


class S01SignalEngine:
    """Feeds completed spot 5m candles through indicators into the tracker."""

    def __init__(self, config: S01SignalConfig) -> None:
        self.config = config
        self._ema_fast = EMA(config.ema_fast)
        self._ema_slow = EMA(config.ema_slow)
        self._macd = MACD(config.macd_fast, config.macd_slow, config.macd_signal)
        self._ema_cross = CrossDetector()
        self._macd_cross = CrossDetector()
        self.tracker = S01SetupTracker(config.confirmation_window, config.require_macd)
        self._last_start: datetime | None = None
        self._interval = timedelta(minutes=5)
        self._macd_last: MACDValue | None = None

    @property
    def macd_state(self) -> tuple[float, float] | None:
        """Latest spot (MACD line, signal), or None while MACD is not warm."""
        value = self._macd_last
        return None if value is None else (value.macd, value.signal)

    @property
    def ready(self) -> bool:
        """EMA(21) (and MACD(12,26,9) when required) are warm, so setups can be detected."""
        return self._ema_slow.ready and (self._macd.ready or not self.config.require_macd)

    def on_candle(self, candle: Candle) -> list[S01Event]:
        if candle.instrument != self.config.spot_instrument:
            return []
        if candle.timeframe != self.config.timeframe:
            return []

        start = candle.timestamp
        previous = self._last_start
        if previous is not None and start <= previous:
            raise ValueError("S01 received a duplicate or older spot candle")
        self._last_start = start

        events: list[S01Event] = []
        gap = False
        if previous is not None:
            if start.astimezone(IST).date() != previous.astimezone(IST).date():
                events += self.tracker.cancel(S01EventKind.CANCELLED_SESSION_CHANGE, start)
            elif start - previous != self._interval:
                gap = True
                events += self.tracker.cancel(S01EventKind.CANCELLED_DATA_GAP, start)

        fast = self._ema_fast.update(candle.close)
        slow = self._ema_slow.update(candle.close)
        macd = self._macd.update(candle.close)
        self._macd_last = macd
        if fast is None or slow is None or (macd is None and self.config.require_macd):
            return events

        ema_cross = self._ema_cross.update(fast, slow)
        macd_cross = 0 if macd is None else self._macd_cross.update(macd.macd, macd.signal)
        if not self.config.require_macd:
            macd_cross = 0
        if gap:
            return events
        return events + self.tracker.step(ema_cross, macd_cross, start)
