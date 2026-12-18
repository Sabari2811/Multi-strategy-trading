"""Read-only REST polling fallback for the INDstocks price feed.

Used when the LTP WebSocket cannot be reached (for example behind a proxy that
does not carry WebSocket upgrades). It polls GET /market/quotes/ltp and emits the
same "ltp" events the WebSocket client does, so candles and S01 are unchanged.

The REST quote carries no provider timestamp. Each event is stamped with the
local receive time and labelled as such; it is never presented as exchange time.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from nifty_engine.indstocks import IndstocksAuthenticationError, IndstocksError
from nifty_engine.market_data import MarketDataProvider
from nifty_engine.models import MarketEvent

LOGGER = logging.getLogger(__name__)
POLL_SEMANTICS = "local receive time of a REST LTP poll; the provider sends no timestamp"


def rest_scrip_code(token: str) -> str:
    """Convert a WebSocket token (NIDX:40000001) to the REST form (NIDX_40000001)."""
    segment, _, security_id = token.partition(":")
    if not segment or not security_id:
        raise ValueError("instrument tokens must use SEGMENT:TOKEN format")
    return f"{segment}_{security_id}"


class IndstocksPricePoller(MarketDataProvider):
    """Poll LTP quotes for a fixed instrument list and yield validated ltp events."""

    def __init__(
        self,
        fetch_ltp: Callable[[list[str]], Awaitable[dict[str, float]]],
        instruments: list[str] | tuple[str, ...],
        *,
        interval_seconds: float = 2.0,
        retry_max_seconds: float = 30.0,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        tokens = tuple(dict.fromkeys(str(item).strip() for item in instruments))
        if not tokens or len(tokens) > 1000:
            raise ValueError("poll between 1 and 1000 instruments")
        if interval_seconds < 1.0:
            raise ValueError("interval_seconds must be at least 1 second")
        self.instruments = tokens
        self._codes = {rest_scrip_code(token): token for token in tokens}
        self.interval_seconds = interval_seconds
        self.retry_max_seconds = retry_max_seconds
        self._fetch = fetch_ltp
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._last_time: dict[str, datetime] = {}

    def _events(self, prices: dict[str, float]) -> list[MarketEvent]:
        received = self._clock()
        events = []
        for code, price in prices.items():
            token = self._codes.get(code)
            if token is None:
                continue
            # Strictly increasing per instrument, as the candle builder requires.
            stamp = received
            previous = self._last_time.get(token)
            if previous is not None and stamp <= previous:
                stamp = previous + timedelta(microseconds=1)
            self._last_time[token] = stamp
            events.append(MarketEvent(
                event_id=str(uuid4()),
                timestamp=stamp,
                instrument=token,
                payload={
                    "provider": "INDstocks",
                    "feed": "rest_poll",
                    "mode": "ltp",
                    "instrument_token": token,
                    "ltp": price,
                    "received_at": received.isoformat(),
                    "source_timestamp_semantics": POLL_SEMANTICS,
                },
            ))
        return events

    async def stream(self) -> AsyncIterator[MarketEvent]:
        """Yield one ltp event per quoted instrument per poll; auth failures stop the stream."""
        delay = self.interval_seconds
        codes = list(self._codes)
        while True:
            try:
                prices = await self._fetch(codes)
            except IndstocksAuthenticationError:
                raise
            except IndstocksError as exc:
                LOGGER.warning("INDstocks LTP poll failed: %s", exc)
                await self._sleep(delay)
                delay = min(delay * 2, self.retry_max_seconds)
                continue
            delay = self.interval_seconds
            for event in self._events(prices):
                yield event
            await self._sleep(self.interval_seconds)
