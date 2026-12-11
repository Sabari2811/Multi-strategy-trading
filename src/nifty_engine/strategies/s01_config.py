"""Strategy 01 values approved by the user (2026-12-10), in one place.

Every value here was decided by the user in the project thread and is
recorded in docs/strategies/STRATEGY_01_VWAP_EMA_MACD.md and the decision
log. Change a value only with a recorded user decision.
"""

from datetime import time, timedelta

from nifty_engine.strategies.s01 import S01SignalConfig
from nifty_engine.strategies.s01_contract import S01ContractConfig
from nifty_engine.strategies.s01_filter import S01FilterConfig
from nifty_engine.strategies.s01_position import S01PositionConfig

S01_CAPITAL_INR = 200_000.0
NIFTY_SPOT_TOKEN = "NIDX:40000001"


def approved_signal_config() -> S01SignalConfig:
    return S01SignalConfig(spot_instrument=NIFTY_SPOT_TOKEN)


def approved_contract_config() -> S01ContractConfig:
    return S01ContractConfig(delta_threshold=0.62, max_snapshot_age=timedelta(seconds=30))


def approved_position_config() -> S01PositionConfig:
    return S01PositionConfig(
        lots_per_trade=2,
        max_trades_per_day=3,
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
    OI change since 09:20 baseline within ATM +/- 5 strikes and PCR 1.0."""
    return S01FilterConfig(
        adx_period=14,
        ema_period=21,
        adx_no_trade_below=20.0,
        adx_trend_from=25.0,
        weak_trend_reward_to_risk=2.0,
        trend_reward_to_risk=3.0,
        oi_strikes_each_side=5,
        long_min_pcr=1.0,
        oi_baseline_by=time(9, 20),
    )
