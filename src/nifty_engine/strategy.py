"""Strategy interface and isolated worker."""

from abc import ABC, abstractmethod
from typing import Any

from nifty_engine.models import MarketEvent, StrategySignal


class Strategy(ABC):
    strategy_id: str

    @abstractmethod
    def on_market_event(self, event: MarketEvent) -> StrategySignal | None:
        """Return this strategy's signal, if any. Implementations own their state."""


class StrategyWorker:
    def __init__(self, strategy: Strategy) -> None:
        self.strategy = strategy
        self.state: dict[str, Any] = {}

    def evaluate(self, event: MarketEvent) -> StrategySignal | None:
        # Each worker receives immutable event data and owns a separate state object.
        return self.strategy.on_market_event(event)
