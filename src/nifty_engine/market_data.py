"""Market-data contracts. Provider implementations are intentionally not selected yet."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from nifty_engine.models import MarketEvent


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
