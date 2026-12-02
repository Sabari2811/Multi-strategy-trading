from datetime import datetime, timezone

from nifty_engine.engine import ParallelStrategyEngine
from nifty_engine.models import MarketEvent, SignalAction, StrategySignal
from nifty_engine.strategy import Strategy, StrategyWorker


class CountingStrategy(Strategy):
    def __init__(self, strategy_id):
        self.strategy_id = strategy_id
        self.seen = []

    def on_market_event(self, event):
        self.seen.append(event.event_id)
        return StrategySignal(
            strategy_id=self.strategy_id, signal_id=f"{self.strategy_id}-{event.event_id}",
            timestamp=event.timestamp, action=SignalAction.WAIT, reason="test",
            instrument=event.instrument,
        )


def test_each_strategy_has_independent_worker_and_receives_same_event():
    first = CountingStrategy("S1")
    second = CountingStrategy("S2")
    engine = ParallelStrategyEngine([StrategyWorker(first), StrategyWorker(second)])
    event = MarketEvent("event-1", datetime.now(timezone.utc), "NIFTY", {})
    result = __import__("asyncio").run(engine.process_once(event))
    assert set(result) == {"S1", "S2"}
    assert first.seen == ["event-1"]
    assert second.seen == ["event-1"]
    assert first.seen is not second.seen
