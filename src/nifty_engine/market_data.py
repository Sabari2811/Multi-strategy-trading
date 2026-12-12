"""Shared read-only market-data provider contracts and persistence wrapper."""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence

from nifty_engine.models import MarketEvent
from nifty_engine.storage import SQLiteAuditStore


class MarketDataProvider(ABC):
    @abstractmethod
    async def stream(self) -> AsyncIterator[MarketEvent]:
        """Yield timestamped market events. Must not submit or modify orders."""


class UnconfiguredMarketDataProvider(MarketDataProvider):
    async def stream(self) -> AsyncIterator[MarketEvent]:
        if False:
            yield MarketEvent("", None, "", {})  # pragma: no cover
        raise RuntimeError(
            "No market-data provider configured. Configure a supported data adapter "
            "before starting live market-data paper simulation."
        )


class PersistingMarketDataProvider(MarketDataProvider):
    """Persist each validated event once before publishing it to strategy fan-out.

    The wrapped provider is the single ingestion source. Consumers receive the
    same read-only event stream; duplicate event IDs are suppressed by SQLite.
    This wrapper does not build candles or infer missing provider timestamps.
    """

    def __init__(
        self,
        provider: MarketDataProvider,
        store: SQLiteAuditStore,
    ) -> None:
        self._provider = provider
        self._store = store

    async def stream(self) -> AsyncIterator[MarketEvent]:
        source_stream = self._provider.stream()
        try:
            async for event in source_stream:
                if self._store.record_market_event(event):
                    yield event
        finally:
            close = getattr(source_stream, "aclose", None)
            if close is not None:
                await close()


class MergedMarketDataProvider(MarketDataProvider):
    """Interleave several read-only providers into one stream, in arrival order.

    Each source runs in its own task and feeds a bounded queue, so a slow
    consumer applies backpressure to every source. If any source fails, the
    others are cancelled and the error propagates; nothing is dropped
    silently. Closing the merged stream closes every source stream.

    ``auxiliary`` providers (for example an on-demand fetcher that never ends
    by itself) are merged the same way, but the merged stream ends when every
    main provider has ended.
    """

    _DONE = object()

    def __init__(
        self,
        providers: Sequence[MarketDataProvider],
        queue_size: int = 1000,
        auxiliary: Sequence[MarketDataProvider] = (),
    ) -> None:
        if not providers:
            raise ValueError("at least one provider is required")
        if queue_size < 1:
            raise ValueError("queue_size must be positive")
        self._providers = list(providers)
        self._auxiliary = list(auxiliary)
        self._queue_size = queue_size

    async def stream(self) -> AsyncIterator[MarketEvent]:
        queue: asyncio.Queue[object] = asyncio.Queue(maxsize=self._queue_size)

        async def pump(provider: MarketDataProvider) -> None:
            source = provider.stream()
            try:
                async for event in source:
                    await queue.put(event)
            finally:
                close = getattr(source, "aclose", None)
                if close is not None:
                    await close()

        async def run(provider: MarketDataProvider) -> None:
            try:
                await pump(provider)
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001 - handed to the consumer below
                await queue.put(exc)
                return
            await queue.put(self._DONE)

        async def run_auxiliary(provider: MarketDataProvider) -> None:
            try:
                await pump(provider)
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001 - handed to the consumer below
                await queue.put(exc)

        tasks = [asyncio.create_task(run(provider)) for provider in self._providers]
        remaining = len(tasks)
        tasks += [asyncio.create_task(run_auxiliary(provider)) for provider in self._auxiliary]
        try:
            while remaining:
                item = await queue.get()
                if item is self._DONE:
                    remaining -= 1
                elif isinstance(item, BaseException):
                    raise item
                else:
                    yield item  # type: ignore[misc]
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
