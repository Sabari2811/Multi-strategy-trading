import asyncio
import sqlite3
from datetime import UTC, datetime

import pytest

from nifty_engine.market_data import MarketDataProvider, PersistingMarketDataProvider
from nifty_engine.models import MarketEvent
from nifty_engine.storage import SQLiteAuditStore


class StubMarketDataProvider(MarketDataProvider):
    def __init__(self, events):
        self.events = events

    async def stream(self):
        for event in self.events:
            yield event


def make_event(event_id="same-event"):
    return MarketEvent(
        event_id=event_id,
        timestamp=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        instrument="NIFTY",
        payload={
            "provider": "test",
            "feed": "fixture",
            "source_timestamp": None,
            "received_at": "2026-12-02T04:00:00+00:00",
        },
    )


@pytest.mark.asyncio
async def test_persisting_provider_stores_before_publishing_and_suppresses_replays(tmp_path):
    store = SQLiteAuditStore(tmp_path / "shared-market.sqlite3")
    event = make_event()
    provider = PersistingMarketDataProvider(
        StubMarketDataProvider([event, event]),
        store,
    )

    published = [item async for item in provider.stream()]

    assert published == [event]
    count = store._connection.execute(
        "SELECT COUNT(*) FROM market_events"
    ).fetchone()[0]
    assert count == 1
    store.close()


@pytest.mark.asyncio
async def test_persisting_provider_propagates_store_failure(tmp_path):
    store = SQLiteAuditStore(tmp_path / "shared-market.sqlite3")
    provider = PersistingMarketDataProvider(
        StubMarketDataProvider([make_event("bad-event")]),
        store,
    )
    store.close()

    with pytest.raises(sqlite3.ProgrammingError):
        _ = [item async for item in provider.stream()]


@pytest.mark.asyncio
async def test_persisting_provider_closes_underlying_stream_on_consumer_shutdown(tmp_path):
    class EndlessProvider(MarketDataProvider):
        def __init__(self):
            self.closed = False

        async def stream(self):
            try:
                while True:
                    yield make_event(f"event-{id(self)}")
                    await asyncio.sleep(0)
            finally:
                self.closed = True

    store = SQLiteAuditStore(tmp_path / "shared-market-close.sqlite3")
    source = EndlessProvider()
    provider = PersistingMarketDataProvider(source, store)
    stream = provider.stream()

    await anext(stream)
    await stream.aclose()

    assert source.closed
    store.close()
