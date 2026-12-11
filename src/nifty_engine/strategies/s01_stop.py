"""PROPOSED market-based ATR stop multiplier for S01 (not adopted).

The approved v1 stop is a fixed 1.5 x option ATR(14). The user asked for the
multiplier to follow market conditions; this module is the proposal, to be
compared against the fixed rule on recorded sessions before any adoption.

Rule (volatility regime from completed NIFTY spot 15m candles):

* ``ratio`` = current spot ATR(14) / median spot ATR(14) over the last
  ``lookback_candles`` completed 15m candles (about five sessions).
* ratio < 0.8 (quiet market)      -> 1.25 x option ATR
* 0.8 <= ratio <= 1.2 (normal)    -> 1.5 x option ATR (same as v1)
* ratio > 1.2 (volatile market)   -> 2.0 x option ATR

The Rs 4,000 max-loss check still applies to the wider stop, so a volatile-
market trade whose stop would risk more than that is skipped, not resized.
Not ready (fewer than ``min_history`` ATR values) means no entry: fail closed.
"""

from collections import deque
from dataclasses import dataclass, field
from statistics import median

from nifty_engine.indicators import ATR
from nifty_engine.models import Candle


@dataclass(frozen=True, slots=True)
class VolatilityStopConfig:
    atr_period: int = 14
    lookback_candles: int = 125
    min_history: int = 50
    quiet_below: float = 0.8
    volatile_above: float = 1.2
    quiet_multiplier: float = 1.25
    normal_multiplier: float = 1.5
    volatile_multiplier: float = 2.0

    def __post_init__(self) -> None:
        if not 0 < self.quiet_below < self.volatile_above:
            raise ValueError("ratio bands must satisfy 0 < quiet_below < volatile_above")
        if not 0 < self.quiet_multiplier <= self.normal_multiplier <= self.volatile_multiplier:
            raise ValueError("multipliers must be positive and ordered quiet <= normal <= volatile")
        if not 1 <= self.min_history <= self.lookback_candles:
            raise ValueError("min_history must be between 1 and lookback_candles")


@dataclass(frozen=True, slots=True)
class StopChoice:
    multiplier: float
    ratio: float
    regime: str


@dataclass(slots=True)
class VolatilityStopRule:
    spot_instrument: str
    config: VolatilityStopConfig = field(default_factory=VolatilityStopConfig)
    _atr: ATR = field(init=False)
    _history: deque[float] = field(init=False)

    def __post_init__(self) -> None:
        self._atr = ATR(self.config.atr_period)
        self._history = deque(maxlen=self.config.lookback_candles)

    @property
    def ready(self) -> bool:
        return len(self._history) >= self.config.min_history

    def on_candle(self, candle: Candle) -> None:
        if candle.instrument != self.spot_instrument or candle.timeframe != "15m":
            return
        value = self._atr.update(candle)
        if value is not None:
            self._history.append(value)

    def choose(self) -> StopChoice | None:
        if not self.ready:
            return None
        typical = median(self._history)
        if typical <= 0:
            return None
        ratio = self._history[-1] / typical
        c = self.config
        if ratio < c.quiet_below:
            return StopChoice(c.quiet_multiplier, ratio, "QUIET")
        if ratio > c.volatile_above:
            return StopChoice(c.volatile_multiplier, ratio, "VOLATILE")
        return StopChoice(c.normal_multiplier, ratio, "NORMAL")
