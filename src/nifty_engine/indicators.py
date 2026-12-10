"""Incremental, fail-closed technical indicators on completed candles.

Every indicator returns ``None`` until it has enough completed inputs. Callers
must treat ``None`` as "not ready" and skip any decision that needs it; no
indicator substitutes a guessed value.

Conventions (documented so tests and reviews can check them):

* EMA(n): seeded with the simple average of the first n inputs, then
  ``ema = prev + alpha * (x - prev)`` with ``alpha = 2 / (n + 1)``.
* MACD(fast, slow, signal): ``macd = EMA(fast) - EMA(slow)``; the signal line is
  an EMA(signal) of MACD values, started once MACD exists. Ready once the
  signal line exists (``slow + signal - 1`` inputs for the defaults: 34).
* ATR(n): Wilder's average true range. The first candle's true range is
  ``high - low``; later ones use the previous close. ATR is seeded with the
  simple average of the first n true ranges, then Wilder smoothing
  ``atr = (prev * (n - 1) + tr) / n``.
* Session VWAP: typical price ``(high + low + close) / 3`` weighted by candle
  volume, reset at each NSE session date (Asia/Kolkata). A candle with unknown
  volume makes VWAP unavailable for the rest of that session; volume is never
  assumed.
"""

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from zoneinfo import ZoneInfo

from nifty_engine.models import Candle

IST = ZoneInfo("Asia/Kolkata")


class IndicatorInputError(ValueError):
    """An input cannot be safely incorporated into an indicator."""


def _finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IndicatorInputError(f"{name} must be a number")
    number = float(value)
    if not isfinite(number):
        raise IndicatorInputError(f"{name} must be finite")
    return number


def _period(value: int, name: str = "period") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


class EMA:
    def __init__(self, period: int) -> None:
        self.period = _period(period)
        self._alpha = 2 / (self.period + 1)
        self._seed: list[float] = []
        self.value: float | None = None

    @property
    def ready(self) -> bool:
        return self.value is not None

    def update(self, x: float) -> float | None:
        x = _finite(x, "EMA input")
        if self.value is None:
            self._seed.append(x)
            if len(self._seed) == self.period:
                self.value = sum(self._seed) / self.period
                self._seed.clear()
        else:
            self.value = self.value + self._alpha * (x - self.value)
        return self.value


@dataclass(frozen=True, slots=True)
class MACDValue:
    macd: float
    signal: float

    @property
    def histogram(self) -> float:
        return self.macd - self.signal


class MACD:
    def __init__(self, fast: int = 12, slow: int = 26, signal: int = 9) -> None:
        if _period(fast, "fast") >= _period(slow, "slow"):
            raise ValueError("MACD fast period must be shorter than slow period")
        self._fast = EMA(fast)
        self._slow = EMA(slow)
        self._signal = EMA(_period(signal, "signal"))
        self.value: MACDValue | None = None

    @property
    def ready(self) -> bool:
        return self.value is not None

    def update(self, x: float) -> MACDValue | None:
        fast = self._fast.update(x)
        slow = self._slow.update(x)
        if fast is None or slow is None:
            return None
        macd = fast - slow
        signal = self._signal.update(macd)
        if signal is None:
            return None
        self.value = MACDValue(macd=macd, signal=signal)
        return self.value


class _CandleSequence:
    """Rejects candles that are not strictly increasing for one series."""

    def __init__(self) -> None:
        self._series: tuple[str, str] | None = None
        self._last: datetime | None = None

    def check(self, candle: Candle) -> None:
        series = (candle.instrument, candle.timeframe)
        if self._series is None:
            self._series = series
        elif series != self._series:
            raise IndicatorInputError(
                f"indicator is bound to {self._series}, got {series}"
            )
        if self._last is not None and candle.timestamp <= self._last:
            raise IndicatorInputError("candle timestamps must be strictly increasing")
        self._last = candle.timestamp


class ATR:
    def __init__(self, period: int = 14) -> None:
        self.period = _period(period)
        self._sequence = _CandleSequence()
        self._previous_close: float | None = None
        self._seed: list[float] = []
        self.value: float | None = None

    @property
    def ready(self) -> bool:
        return self.value is not None

    def update(self, candle: Candle) -> float | None:
        self._sequence.check(candle)
        if self._previous_close is None:
            true_range = candle.high - candle.low
        else:
            true_range = max(
                candle.high - candle.low,
                abs(candle.high - self._previous_close),
                abs(candle.low - self._previous_close),
            )
        self._previous_close = candle.close
        if self.value is None:
            self._seed.append(true_range)
            if len(self._seed) == self.period:
                self.value = sum(self._seed) / self.period
                self._seed.clear()
        else:
            self.value = (self.value * (self.period - 1) + true_range) / self.period
        return self.value


