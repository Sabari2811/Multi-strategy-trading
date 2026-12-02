import asyncio
import sqlite3
from datetime import UTC, datetime

import pytest

from nifty_engine.engine import ParallelStrategyEngine
from nifty_engine.market_data import MarketDataProvider
from nifty_engine.models import MarketEvent
from nifty_engine.runtime import run_paper_market_data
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
        return None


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
