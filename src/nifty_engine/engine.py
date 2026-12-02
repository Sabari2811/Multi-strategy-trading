"""Concurrent strategy fan-out with isolated worker queues."""

import asyncio
from collections.abc import Iterable

from nifty_engine.models import MarketEvent
from nifty_engine.strategy import StrategyWorker


class ParallelStrategyEngine:
    def __init__(self, workers: Iterable[StrategyWorker], queue_size: int = 1000) -> None:
        worker_list = list(workers)
        ids = [worker.strategy.strategy_id for worker in worker_list]
        if len(ids) != len(set(ids)):
            raise ValueError("strategy workers must have unique strategy IDs")
        if queue_size < 1:
            raise ValueError("queue_size must be positive")
        self._workers = worker_list
        self._queues = {worker.strategy.strategy_id: asyncio.Queue(maxsize=queue_size)
                        for worker in worker_list}

    @property
    def strategy_ids(self) -> tuple[str, ...]:
        return tuple(self._queues)

    async def publish(self, event: MarketEvent) -> None:
        # A distinct queue per strategy prevents one consumer from stealing another's event.
        await asyncio.gather(*(queue.put(event) for queue in self._queues.values()))

    async def process_once(self, event: MarketEvent) -> dict[str, object]:
        """Deterministic test/replay helper; each strategy is evaluated independently."""
        results: dict[str, object] = {}
        for worker in self._workers:
            results[worker.strategy.strategy_id] = worker.evaluate(event)
        return results
