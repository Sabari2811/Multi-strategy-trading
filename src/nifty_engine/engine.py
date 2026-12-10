"""Concurrent strategy fan-out with isolated, bounded worker queues."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from copy import deepcopy

from nifty_engine.models import StrategySignal
from nifty_engine.strategy import StrategyWorker, WorkItem

SignalHandler = Callable[[StrategySignal], Awaitable[None] | None]


class StrategyWorkerError(RuntimeError):
    """A strategy worker failed and the shared fan-out can no longer continue."""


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
            worker.strategy.strategy_id: asyncio.Queue[WorkItem | None](maxsize=queue_size)
            for worker in worker_list
        }
        self._publish_lock = asyncio.Lock()
        self._capacity_changed = asyncio.Event()
        self._capacity_changed.set()
        self._worker_failure_event = asyncio.Event()
        self._worker_failure: BaseException | None = None
        self._worker_tasks: dict[str, asyncio.Task[None]] = {}
        self._run_started = False
        self._stopping = False

    @property
    def strategy_ids(self) -> tuple[str, ...]:
        return tuple(self._queues)

    async def publish(self, event: WorkItem) -> None:
        """Atomically enqueue a private copy of a tick or completed candle for every worker.

        If any queue is full, wait until every worker has capacity. No worker
        receives the event while another worker is still waiting for capacity.
        """
        async with self._publish_lock:
            if self._stopping:
                raise RuntimeError("strategy engine is stopping; new events are rejected")
            self._raise_if_worker_failed()

            copies = {
                strategy_id: deepcopy(event)
                for strategy_id in self._queues
            }
            await self._wait_for_capacity()
            self._raise_if_worker_failed()

            # There is no await between the capacity check and these puts.
            # The publish lock serializes all producers and stop() calls.
            for strategy_id, queue in self._queues.items():
                queue.put_nowait(copies[strategy_id])

    async def run(self, on_signal: SignalHandler | None = None) -> None:
        """Run consumers until stop() drains their queues or a worker fails."""
        if self._run_started:
            raise RuntimeError("strategy engine run() may only be called once")
        self._run_started = True

        tasks = {
            worker.strategy.strategy_id: asyncio.create_task(
                self._consume(worker, self._queues[worker.strategy.strategy_id], on_signal),
                name=f"strategy-worker-{worker.strategy.strategy_id}",
            )
            for worker in self._workers
        }
        self._worker_tasks = tasks
        for strategy_id, task in tasks.items():
            task.add_done_callback(
                lambda completed, worker_id=strategy_id: self._record_worker_exit(
                    worker_id, completed
                )
            )

        try:
            await asyncio.gather(*tasks.values())
        except Exception as exc:
            raise StrategyWorkerError(
                "strategy worker failed; market-data fan-out stopped"
            ) from exc
        finally:
            self._stopping = True
            self._capacity_changed.set()
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def stop(self) -> None:
        """Stop accepting events, then drain queued events before worker exit."""
        async with self._publish_lock:
            if self._stopping:
                return
            self._raise_if_worker_failed()
            await self._wait_for_capacity()
            self._raise_if_worker_failed()

            self._stopping = True
            for queue in self._queues.values():
                queue.put_nowait(None)

    async def _wait_for_capacity(self) -> None:
        while any(queue.full() for queue in self._queues.values()):
            self._raise_if_worker_failed()
            self._capacity_changed.clear()
            # Recheck after clearing to avoid missing a consumer notification.
            if not any(queue.full() for queue in self._queues.values()):
                break
            await self._capacity_changed.wait()
        self._raise_if_worker_failed()

    def _record_worker_exit(self, strategy_id: str, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            if not self._stopping:
                self._worker_failure = RuntimeError(
                    f"strategy worker {strategy_id} was cancelled unexpectedly"
                )
        else:
            error = task.exception()
            if error is not None:
                self._worker_failure = error
            elif not self._stopping:
                self._worker_failure = RuntimeError(
                    f"strategy worker {strategy_id} exited unexpectedly"
                )

        if self._worker_failure is not None:
            self._worker_failure_event.set()
            self._capacity_changed.set()

    def _raise_if_worker_failed(self) -> None:
        if self._worker_failure is None:
            for strategy_id, task in self._worker_tasks.items():
                if task.done() and not task.cancelled():
                    error = task.exception()
                    if error is not None:
                        self._worker_failure = error
                    elif not self._stopping:
                        self._worker_failure = RuntimeError(
                            f"strategy worker {strategy_id} exited unexpectedly"
                        )
                    if self._worker_failure is not None:
                        break

        if self._worker_failure is not None:
            raise StrategyWorkerError(
                "strategy worker failure detected; market-data fan-out stopped"
            ) from self._worker_failure

    async def _consume(
        self,
        worker: StrategyWorker,
        queue: asyncio.Queue[WorkItem | None],
        on_signal: SignalHandler | None,
    ) -> None:
        while True:
            event = await queue.get()
            self._capacity_changed.set()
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
        """Wait for all accepted events, or fail promptly if a worker fails."""
        self._raise_if_worker_failed()

        async def join_queues() -> None:
            await asyncio.gather(*(queue.join() for queue in self._queues.values()))

        join_task = asyncio.create_task(join_queues())
        failure_task = asyncio.create_task(self._worker_failure_event.wait())
        try:
            done, _ = await asyncio.wait(
                {join_task, failure_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if failure_task in done:
                self._raise_if_worker_failed()
            await join_task
            self._raise_if_worker_failed()
        finally:
            for task in (join_task, failure_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(join_task, failure_task, return_exceptions=True)

    async def process_once(self, event: WorkItem) -> dict[str, object]:
        """Deterministic replay/test helper; each strategy is evaluated independently."""
        results: dict[str, object] = {}
        for worker in self._workers:
            results[worker.strategy.strategy_id] = worker.evaluate(deepcopy(event))
        return results
