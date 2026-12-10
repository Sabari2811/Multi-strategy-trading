import asyncio
import sqlite3
from datetime import UTC, datetime

import pytest

from nifty_engine.engine import ParallelStrategyEngine, StrategyWorkerError
from nifty_engine.market_data import MarketDataProvider
from nifty_engine.models import MarketEvent
from nifty_engine.runtime import run_paper_market_data, run_paper_runtime
from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategy import Strategy, StrategyWorker


class FiniteProvider(MarketDataProvider):
    def __init__(self, events):
        self.events = events

    async def stream(self):
        for event in self.events:
            yield event


class EventRecorder(Strategy):
    def __init__(self, strategy_id):
        self.strategy_id = strategy_id
        self.events = []

    def on_market_event(self, event):
        self.events.append(event.event_id)


def make_event(event_id):
    return MarketEvent(
        event_id=event_id,
        timestamp=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        instrument="NIFTY",
        payload={"provider": "fixture", "feed": "test"},
    )


@pytest.mark.asyncio
async def test_runtime_persists_unique_events_before_worker_fanout(tmp_path):
    store = SQLiteAuditStore(tmp_path / "runtime.sqlite3")
    recorder = EventRecorder("RECORDER")
    engine = ParallelStrategyEngine([StrategyWorker(recorder)])
    worker_task = asyncio.create_task(engine.run())

    published = await run_paper_market_data(
        FiniteProvider([make_event("e1"), make_event("e1"), make_event("e2")]),
        store,
        engine,
    )
    await engine.wait_until_idle()
    await engine.stop()
    await worker_task

    assert published == 2
    assert recorder.events == ["e1", "e2"]
    stored_ids = store._connection.execute(
        "SELECT event_id FROM market_events ORDER BY event_timestamp, event_id"
    ).fetchall()
    assert {row[0] for row in stored_ids} == {"e1", "e2"}
    store.close()


@pytest.mark.asyncio
async def test_runtime_fails_closed_when_persistence_fails(tmp_path):
    store = SQLiteAuditStore(tmp_path / "runtime-failure.sqlite3")
    recorder = EventRecorder("RECORDER")
    engine = ParallelStrategyEngine([StrategyWorker(recorder)])
    worker_task = asyncio.create_task(engine.run())
    store.close()

    with pytest.raises(sqlite3.ProgrammingError):
        await run_paper_market_data(FiniteProvider([make_event("blocked")]), store, engine)

    await engine.stop()
    await worker_task
    assert recorder.events == []


@pytest.mark.asyncio
async def test_runtime_max_events_counts_published_unique_events(tmp_path):
    store = SQLiteAuditStore(tmp_path / "runtime-limit.sqlite3")
    recorder = EventRecorder("RECORDER")
    engine = ParallelStrategyEngine([StrategyWorker(recorder)])
    worker_task = asyncio.create_task(engine.run())

    published = await run_paper_market_data(
        FiniteProvider([make_event("e1"), make_event("e1"), make_event("e2"), make_event("e3")]),
        store,
        engine,
        max_events=2,
    )
    await engine.wait_until_idle()
    await engine.stop()
    await worker_task

    assert published == 2
    assert recorder.events == ["e1", "e2"]
    store.close()


@pytest.mark.asyncio
async def test_runtime_rejects_non_positive_event_limit(tmp_path):
    store = SQLiteAuditStore(tmp_path / "runtime-invalid-limit.sqlite3")
    engine = ParallelStrategyEngine([])
    with pytest.raises(ValueError, match="max_events must be positive"):
        await run_paper_market_data(FiniteProvider([]), store, engine, max_events=0)
    store.close()


