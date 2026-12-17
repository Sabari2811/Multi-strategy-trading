"""Selected strike's own chart must agree with the S01 setup (approved 2026-12-17).

User decision: at entry, the selected ITM option's completed 5m premium candles
must show EMA(9) above EMA(21) and the MACD(12, 26, 9) line above its signal
line. S01 always buys the option (CE for LONG, PE for SHORT), so the check is
the same "premium trending up" test on whichever leg was picked. It is a state
check, not a fresh cross.

Fail closed: the option must have its own completed candle for the spot
confirmation interval (no carry-forward) and warm indicators; otherwise the
entry is skipped.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from nifty_engine.indicators import EMA, MACD
from nifty_engine.models import Candle


class TrendResult(StrEnum):
    AGREES = "AGREES"
    NOT_TRACKED = "OPTION_TREND_NOT_TRACKED"
    NOT_WARM = "OPTION_TREND_NOT_WARM"
    NO_CANDLE = "OPTION_TREND_NO_CANDLE"
    EMA_AGAINST = "OPTION_TREND_EMA_AGAINST"
    MACD_AGAINST = "OPTION_TREND_MACD_AGAINST"


@dataclass(frozen=True, slots=True)
class OptionTrendConfig:
    fast_ema: int = 9
    slow_ema: int = 21
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    timeframe: str = "5m"
    # User 2026-12-17: "forget the MACD" -> only EMA(9) > EMA(21) is required.
    require_macd: bool = True


@dataclass(frozen=True, slots=True)
class TrendCheck:
    result: TrendResult
    ema_fast: float | None = None
    ema_slow: float | None = None
    macd: float | None = None
    signal: float | None = None

    @property
    def passed(self) -> bool:
        return self.result is TrendResult.AGREES

    def detail(self) -> dict[str, float | None]:
        return {"option_ema_fast": self.ema_fast, "option_ema_slow": self.ema_slow,
                "option_macd": self.macd, "option_macd_signal": self.signal}


@dataclass(slots=True)
class _Series:
    fast: EMA
    slow: EMA
    macd: MACD
    last_start: datetime | None = None
    values: tuple[float | None, float | None, float | None, float | None] = (
        None, None, None, None,
    )


@dataclass(slots=True)
class OptionTrendBook:
    config: OptionTrendConfig = field(default_factory=OptionTrendConfig)
    _series: dict[str, _Series] = field(default_factory=dict)

    def track(self, instrument: str) -> None:
        if instrument not in self._series:
            c = self.config
            self._series[instrument] = _Series(
                EMA(c.fast_ema), EMA(c.slow_ema), MACD(c.macd_fast, c.macd_slow, c.macd_signal)
            )

    def on_candle(self, candle: Candle) -> None:
        series = self._series.get(candle.instrument)
        if series is None or candle.timeframe != self.config.timeframe:
            return
        if series.last_start is not None and candle.timestamp <= series.last_start:
            return
        fast = series.fast.update(candle.close)
        slow = series.slow.update(candle.close)
        macd = series.macd.update(candle.close)
        series.last_start = candle.timestamp
        series.values = (fast, slow, None if macd is None else macd.macd,
                         None if macd is None else macd.signal)

    @property
    def warm_instruments(self) -> int:
        needed = 4 if self.config.require_macd else 2
        return sum(1 for s in self._series.values() if None not in s.values[:needed])

    def check(self, instrument: str, confirmation_start: datetime) -> TrendCheck:
        series = self._series.get(instrument)
        if series is None:
            return TrendCheck(TrendResult.NOT_TRACKED)
        fast, slow, macd, signal = series.values
        if series.last_start != confirmation_start:
            return TrendCheck(TrendResult.NO_CANDLE, fast, slow, macd, signal)
        needs_macd = self.config.require_macd
        if fast is None or slow is None or (needs_macd and (macd is None or signal is None)):
            return TrendCheck(TrendResult.NOT_WARM, fast, slow, macd, signal)
        if not fast > slow:
            return TrendCheck(TrendResult.EMA_AGAINST, fast, slow, macd, signal)
        if needs_macd and not macd > signal:  # type: ignore[operator]
            return TrendCheck(TrendResult.MACD_AGAINST, fast, slow, macd, signal)
        return TrendCheck(TrendResult.AGREES, fast, slow, macd, signal)
