"""Paper-only execution simulator. No broker integration exists in this package."""

from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from nifty_engine.models import PaperFill, Side, StrategySignal


@dataclass(frozen=True, slots=True)
class SimulatedQuote:
    bid: float
    ask: float
    timestamp: datetime

    def __post_init__(self) -> None:
        if self.bid <= 0 or self.ask <= 0 or self.ask < self.bid:
            raise ValueError("quote must have positive, non-crossed bid/ask")


class PaperExecutionEngine:
    def __init__(self, slippage_bps: float = 5.0) -> None:
        if slippage_bps < 0:
            raise ValueError("slippage_bps cannot be negative")
        self.slippage_bps = slippage_bps

    def simulate_fill(self, signal: StrategySignal, quote: SimulatedQuote) -> PaperFill:
        if signal.action.value != "ENTER" or signal.side is None:
            raise ValueError("only entry signals with a side can be filled")
        if signal.quantity <= 0:
            raise ValueError("quantity must be positive")

        mid = (quote.bid + quote.ask) / 2
        half_spread = (quote.ask - quote.bid) / 2
        slip = mid * self.slippage_bps / 10_000
        price = mid + half_spread + slip if signal.side is Side.BUY else mid - half_spread - slip
        price = max(price, 0.01)
        return PaperFill(
            fill_id=str(uuid4()),
            strategy_id=signal.strategy_id,
            signal_id=signal.signal_id,
            timestamp=quote.timestamp,
            instrument=signal.instrument,
            side=signal.side,
            quantity=signal.quantity,
            fill_price=round(price, 4),
            simulated=True,
        )
