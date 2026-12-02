"""Concurrent strategy fan-out with isolated worker queues."""

import asyncio
from copy import deepcopy
from collections.abc import Awaitable, Callable, Iterable

from nifty_engine.models import MarketEvent, StrategySignal
from nifty_engine.strategy import StrategyWorker

SignalHandler = Callable[[StrategySignal], Awaitable[None] | None]


class ParallelStrategyEngine:
    def __init__(self, workers: Iterable[StrategyWorker], queue_size: int = 1000) -> None:
        worker_list = list(workers)
        ids = [worker.strategy.strategy_id for worker in worker_list]
        if len(ids) != len(set(ids)):
            raise ValueError("strategy workers must have unique strategy IDs")
        if queue_size < 1:
            raise ValueError("queue_size must be positive")
        self._workers = worker_list
        self._queues = {
            worker.strategy.strategy_id: asyncio.Queue[MarketEvent | None](maxsize=queue_size)
            for worker in worker_list
        }

    @property
    def strategy_ids(self) -> tuple[str, ...]:
        return tuple(self._queues)

    async def publish(self, event: MarketEvent) -> None:
        """Give each worker a private copy of the shared market snapshot."""
        await asyncio.gather(*(queue.put(deepcopy(event)) for queue in self._queues.values()))

    async def run(self, on_signal: SignalHandler | None = None) -> None:
        """Run all strategy consumers concurrently until cancelled or stopped."""
        tasks = [
            asyncio.create_task(self._consume(worker, self._queues[worker.strategy.strategy_id],
                                               on_signal))
            for worker in self._workers
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self) -> None:
        """Ask every worker to stop after processing events already queued."""
        await asyncio.gather(*(queue.put(None) for queue in self._queues.values()))

    async def _consume(
        self, worker: StrategyWorker, queue: asyncio.Queue[MarketEvent | None],
        on_signal: SignalHandler | None,
    ) -> None:
        while True:
            event = await queue.get()
            try:
                if event is None:
                    return
                signal = worker.evaluate(event)
                if signal is not None and on_signal is not None:
                    result = on_signal(signal)
                    if asyncio.iscoroutine(result):
                        await result
            finally:
                queue.task_done()

    async def wait_until_idle(self) -> None:
        await asyncio.gather(*(queue.join() for queue in self._queues.values()))

    async def process_once(self, event: MarketEvent) -> dict[str, object]:
        """Deterministic replay/test helper; each strategy is evaluated independently."""
        results: dict[str, object] = {}
        for worker in self._workers:
            results[worker.strategy.strategy_id] = worker.evaluate(deepcopy(event))
        return results
