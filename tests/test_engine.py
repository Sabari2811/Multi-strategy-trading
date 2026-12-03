import asyncio
from datetime import UTC, datetime

import pytest

from nifty_engine.engine import ParallelStrategyEngine, StrategyWorkerError
from nifty_engine.models import MarketEvent, SignalAction, StrategySignal
from nifty_engine.strategy import Strategy, StrategyWorker


class CountingStrategy(Strategy):
    def __init__(self, strategy_id):
        self.strategy_id = strategy_id
        self.seen = []

    def on_market_event(self, event):
        self.seen.append(event.event_id)
        return StrategySignal(
            strategy_id=self.strategy_id,
            signal_id=f"{self.strategy_id}-{event.event_id}",
            timestamp=event.timestamp,
            action=SignalAction.WAIT,
            reason="test",
            instrument=event.instrument,
        )


def make_event(event_id):
    return MarketEvent(event_id, datetime.now(UTC), "NIFTY", {})


def test_each_strategy_has_independent_worker_and_receives_same_event():
    first = CountingStrategy("S1")
    second = CountingStrategy("S2")
    engine = ParallelStrategyEngine([StrategyWorker(first), StrategyWorker(second)])
    result = asyncio.run(engine.process_once(make_event("event-1")))

    assert set(result) == {"S1", "S2"}
    assert first.seen == ["event-1"]
    assert second.seen == ["event-1"]
    assert first.seen is not second.seen


@pytest.mark.asyncio
async def test_publish_waits_for_slowest_queue_and_fans_out_atomically():
    first = CountingStrategy("S1")
    second = CountingStrategy("S2")
    engine = ParallelStrategyEngine(
        [StrategyWorker(first), StrategyWorker(second)],
        queue_size=1,
    )
    first_event_started = asyncio.Event()
    second_event_two_seen = asyncio.Event()
    release_first = asyncio.Event()

    async def on_signal(signal):
        if signal.strategy_id == "S1" and signal.signal_id == "S1-e1":
            first_event_started.set()
            await release_first.wait()
        if signal.strategy_id == "S2" and signal.signal_id == "S2-e2":
            second_event_two_seen.set()

    worker_task = asyncio.create_task(engine.run(on_signal))
    await engine.publish(make_event("e1"))
    await first_event_started.wait()
    await engine.publish(make_event("e2"))
    await second_event_two_seen.wait()

    blocked_publish = asyncio.create_task(engine.publish(make_event("e3")))
    await asyncio.sleep(0)
    assert not blocked_publish.done()
    assert first.seen == ["e1"]
    assert second.seen == ["e1", "e2"]

    release_first.set()
    await blocked_publish
    await engine.wait_until_idle()
    await engine.stop()
    await worker_task

    assert first.seen == ["e1", "e2", "e3"]
    assert second.seen == ["e1", "e2", "e3"]


@pytest.mark.asyncio
async def test_stop_drains_events_already_accepted():
    recorder = CountingStrategy("S1")
    engine = ParallelStrategyEngine([StrategyWorker(recorder)], queue_size=1)
    first_event_started = asyncio.Event()
    release_first = asyncio.Event()

    async def on_signal(signal):
        if signal.signal_id == "S1-e1":
            first_event_started.set()
            await release_first.wait()

    worker_task = asyncio.create_task(engine.run(on_signal))
    await engine.publish(make_event("e1"))
    await first_event_started.wait()
    await engine.publish(make_event("e2"))

    stop_task = asyncio.create_task(engine.stop())
    await asyncio.sleep(0)
    assert not stop_task.done()

    release_first.set()
    await stop_task
    await worker_task

    assert recorder.seen == ["e1", "e2"]


@pytest.mark.asyncio
async def test_worker_failure_unblocks_publish_waiting_for_capacity():
    class FailingStrategy(CountingStrategy):
        def on_market_event(self, event):
            if event.event_id == "e1":
                raise ValueError("strategy calculation failed")
            return super().on_market_event(event)

    engine = ParallelStrategyEngine([StrategyWorker(FailingStrategy("S1"))], queue_size=1)
    worker_task = asyncio.create_task(engine.run())

    await engine.publish(make_event("e1"))
    with pytest.raises(StrategyWorkerError, match="worker failure"):
        await engine.publish(make_event("e2"))

    with pytest.raises(StrategyWorkerError, match="worker failed"):
        await worker_task


@pytest.mark.asyncio
async def test_wait_until_idle_fails_if_worker_fails_with_queued_events():
    class FailingStrategy(CountingStrategy):
        def on_market_event(self, event):
            raise ValueError("worker failed")

    engine = ParallelStrategyEngine([StrategyWorker(FailingStrategy("S1"))])
    worker_task = asyncio.create_task(engine.run())
    await engine.publish(make_event("e1"))

    with pytest.raises(StrategyWorkerError, match="worker failed"):
        await worker_task
    with pytest.raises(StrategyWorkerError, match="worker failure"):
        await engine.wait_until_idle()
