"""Shared read-only market-data provider contracts and persistence wrapper."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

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
