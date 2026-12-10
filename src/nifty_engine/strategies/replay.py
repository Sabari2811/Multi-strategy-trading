"""Deterministic, look-ahead-free replay of completed candles and events.

Each item is delivered at its arrival time: a completed candle at the end of
its interval, a ``MarketEvent`` at its timestamp. Items must be supplied in
non-decreasing arrival order; anything out of order is rejected rather than
re-sorted, so a replay can never show a strategy data from its future. Items
go through a real ``StrategyWorker``, the same path as the live runtime.
"""

from collections.abc import Iterable
from datetime import datetime

from nifty_engine.models import Candle, MarketEvent
from nifty_engine.strategies.s01_strategy import candle_end
from nifty_engine.strategy import Strategy, StrategyWorker


class ReplayOrderError(ValueError):
    """Replay input is not in chronological arrival order."""


def arrival_time(item: Candle | MarketEvent) -> datetime:
    return candle_end(item) if isinstance(item, Candle) else item.timestamp


def replay(strategy: Strategy, items: Iterable[Candle | MarketEvent]) -> StrategyWorker:
    worker = StrategyWorker(strategy)
    last: datetime | None = None
    for item in items:
        arrived = arrival_time(item)
        if last is not None and arrived < last:
            raise ReplayOrderError(
                f"item arriving at {arrived.isoformat()} follows {last.isoformat()}"
            )
        last = arrived
        worker.evaluate(item)
    return worker
