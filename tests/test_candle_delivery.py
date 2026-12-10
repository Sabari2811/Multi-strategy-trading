"""Completed-candle delivery from the shared runtime to isolated strategy workers."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from nifty_engine.candles import CandleBuilder
from nifty_engine.engine import ParallelStrategyEngine
from nifty_engine.market_data import MarketDataProvider
from nifty_engine.models import Candle, MarketEvent
from nifty_engine.runtime import run_paper_runtime
from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategy import Strategy, StrategyWorker

INSTRUMENT = "NIDX:40000001"
# 09:15 IST == 03:45 UTC
SESSION_OPEN_UTC = datetime(2026, 12, 3, 3, 45, tzinfo=UTC)


class FiniteProvider(MarketDataProvider):
    def __init__(self, events):
        self.events = events

    async def stream(self):
        for event in self.events:
            yield event


def tick(offset_seconds: int, price: float, instrument: str = INSTRUMENT) -> MarketEvent:
    return MarketEvent(
        event_id=f"{instrument}-{offset_seconds}",
        timestamp=SESSION_OPEN_UTC + timedelta(seconds=offset_seconds),
        instrument=instrument,
        payload={"mode": "ltp", "ltp": price, "provider": "fixture", "feed": "test"},
    )


class TimelineRecorder(Strategy):
    """Records ticks and candles in arrival order; optionally checks persistence."""

    def __init__(self, strategy_id, store=None):
        self.strategy_id = strategy_id
        self.store = store
        self.timeline = []
        self.persisted_at_delivery = []

    def on_market_event(self, event):
        self.timeline.append(("tick", event.event_id))

    def on_candle(self, candle):
        self.timeline.append(("candle", candle.timeframe, candle.timestamp))
        if self.store is not None:
            stored = self.store.load_candles(candle.instrument, candle.timeframe)
            self.persisted_at_delivery.append(candle in stored)


class TickOnlyStrategy(Strategy):
    def __init__(self, strategy_id):
        self.strategy_id = strategy_id
        self.ticks = 0

    def on_market_event(self, event):
        self.ticks += 1


async def run(events, workers, tmp_path):
    store = SQLiteAuditStore(tmp_path / "delivery.sqlite3")
    engine = ParallelStrategyEngine([StrategyWorker(w) for w in workers])
    published = await run_paper_runtime(
        FiniteProvider(events), store, engine, candle_builder=CandleBuilder()
    )
    return published, store


@pytest.mark.asyncio
async def test_completed_candle_reaches_worker_before_the_tick_that_closed_it(tmp_path):
    recorder = TimelineRecorder("S01")
    events = [tick(0, 100), tick(30, 101), tick(60, 102)]
    published, store = await run(events, [recorder], tmp_path)

    assert published == 3
    assert recorder.timeline == [
        ("tick", f"{INSTRUMENT}-0"),
        ("tick", f"{INSTRUMENT}-30"),
        ("candle", "1m", SESSION_OPEN_UTC),
        ("tick", f"{INSTRUMENT}-60"),
    ]
    store.close()


@pytest.mark.asyncio
async def test_forming_candles_are_never_delivered(tmp_path):
    recorder = TimelineRecorder("S01")
    # Ticks inside the first 5 minutes only: one 1m bar completes, no 5m/15m bar.
    events = [tick(0, 100), tick(61, 101), tick(299, 99)]
    _, store = await run(events, [recorder], tmp_path)

    candles = [entry for entry in recorder.timeline if entry[0] == "candle"]
    assert candles == [
        ("candle", "1m", SESSION_OPEN_UTC),
        ("candle", "1m", SESSION_OPEN_UTC + timedelta(minutes=1)),
    ]
    assert not any(entry[1] in {"5m", "15m"} for entry in candles)
    store.close()


@pytest.mark.asyncio
async def test_five_minute_candle_is_delivered_once_complete_and_after_persistence(tmp_path):
    store = SQLiteAuditStore(tmp_path / "persist-first.sqlite3")
    recorder = TimelineRecorder("S01", store=store)
    events = [tick(0, 100), tick(120, 104), tick(240, 98), tick(300, 101)]
    engine = ParallelStrategyEngine([StrategyWorker(recorder)])
    await run_paper_runtime(FiniteProvider(events), store, engine, candle_builder=CandleBuilder())

    five_minute = [entry for entry in recorder.timeline if entry[:2] == ("candle", "5m")]
    assert five_minute == [("candle", "5m", SESSION_OPEN_UTC)]
    assert recorder.persisted_at_delivery and all(recorder.persisted_at_delivery)
    stored = store.load_candles(INSTRUMENT, "5m")
    assert [(c.open, c.high, c.low, c.close) for c in stored] == [(100, 104, 98, 98)]
    store.close()


@pytest.mark.asyncio
async def test_every_worker_gets_its_own_candle_and_tick_only_strategies_are_unaffected(
    tmp_path,
):
    first, second = TimelineRecorder("S01"), TimelineRecorder("S02")
    ticks_only = TickOnlyStrategy("S03")
    events = [tick(0, 100), tick(60, 101), tick(120, 102)]
    _, store = await run(events, [first, second, ticks_only], tmp_path)

    assert first.timeline == second.timeline
    assert first.timeline is not second.timeline
    assert ticks_only.ticks == 3
    store.close()


def make_candle(minute: int, timeframe: str = "5m") -> Candle:
    return Candle(
        instrument=INSTRUMENT,
        timeframe=timeframe,
        timestamp=SESSION_OPEN_UTC + timedelta(minutes=minute),
        open=100, high=101, low=99, close=100.5,
    )


def test_duplicate_candle_delivery_is_ignored_and_counted():
    recorder = TimelineRecorder("S01")
    worker = StrategyWorker(recorder)

    worker.evaluate(make_candle(0))
    worker.evaluate(make_candle(0))
    worker.evaluate(make_candle(5))

    assert [entry[2] for entry in recorder.timeline] == [
        SESSION_OPEN_UTC,
        SESSION_OPEN_UTC + timedelta(minutes=5),
    ]
    assert worker.duplicate_candles_ignored == 1


def test_older_candle_after_newer_is_ignored():
    recorder = TimelineRecorder("S01")
    worker = StrategyWorker(recorder)

    worker.evaluate(make_candle(5))
    worker.evaluate(make_candle(0))

    assert [entry[2] for entry in recorder.timeline] == [SESSION_OPEN_UTC + timedelta(minutes=5)]
    assert worker.duplicate_candles_ignored == 1


def test_duplicate_tracking_is_per_timeframe_and_per_worker():
    first, second = TimelineRecorder("A"), TimelineRecorder("B")
    worker_a, worker_b = StrategyWorker(first), StrategyWorker(second)

    worker_a.evaluate(make_candle(5, "5m"))
    worker_a.evaluate(make_candle(0, "1m"))  # different timeframe: delivered
    worker_b.evaluate(make_candle(0, "5m"))  # different worker: delivered

    assert len(first.timeline) == 2
    assert len(second.timeline) == 1
    assert worker_a.duplicate_candles_ignored == 0
    assert worker_b.duplicate_candles_ignored == 0


def test_engine_publish_isolates_candle_copies_between_workers():
    async def scenario():
        first, second = TimelineRecorder("A"), TimelineRecorder("B")
        engine = ParallelStrategyEngine([StrategyWorker(first), StrategyWorker(second)])
        task = asyncio.create_task(engine.run())
        await engine.publish(make_candle(0))
        await engine.wait_until_idle()
        await engine.stop()
        await task
        assert first.timeline == second.timeline == [("candle", "5m", SESSION_OPEN_UTC)]

    asyncio.run(scenario())
