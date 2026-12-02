import asyncio
from datetime import datetime, timezone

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
        event = MarketEvent("e1", datetime.now(timezone.utc), "NIFTY", {})
        await engine.publish(event)
        await engine.wait_until_idle()
        await engine.stop()
        await task
        assert a.events == ["e1"]
        assert b.events == ["e1"]
        assert a.events is not b.events

    asyncio.run(scenario())
