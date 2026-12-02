import asyncio
from datetime import UTC, datetime

from nifty_engine.engine import ParallelStrategyEngine
from nifty_engine.models import MarketEvent, SignalAction, StrategySignal
from nifty_engine.strategy import Strategy, StrategyWorker


class Recorder(Strategy):
    def __init__(self, strategy_id):
        self.strategy_id = strategy_id
        self.events = []

    def on_market_event(self, event):
        self.events.append(event.event_id)
        return StrategySignal(
            strategy_id=self.strategy_id, signal_id=f"{self.strategy_id}-{event.event_id}",
            timestamp=event.timestamp, action=SignalAction.WAIT, reason="recorded",
            instrument=event.instrument,
        )


def test_concurrent_workers_each_receive_every_event():
    async def scenario():
        a, b = Recorder("A"), Recorder("B")
        engine = ParallelStrategyEngine([StrategyWorker(a), StrategyWorker(b)])
        task = asyncio.create_task(engine.run())
        event = MarketEvent("e1", datetime.now(UTC), "NIFTY", {})
        await engine.publish(event)
        await engine.wait_until_idle()
        await engine.stop()
        await task
        assert a.events == ["e1"]
        assert b.events == ["e1"]
        assert a.events is not b.events

    asyncio.run(scenario())


class PayloadEditor(Strategy):
    def __init__(self, strategy_id, edit):
        self.strategy_id = strategy_id
        self.edit = edit
        self.seen = []

    def on_market_event(self, event):
        if self.edit:
            event.payload["nested"]["value"] = "changed"
        self.seen.append(event.payload["nested"]["value"])
        return None


def test_each_worker_gets_a_private_deep_copy_during_parallel_publish():
    async def scenario():
        editor = PayloadEditor("EDITOR", True)
        observer = PayloadEditor("OBSERVER", False)
        engine = ParallelStrategyEngine([StrategyWorker(editor), StrategyWorker(observer)])
        task = asyncio.create_task(engine.run())
        event = MarketEvent(
            "e2", datetime.now(UTC), "NIFTY", {"nested": {"value": "original"}}
        )
        await engine.publish(event)
        await engine.wait_until_idle()
        await engine.stop()
        await task

        assert editor.seen == ["changed"]
        assert observer.seen == ["original"]
        assert event.payload["nested"]["value"] == "original"

    asyncio.run(scenario())


def test_replay_helper_also_isolates_worker_payloads():
    editor = PayloadEditor("EDITOR", True)
    observer = PayloadEditor("OBSERVER", False)
    engine = ParallelStrategyEngine([StrategyWorker(editor), StrategyWorker(observer)])
    event = MarketEvent(
        "e3", datetime.now(UTC), "NIFTY", {"nested": {"value": "original"}}
    )

    asyncio.run(engine.process_once(event))

    assert editor.seen == ["changed"]
    assert observer.seen == ["original"]
    assert event.payload["nested"]["value"] == "original"
