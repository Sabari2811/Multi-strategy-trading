"""Fail-closed paper market-data ingestion and coordinated worker lifecycle."""

import asyncio
from contextlib import suppress

from nifty_engine.candles import CandleBuilder
from nifty_engine.engine import ParallelStrategyEngine, StrategyWorkerError
from nifty_engine.market_data import MarketDataProvider, PersistingMarketDataProvider
from nifty_engine.models import MarketEvent
from nifty_engine.storage import SQLiteAuditStore


async def _publish_without_abandoning(
    engine: ParallelStrategyEngine,
    event: MarketEvent,
) -> None:
    """Finish an in-flight fan-out if ingestion is cancelled during backpressure."""
    publish_task = asyncio.create_task(engine.publish(event))
    try:
        await asyncio.shield(publish_task)
    except asyncio.CancelledError:
        await asyncio.gather(publish_task, return_exceptions=True)
        raise


async def run_paper_market_data(
    provider: MarketDataProvider,
    store: SQLiteAuditStore,
    engine: ParallelStrategyEngine,
    *,
    max_events: int | None = None,
    candle_builder: CandleBuilder | None = None,
) -> int:
    """Persist unique events, build/persist completed candles, then fan out ticks.

    Candle construction is shared infrastructure only. Workers continue to
    receive the original MarketEvent contract; no strategy is activated here.
    """
    if max_events is not None and max_events < 1:
        raise ValueError("max_events must be positive when supplied")

    persisted_provider = PersistingMarketDataProvider(provider, store)
    persisted_stream = persisted_provider.stream()
    builder = candle_builder or CandleBuilder()
    published = 0
    try:
        async for event in persisted_stream:
            for candle in builder.on_event(event):
                store.record_candle(candle)
            await _publish_without_abandoning(engine, event)
            published += 1
            if max_events is not None and published >= max_events:
                break
        return published
    finally:
        await persisted_stream.aclose()


async def run_paper_runtime(
    provider: MarketDataProvider,
    store: SQLiteAuditStore,
    engine: ParallelStrategyEngine,
    *,
    max_events: int | None = None,
    candle_builder: CandleBuilder | None = None,
) -> int:
    """Own ingestion and worker tasks, draining accepted events on shutdown.

    Finite providers return after all accepted events are processed. For a
    continuous provider, cancel the task running this function to close the
    provider stream and gracefully drain the engine. Worker failures stop
    ingestion and propagate to the caller. No broker execution is performed.
    """
    if not engine.strategy_ids:
        return await run_paper_market_data(
            provider,
            store,
            engine,
            max_events=max_events,
            candle_builder=candle_builder,
        )

    worker_task = asyncio.create_task(engine.run(), name="paper-strategy-workers")
    ingestion_task = asyncio.create_task(
        run_paper_market_data(
            provider,
            store,
            engine,
            max_events=max_events,
            candle_builder=candle_builder,
        ),
        name="paper-market-data-ingestion",
    )

    try:
        done, _ = await asyncio.wait(
            {worker_task, ingestion_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if worker_task in done:
            await worker_task
            raise RuntimeError("strategy workers stopped before market-data ingestion")

        published = await ingestion_task
        await engine.wait_until_idle()
        await engine.stop()
        await worker_task
        return published
    except BaseException:
        if not ingestion_task.done():
            ingestion_task.cancel()
        await asyncio.gather(ingestion_task, return_exceptions=True)

        if not worker_task.done():
            with suppress(StrategyWorkerError):
                await engine.stop()
        await asyncio.gather(worker_task, return_exceptions=True)
        raise
