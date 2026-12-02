from datetime import UTC, datetime
import sqlite3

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


@pytest.mark.asyncio
async def test_persisting_provider_stores_before_publishing_and_suppresses_replays(tmp_path):
    store = SQLiteAuditStore(tmp_path / "shared-market.sqlite3")
    event = MarketEvent(
        event_id="same-event",
        timestamp=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        instrument="NIFTY",
        payload={
            "provider": "test",
            "feed": "fixture",
            "source_timestamp": None,
            "received_at": "2026-12-02T04:00:00+00:00",
        },
    )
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
    event = MarketEvent(
        event_id="bad-event",
        timestamp=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        instrument="NIFTY",
        payload={},
    )
    provider = PersistingMarketDataProvider(StubMarketDataProvider([event]), store)
    store.close()

    with pytest.raises(sqlite3.ProgrammingError):
        _ = [item async for item in provider.stream()]
