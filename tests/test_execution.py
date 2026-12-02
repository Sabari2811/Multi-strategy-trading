from datetime import datetime, timezone

import pytest

from nifty_engine.execution import PaperExecutionEngine, SimulatedQuote
from nifty_engine.models import Side, SignalAction, StrategySignal


def signal(side=Side.BUY):
    return StrategySignal(
        strategy_id="S1", signal_id="sig-1", timestamp=datetime.now(timezone.utc),
        action=SignalAction.ENTER, reason="test", instrument="NIFTY_CE",
        side=side, quantity=1, reference_price=100, planned_max_loss_inr=100,
    )


def test_buy_fill_uses_ask_plus_slippage():
    quote = SimulatedQuote(99.0, 101.0, datetime.now(timezone.utc))
    fill = PaperExecutionEngine(slippage_bps=0).simulate_fill(signal(), quote)
    assert fill.fill_price == 101.0
    assert fill.simulated is True


def test_sell_fill_uses_bid_minus_slippage():
    quote = SimulatedQuote(99.0, 101.0, datetime.now(timezone.utc))
    fill = PaperExecutionEngine(slippage_bps=0).simulate_fill(signal(Side.SELL), quote)
    assert fill.fill_price == 99.0


def test_invalid_quote_rejected():
    with pytest.raises(ValueError):
        SimulatedQuote(102, 101, datetime.now(timezone.utc))