class SessionVWAP:
    def __init__(self) -> None:
        self._sequence = _CandleSequence()
        self._session: date | None = None
        self._price_volume = 0.0
        self._volume = 0.0
        self._volume_missing = False
        self.value: float | None = None

    @property
    def ready(self) -> bool:
        return self.value is not None

    def update(self, candle: Candle) -> float | None:
        self._sequence.check(candle)
        session = candle.timestamp.astimezone(IST).date()
        if session != self._session:
            self._session = session
            self._price_volume = 0.0
            self._volume = 0.0
            self._volume_missing = False
            self.value = None

        if candle.volume is None:
            self._volume_missing = True
        if self._volume_missing:
            self.value = None
            return None

        typical = (candle.high + candle.low + candle.close) / 3
        self._price_volume += typical * candle.volume
        self._volume += candle.volume
        self.value = self._price_volume / self._volume if self._volume > 0 else None
        return self.value


class CrossDetector:
    """Report when ``a - b`` changes sign, ignoring touches at exactly zero.

    Returns +1 when a moves above b, -1 when a moves below b, and 0 otherwise.
    The first observed side never counts as a cross. A touch (``a == b``)
    keeps the last side, so ``below -> equal -> above`` is one upward cross and
    ``above -> equal -> above`` is none.
    """

    def __init__(self) -> None:
        self._side = 0

    def update(self, a: float, b: float) -> int:
        diff = _finite(a, "cross input a") - _finite(b, "cross input b")
        side = (diff > 0) - (diff < 0)
        if side == 0:
            return 0
        previous, self._side = self._side, side
        if previous == 0 or previous == side:
            return 0
        return side


class ADX:
    """Wilder's ADX(n) on completed candles of one series.

    From the second candle: +DM, -DM and true range. Their Wilder sums are
    seeded with the plain sum of the first n values, then
    ``sum = sum - sum / n + value``. ``DI = 100 * DM_sum / TR_sum``;
    ``DX = 100 * |+DI - -DI| / (+DI + -DI)`` (0 when both are 0). ADX is the
    mean of the first n DX values, then Wilder-smoothed. For n = 14 it is ready
    on the 28th candle.
    """

    def __init__(self, period: int = 14) -> None:
        self.period = _period(period)
        self._sequence = _CandleSequence()
        self._previous: Candle | None = None
        self._seed: list[tuple[float, float, float]] = []
        self._sums: tuple[float, float, float] | None = None  # +DM, -DM, TR
        self._dx_seed: list[float] = []
        self.plus_di: float | None = None
        self.minus_di: float | None = None
        self.value: float | None = None

    @property
    def ready(self) -> bool:
        return self.value is not None

    def update(self, candle: Candle) -> float | None:
        self._sequence.check(candle)
        previous, self._previous = self._previous, candle
        if previous is None:
            return None

        up = candle.high - previous.high
        down = previous.low - candle.low
        plus_dm = up if up > down and up > 0 else 0.0
        minus_dm = down if down > up and down > 0 else 0.0
        true_range = max(
            candle.high - candle.low,
            abs(candle.high - previous.close),
            abs(candle.low - previous.close),
        )

        n = self.period
        if self._sums is None:
            self._seed.append((plus_dm, minus_dm, true_range))
            if len(self._seed) < n:
                return None
            self._sums = tuple(sum(values) for values in zip(*self._seed, strict=True))
            self._seed.clear()
        else:
            self._sums = tuple(
                total - total / n + value
                for total, value in zip(self._sums, (plus_dm, minus_dm, true_range), strict=True)
            )

        plus_sum, minus_sum, tr_sum = self._sums
        if tr_sum <= 0:
            self.plus_di = self.minus_di = 0.0
        else:
            self.plus_di = 100 * plus_sum / tr_sum
            self.minus_di = 100 * minus_sum / tr_sum
        di_total = self.plus_di + self.minus_di
        dx = 0.0 if di_total == 0 else 100 * abs(self.plus_di - self.minus_di) / di_total

        if self.value is None:
            self._dx_seed.append(dx)
            if len(self._dx_seed) == n:
                self.value = sum(self._dx_seed) / n
                self._dx_seed.clear()
        else:
            self.value = (self.value * (n - 1) + dx) / n
        return self.value
