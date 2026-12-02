"""Fail-closed paper market-data ingestion and strategy fan-out."""

from nifty_engine.engine import ParallelStrategyEngine
from nifty_engine.market_data import MarketDataProvider, PersistingMarketDataProvider
from nifty_engine.storage import SQLiteAuditStore


async def run_paper_market_data(
    provider: MarketDataProvider,
    store: SQLiteAuditStore,
    engine: ParallelStrategyEngine,
    *,
    max_events: int | None = None,
) -> int:
    """Persist each unique event before fan-out; return the number published.

    A storage exception propagates and stops ingestion before the event reaches
    any worker queue. max_events counts successfully persisted, published unique
    events, not duplicate provider deliveries. No worker is created or enabled
    here; callers must explicitly construct and run their workers.
    """
    if max_events is not None and max_events < 1:
        raise ValueError("max_events must be positive when supplied")

    persisted_provider = PersistingMarketDataProvider(provider, store)
    published = 0
    async for event in persisted_provider.stream():
        await engine.publish(event)
        published += 1
        if max_events is not None and published >= max_events:
            break
    return published
