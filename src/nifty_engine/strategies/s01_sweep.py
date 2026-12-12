"""S01 liquidity-sweep filter on the NIFTY spot signal candle.

Rule approved by the user (2026-12-12): skip the entry when the spot 5m
signal (confirmation) candle took out a key level and closed back inside it.

* LONG: the candle's high is above the previous session's high or today's
  session high so far, and its close is at or below that level.
* SHORT: the candle's low is below the previous session's low or today's
  session low so far, and its close is at or above that level.

"Today's session high/low so far" uses today's completed spot 5m candles
before the signal candle. "Previous session" is the latest earlier IST date
with spot candles. Each check can be switched off in the config, and the
whole filter is off when the strategy has no ``sweep_filter``.

Fail-closed rules (entry skipped, reason logged):

* The signal candle itself is not known -> NO_SIGNAL_CANDLE.
* No earlier candle today -> SESSION_LEVEL_UNKNOWN.
* No earlier session, or it has fewer than ``min_previous_session_candles``
  candles (a gap would hide its true high/low) -> PREVIOUS_SESSION_INCOMPLETE.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum

from nifty_engine.indicators import IST
from nifty_engine.models import Candle
from nifty_engine.strategies.s01 import Direction

FULL_SESSION_5M_CANDLES = 75  # 09:15-15:30 IST


class SweepReason(StrEnum):
    PASSED = "PASSED"
    SWEPT_PREVIOUS_SESSION_HIGH = "PREVIOUS_SESSION_HIGH_SWEPT"
    SWEPT_PREVIOUS_SESSION_LOW = "PREVIOUS_SESSION_LOW_SWEPT"
    SWEPT_SESSION_HIGH = "SESSION_HIGH_SWEPT"
    SWEPT_SESSION_LOW = "SESSION_LOW_SWEPT"
    NO_SIGNAL_CANDLE = "NO_SIGNAL_CANDLE"
    SESSION_LEVEL_UNKNOWN = "SESSION_LEVEL_UNKNOWN"
    PREVIOUS_SESSION_INCOMPLETE = "PREVIOUS_SESSION_INCOMPLETE"


@dataclass(frozen=True, slots=True)
class S01SweepConfig:
    check_previous_session: bool = True
    check_session: bool = True
    min_previous_session_candles: int = FULL_SESSION_5M_CANDLES

    def __post_init__(self) -> None:
        if not (self.check_previous_session or self.check_session):
            raise ValueError("enable at least one sweep level, or turn the filter off")
        if self.min_previous_session_candles < 1:
            raise ValueError("min_previous_session_candles must be at least 1")


@dataclass(frozen=True, slots=True)
class SweepResult:
    reason: SweepReason
    level: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None

    @property
    def passed(self) -> bool:
        return self.reason is SweepReason.PASSED

    def detail(self) -> dict[str, float | None]:
        return {"level": self.level, "high": self.high, "low": self.low, "close": self.close}


@dataclass(slots=True)
class _Day:
    candles: dict[datetime, Candle] = field(default_factory=dict)


class LiquiditySweepFilter:
    def __init__(
        self, spot_instrument: str, config: S01SweepConfig | None = None, keep_days: int = 10
    ) -> None:
        self.spot_instrument = spot_instrument
        self.config = config or S01SweepConfig()
        self.keep_days = keep_days
        self._days: dict[date, _Day] = {}

    def on_candle(self, candle: Candle) -> None:
        if candle.instrument != self.spot_instrument or candle.timeframe != "5m":
            return
        day = candle.timestamp.astimezone(IST).date()
        self._days.setdefault(day, _Day()).candles[candle.timestamp] = candle
        for old in sorted(self._days)[:-self.keep_days]:
            del self._days[old]

    def evaluate(self, direction: Direction, signal_start: datetime) -> SweepResult:
        today = signal_start.astimezone(IST).date()
        day = self._days.get(today)
        candle = day.candles.get(signal_start) if day else None
        if candle is None:
            return SweepResult(SweepReason.NO_SIGNAL_CANDLE)
        bar = {"high": candle.high, "low": candle.low, "close": candle.close}
        long = direction is Direction.LONG

        levels: list[tuple[SweepReason, float]] = []
        if self.config.check_previous_session:
            earlier = [d for d in self._days if d < today]
            previous = self._days[max(earlier)] if earlier else None
            if previous is None or (
                len(previous.candles) < self.config.min_previous_session_candles
            ):
                return SweepResult(SweepReason.PREVIOUS_SESSION_INCOMPLETE, **bar)
            prev = previous.candles.values()
            if long:
                levels.append((SweepReason.SWEPT_PREVIOUS_SESSION_HIGH, max(c.high for c in prev)))
            else:
                levels.append((SweepReason.SWEPT_PREVIOUS_SESSION_LOW, min(c.low for c in prev)))
        if self.config.check_session:
            before = [c for start, c in day.candles.items() if start < signal_start]  # type: ignore[union-attr]
            if not before:
                return SweepResult(SweepReason.SESSION_LEVEL_UNKNOWN, **bar)
            if long:
                levels.append((SweepReason.SWEPT_SESSION_HIGH, max(c.high for c in before)))
            else:
                levels.append((SweepReason.SWEPT_SESSION_LOW, min(c.low for c in before)))

        for reason, level in levels:
            swept = (
                candle.high > level and candle.close <= level
                if long
                else candle.low < level and candle.close >= level
            )
            if swept:
                return SweepResult(reason, level, **bar)
        return SweepResult(SweepReason.PASSED, **bar)
