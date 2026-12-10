"""Strategy interface and isolated worker."""

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

from nifty_engine.models import Candle, MarketEvent, StrategySignal

WorkItem = MarketEvent | Candle


class Strategy(ABC):
    strategy_id: str

    @abstractmethod
    def on_market_event(self, event: MarketEvent) -> StrategySignal | None:
        """Return this strategy's signal, if any. Implementations own their state."""

    def on_candle(self, candle: Candle) -> StrategySignal | None:
        """Receive one completed candle. Strategies that use candles override this.

        Only completed candles are ever delivered: the shared builder emits a
        candle after its interval has ended, never a forming bar.
        """
        return None


class StrategyWorker:
    def __init__(self, strategy: Strategy) -> None:
        self.strategy = strategy
        self.state: dict[str, Any] = {}
        # Per-worker high-water mark of delivered candle starts, keyed by
        # (instrument, timeframe). Owned by this worker only.
        self._last_candle_start: dict[tuple[str, str], datetime] = {}
        self.duplicate_candles_ignored = 0

    def evaluate(self, item: WorkItem) -> StrategySignal | None:
        # Each worker receives a private copy and owns a separate state object.
        if isinstance(item, Candle):
            return self._evaluate_candle(item)
        return self.strategy.on_market_event(item)

    def _evaluate_candle(self, candle: Candle) -> StrategySignal | None:
        """Deliver each (instrument, timeframe, start) at most once, in order.

        A repeated or older candle key is ignored rather than re-evaluated, so a
        duplicate delivery (for example a replay overlap) cannot trigger a second
        signal. The count of ignored candles is kept for audit.
        """
        key = (candle.instrument, candle.timeframe)
        previous = self._last_candle_start.get(key)
        if previous is not None and candle.timestamp <= previous:
            self.duplicate_candles_ignored += 1
            return None
        self._last_candle_start[key] = candle.timestamp
        return self.strategy.on_candle(candle)
