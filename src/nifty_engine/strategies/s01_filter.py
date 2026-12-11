"""Strategy 01 entry filter: market regime, direction and OI (user-approved).

Approved 2026-12-10. A confirmed setup may trade only when all three agree:

* Regime: ADX(14) on completed NIFTY spot 15m candles. ADX < 20: range, no
  trade. 20 <= ADX < 25: weak trend, reward-to-risk 1:2. ADX >= 25: trend,
  reward-to-risk 1:3.
* Direction: LONG needs the latest spot 15m close above EMA(21) and EMA(21)
  higher than one candle earlier. SHORT needs close below a falling EMA(21).
* OI: within the ATM strike +/- 5 strikes of one chain snapshot, LONG needs
  put OI added since the session baseline to exceed call OI added, and
  put/call OI ratio >= 1.0. SHORT needs call OI added to exceed put OI added,
  and the ratio <= 1.0.

Fail closed (conservative choices, documented for review):

* The 15m candle used is the newest one ending at or before the confirmation
  close, and it must end no earlier than 15 minutes before that close.
* The OI baseline is the first chain snapshot of the IST session received at
  or before ``oi_baseline_by`` (09:20 IST). Without it, the OI gate fails
  for the whole session; a late start never treats mid-day OI as the open.
* Every strike in the 11-strike window needs CE and PE OI in both the
  baseline and the current snapshot. Missing values fail the gate.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from math import isfinite

from nifty_engine.indicators import ADX, EMA, IST
from nifty_engine.models import Candle, OptionType
from nifty_engine.strategies.s01 import Direction
from nifty_engine.strategies.s01_contract import ChainSnapshot

FIFTEEN_MINUTES = timedelta(minutes=15)


class FilterReason(StrEnum):
    PASSED = "PASSED"
    REGIME_NOT_READY = "REGIME_NOT_READY"
    REGIME_STALE = "REGIME_STALE"
    REGIME_RANGE = "REGIME_RANGE"
    DIRECTION_AGAINST = "DIRECTION_AGAINST"
    OI_NO_BASELINE = "OI_NO_BASELINE"
    OI_INCOMPLETE = "OI_INCOMPLETE"
    OI_AGAINST = "OI_AGAINST"


@dataclass(frozen=True, slots=True)
class S01FilterConfig:
    adx_period: int = 14
    ema_period: int = 21
    adx_no_trade_below: float = 20.0
    adx_trend_from: float = 25.0
    weak_trend_reward_to_risk: float = 2.0
    trend_reward_to_risk: float = 3.0
    oi_strikes_each_side: int = 5
    long_min_pcr: float = 1.0
    oi_baseline_by: time = time(9, 20)

    def __post_init__(self) -> None:
        if not 0 < self.adx_no_trade_below < self.adx_trend_from:
            raise ValueError("ADX bands must satisfy 0 < no_trade_below < trend_from")
        if self.oi_strikes_each_side < 1:
            raise ValueError("oi_strikes_each_side must be at least 1")
        if not 0 < self.weak_trend_reward_to_risk <= self.trend_reward_to_risk:
            raise ValueError("reward-to-risk values must be positive and ordered")


@dataclass(frozen=True, slots=True)
class FilterResult:
    reason: FilterReason
    reward_to_risk: float | None = None
    adx: float | None = None
    close: float | None = None
    ema: float | None = None
    put_oi_added: float | None = None
    call_oi_added: float | None = None
    pcr: float | None = None

    @property
    def passed(self) -> bool:
        return self.reason is FilterReason.PASSED


@dataclass(frozen=True, slots=True)
class _Regime:
    end: datetime
    close: float
    adx: float | None
    ema: float | None
    previous_ema: float | None


class S01EntryFilter:
    def __init__(self, spot_instrument: str, config: S01FilterConfig) -> None:
        self.spot_instrument = spot_instrument
        self.config = config
        self._adx = ADX(config.adx_period)
        self._ema = EMA(config.ema_period)
        self._history: list[_Regime] = []
        self._baseline: dict[date, dict[tuple[float, OptionType], float]] = {}

    @property
    def ready(self) -> bool:
        """ADX(14) and EMA(21) on spot 15m are warm."""
        return self._adx.ready and self._ema.ready

    # ---------------------------------------------------------------- inputs

    def on_candle(self, candle: Candle) -> None:
        if candle.instrument != self.spot_instrument or candle.timeframe != "15m":
            return
        previous_ema = self._ema.value
        adx = self._adx.update(candle)
        ema = self._ema.update(candle.close)
        self._history.append(
            _Regime(candle.timestamp + FIFTEEN_MINUTES, candle.close, adx, ema, previous_ema)
        )
        del self._history[:-4]

    def on_chain(self, snapshot: ChainSnapshot) -> None:
        """Keep the session's first early snapshot as the OI baseline."""
        local = snapshot.received_at.astimezone(IST)
        if local.time() > self.config.oi_baseline_by or local.date() in self._baseline:
            return
        oi = {
            (q.strike, q.option_type): q.oi
            for q in snapshot.quotes
            if q.oi is not None
        }
        if oi:
            self._baseline[local.date()] = oi

    # ---------------------------------------------------------------- gate

    def evaluate(
        self, direction: Direction, closed_at: datetime, snapshot: ChainSnapshot
    ) -> FilterResult:
        regime = next((r for r in reversed(self._history) if r.end <= closed_at), None)
        if regime is None or regime.adx is None or regime.ema is None or regime.previous_ema is None:
            return FilterResult(FilterReason.REGIME_NOT_READY)
        if regime.end < closed_at - FIFTEEN_MINUTES:
            return FilterResult(FilterReason.REGIME_STALE, adx=regime.adx)

        cfg = self.config
        base = {"adx": regime.adx, "close": regime.close, "ema": regime.ema}
        if regime.adx < cfg.adx_no_trade_below:
            return FilterResult(FilterReason.REGIME_RANGE, **base)
        rr = cfg.trend_reward_to_risk if regime.adx >= cfg.adx_trend_from else (
            cfg.weak_trend_reward_to_risk
        )

        rising = regime.ema > regime.previous_ema
        falling = regime.ema < regime.previous_ema
        if direction is Direction.LONG:
            aligned = regime.close > regime.ema and rising
        else:
            aligned = regime.close < regime.ema and falling
        if not aligned:
            return FilterResult(FilterReason.DIRECTION_AGAINST, **base)

        oi = self._oi_view(snapshot)
        if isinstance(oi, FilterReason):
            return FilterResult(oi, **base)
        put_added, call_added, pcr = oi
        oi_values = {"put_oi_added": put_added, "call_oi_added": call_added, "pcr": pcr}
        if direction is Direction.LONG:
            ok = put_added > call_added and pcr >= cfg.long_min_pcr
        else:
            ok = call_added > put_added and pcr <= cfg.long_min_pcr
        if not ok:
            return FilterResult(FilterReason.OI_AGAINST, **base, **oi_values)
        return FilterResult(FilterReason.PASSED, rr, **base, **oi_values)

    def _oi_view(self, snapshot: ChainSnapshot) -> tuple[float, float, float] | FilterReason:
        baseline = self._baseline.get(snapshot.received_at.astimezone(IST).date())
        if baseline is None:
            return FilterReason.OI_NO_BASELINE
        spot = snapshot.underlying_price
        strikes = sorted({q.strike for q in snapshot.quotes})
        if spot is None or not strikes:
            return FilterReason.OI_INCOMPLETE
        atm_index = min(range(len(strikes)), key=lambda i: (abs(strikes[i] - spot), strikes[i]))
        k = self.config.oi_strikes_each_side
        if atm_index - k < 0 or atm_index + k >= len(strikes):
            return FilterReason.OI_INCOMPLETE
        window = strikes[atm_index - k: atm_index + k + 1]

        current = {
            (q.strike, q.option_type): q.oi for q in snapshot.quotes if q.oi is not None
        }
        totals = {OptionType.CE: [0.0, 0.0], OptionType.PE: [0.0, 0.0]}  # [now, added]
        for strike in window:
            for side in (OptionType.CE, OptionType.PE):
                now, then = current.get((strike, side)), baseline.get((strike, side))
                if now is None or then is None:
                    return FilterReason.OI_INCOMPLETE
                totals[side][0] += now
                totals[side][1] += now - then
        call_now = totals[OptionType.CE][0]
        if call_now <= 0:
            return FilterReason.OI_INCOMPLETE
        pcr = totals[OptionType.PE][0] / call_now
        if not isfinite(pcr):
            return FilterReason.OI_INCOMPLETE
        return totals[OptionType.PE][1], totals[OptionType.CE][1], pcr
