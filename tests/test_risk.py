from datetime import UTC, datetime

from nifty_engine.config import StrategyConfig
from nifty_engine.models import Side, SignalAction, StrategySignal
from nifty_engine.risk import RiskGuard


def make_signal(**overrides):
    values = {
        "strategy_id": "S1",
        "signal_id": "sig-1",
        "timestamp": datetime.now(UTC),
        "action": SignalAction.ENTER,
        "reason": "test",
        "instrument": "NIFTY_TEST_CE",
        "side": Side.BUY,
        "quantity": 1,
        "reference_price": 100.0,
        "planned_max_loss_inr": 500.0,
    }
    values.update(overrides)
    return StrategySignal(**values)


def test_accepts_within_strategy_risk_limit():
    guard = RiskGuard((StrategyConfig("S1", True, 10_000, 1_000),))
    assert guard.check(make_signal()).accepted


def test_rejects_signal_over_strategy_risk_limit():
    guard = RiskGuard((StrategyConfig("S1", True, 10_000, 1_000),))
    decision = guard.check(make_signal(planned_max_loss_inr=1_001))
    assert not decision.accepted
    assert decision.reason == "per_trade_risk_limit_exceeded"


def test_disabled_strategy_is_rejected():
    guard = RiskGuard((StrategyConfig("S1", False, 10_000, 1_000),))
    assert guard.check(make_signal()).reason == "strategy_disabled"


def test_unknown_strategy_is_rejected():
    guard = RiskGuard(())
    assert guard.check(make_signal()).reason == "unknown_strategy"
