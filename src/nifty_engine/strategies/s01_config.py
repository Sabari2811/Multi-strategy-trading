"""Strategy 01 values approved by the user (2026-12-10), in one place.

Every value here was decided by the user in the project thread and is
recorded in docs/strategies/STRATEGY_01_VWAP_EMA_MACD.md and the decision
log. Change a value only with a recorded user decision.
"""

from datetime import time, timedelta

from nifty_engine.strategies.s01 import S01SignalConfig
from nifty_engine.strategies.s01_contract import S01ContractConfig
from nifty_engine.strategies.s01_filter import S01FilterConfig
from nifty_engine.strategies.s01_option_trend import OptionTrendConfig
from nifty_engine.strategies.s01_position import S01PositionConfig
from nifty_engine.strategies.s01_sweep import S01SweepConfig
from nifty_engine.strategies.s01_volume import S01VolumeConfig

S01_CAPITAL_INR = 200_000.0
NIFTY_SPOT_TOKEN = "NIDX:40000001"


def approved_signal_config() -> S01SignalConfig:
    """User 2026-12-17: MACD dropped; the spot EMA 9/21 cross confirms on its own."""
    return S01SignalConfig(spot_instrument=NIFTY_SPOT_TOKEN, require_macd=False)


def approved_contract_config() -> S01ContractConfig:
    return S01ContractConfig(delta_threshold=0.62, max_snapshot_age=timedelta(seconds=30))


def approved_position_config() -> S01PositionConfig:
    return S01PositionConfig(
        lots_per_trade=2,
        max_trades_per_day=None,  # user 2026-12-18: no daily trade limit
        atr_stop_multiplier=1.5,
        reward_to_risk=3.0,
        forced_exit_time=time(15, 10),
        earliest_entry_time=time(9, 30),
        cooldown=timedelta(minutes=5),
        fees_per_order_inr=20.0,
        max_loss_per_trade_inr=4_000.0,
    )


def approved_filter_config() -> S01FilterConfig:
    """ADX(14) 15m bands 20/25 -> no trade / 1:2 / 1:3; 15m EMA(21) direction;
    OI change over the last 30 minutes (user 2026-12-17, replaced the 09:20
    baseline) within ATM +/- 5 strikes and PCR 1.0."""
    return S01FilterConfig(
        adx_period=14,
        ema_period=21,
        adx_no_trade_below=20.0,
        adx_trend_from=25.0,
        weak_trend_reward_to_risk=2.0,
        trend_reward_to_risk=3.0,
        oi_strikes_each_side=5,
        long_min_pcr=1.0,
        oi_lookback=timedelta(minutes=30),
        oi_lookback_tolerance=timedelta(minutes=5),
    )


def approved_volume_config() -> S01VolumeConfig:
    """User 2026-12-12: selected option's signal 5m candle volume must be at
    least 1.5x the average of its previous 20 completed 5m candles."""
    return S01VolumeConfig(multiplier=1.5, lookback=20)


# User 2026-12-12: liquidity-sweep filter approved as a toggle, to be compared
# on and off in replay before it is trusted.
SWEEP_FILTER_ENABLED = True


def approved_sweep_config() -> S01SweepConfig:
    """Skip when the spot signal candle took out the previous session's or
    today's high (longs) / low (shorts) and closed back inside it."""
    return S01SweepConfig(check_previous_session=True, check_session=True)


def approved_option_trend_config() -> OptionTrendConfig:
    """User 2026-12-17: at entry the selected strike's own 5m chart must show
    EMA(9) > EMA(21) (state, not a fresh cross). MACD dropped the same day."""
    return OptionTrendConfig(fast_ema=9, slow_ema=21, require_macd=False)