@pytest.mark.asyncio
async def test_paper_runtime_owns_workers_and_drains_finite_provider(tmp_path):
    store = SQLiteAuditStore(tmp_path / "runtime-owned.sqlite3")
    first = EventRecorder("S1")
    second = EventRecorder("S2")
    engine = ParallelStrategyEngine(
        [StrategyWorker(first), StrategyWorker(second)],
        queue_size=1,
    )

    published = await run_paper_runtime(
        FiniteProvider([make_event("e1"), make_event("e2"), make_event("e3")]),
        store,
        engine,
    )

    assert published == 3
    assert first.events == ["e1", "e2", "e3"]
    assert second.events == ["e1", "e2", "e3"]
    store.close()


@pytest.mark.asyncio
async def test_paper_runtime_cancellation_closes_provider_and_drains_persisted_events(
    tmp_path,
):
    class EndlessProvider(MarketDataProvider):
        def __init__(self):
            self.closed = False

        async def stream(self):
            event_number = 0
            try:
                while True:
                    yield make_event(f"e{event_number}")
                    event_number += 1
                    await asyncio.sleep(0)
            finally:
                self.closed = True

    class NotifyingRecorder(EventRecorder):
        def __init__(self, strategy_id):
            super().__init__(strategy_id)
            self.first_event_seen = asyncio.Event()

        def on_market_event(self, event):
            super().on_market_event(event)
            self.first_event_seen.set()

    store = SQLiteAuditStore(tmp_path / "runtime-cancel.sqlite3")
    provider = EndlessProvider()
    recorder = NotifyingRecorder("S1")
    engine = ParallelStrategyEngine([StrategyWorker(recorder)], queue_size=1)
    runtime_task = asyncio.create_task(run_paper_runtime(provider, store, engine))

    await recorder.first_event_seen.wait()
    runtime_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runtime_task

    stored_count = store._connection.execute(
        "SELECT COUNT(*) FROM market_events"
    ).fetchone()[0]
    assert provider.closed
    assert stored_count == len(recorder.events)
    store.close()


@pytest.mark.asyncio
async def test_paper_runtime_stops_ingestion_when_a_worker_fails(tmp_path):
    class FailingStrategy(EventRecorder):
        def on_market_event(self, event):
            raise ValueError("strategy worker failed")

    class TrackedProvider(FiniteProvider):
        def __init__(self, events):
            super().__init__(events)
            self.closed = False
            self.started = asyncio.Event()

        async def stream(self):
            self.started.set()
            try:
                async for event in super().stream():
                    yield event
            finally:
                self.closed = True

    store = SQLiteAuditStore(tmp_path / "runtime-worker-failure.sqlite3")
    provider = TrackedProvider([make_event("e1"), make_event("e2")])
    engine = ParallelStrategyEngine([StrategyWorker(FailingStrategy("S1"))])

    runtime_task = asyncio.create_task(run_paper_runtime(provider, store, engine))
    await provider.started.wait()
    with pytest.raises(StrategyWorkerError, match="worker failed"):
        await runtime_task

    assert provider.closed
    store.close()



@pytest.mark.asyncio
async def test_runtime_persists_completed_ltp_candles_before_worker_delivery(tmp_path):
    from nifty_engine.candles import CandleBuilder

    store = SQLiteAuditStore(tmp_path / "runtime-candles.sqlite3")
    events = [
        MarketEvent(
            event_id=f"tick-{minute}",
            timestamp=datetime(2026, 12, 3, 3, 45 + minute, tzinfo=UTC),
            instrument="NIDX:40000001",
            payload={"mode": "ltp", "ltp": price, "provider": "fixture", "feed": "test"},
        )
        for minute, price in [(0, 25000), (1, 25005), (2, 25002)]
    ]

    published = await run_paper_market_data(
        FiniteProvider(events),
        store,
        ParallelStrategyEngine([]),
        candle_builder=CandleBuilder(),
    )

    assert published == 3
    candles = store.load_candles("NIDX:40000001", "1m")
    assert len(candles) == 2
    assert candles[0].open == 25000
    assert candles[0].close == 25000
    assert candles[1].open == 25005
    assert candles[1].close == 25005
    assert all(candle.volume is None for candle in candles)
    store.close()
