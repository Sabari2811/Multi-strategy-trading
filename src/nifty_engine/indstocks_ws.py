"""Read-only INDstocks price-feed WebSocket client.

Only the documented LTP message format is normalized here. The documentation does
not define the quote-mode payload, so this module deliberately does not guess it.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from nifty_engine.market_data import MarketDataProvider
from nifty_engine.models import MarketEvent

LOGGER = logging.getLogger(__name__)
DEFAULT_WS_URL = "wss://ws-prices.indstocks.com/api/v1/ws/prices"


class IndstocksWebSocketError(RuntimeError):
    """A WebSocket handshake or feed message failed validation."""


class IndstocksWebSocketAuthenticationError(IndstocksWebSocketError):
    """The WebSocket handshake was rejected due to authentication."""


def websocket_instrument_token(source: str, exchange: str, security_id: str) -> str:
    """Convert an instrument-master security ID to the documented WS token format."""
    prefixes = {
        ("index", "NSE"): "NIDX",
        ("index", "BSE"): "BIDX",
        ("fno", "NSE"): "NFO",
        ("fno", "BSE"): "BFO",
        ("equity", "NSE"): "NSE",
        ("equity", "BSE"): "BSE",
    }
    prefix = prefixes.get((source.lower(), exchange.upper()))
    if prefix is None:
        raise ValueError(f"unsupported instrument source/exchange: {source}/{exchange}")
    token = str(security_id).strip()
    if not token or ":" in token or "_" in token:
        raise ValueError("security_id must be a non-empty bare instrument token")
    return f"{prefix}:{token}"


def decode_ltp_message(
    raw_message: str | bytes,
    subscribed_tokens: tuple[str, ...],
    *,
    now_ms: int | None = None,
    max_age_seconds: float = 5.0,
    max_future_skew_seconds: float = 2.0,
    last_timestamp_by_token: dict[str, int] | None = None,
) -> MarketEvent | None:
    """Decode one documented LTP frame; return None for heartbeat/other message modes."""
    try:
        if isinstance(raw_message, bytes):
            raw_message = raw_message.decode("utf-8")
        if raw_message.strip().lower() in {"ping", "pong", "heartbeat"}:
            return None
        message = json.loads(raw_message)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise IndstocksWebSocketError("price feed sent invalid JSON") from exc
    # INDstocks currently sends the documented LTP object as a JSON string
    # containing JSON. Decode exactly one additional layer; do not recursively
    # unwrap arbitrary nested payloads or accept non-object messages.
    if isinstance(message, str):
        try:
            message = json.loads(message)
        except json.JSONDecodeError as exc:
            raise IndstocksWebSocketError(
                "price feed JSON string does not contain a valid JSON object"
            ) from exc
    if not isinstance(message, dict):
        raise IndstocksWebSocketError("price feed message must be a JSON object")
    if message.get("mode") != "ltp":
        return None

    instrument = str(message.get("instrument", "")).strip()
    matching_tokens = [token for token in subscribed_tokens if token.split(":", 1)[1] == instrument]
    if len(matching_tokens) != 1:
        raise IndstocksWebSocketError("LTP message instrument is unknown or ambiguous")
    token = matching_tokens[0]

    timestamp_ms = message.get("timestamp")
    data = message.get("data")
    if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, (int, float)):
        raise IndstocksWebSocketError("LTP message is missing a numeric timestamp")
    if not isinstance(data, dict):
        raise IndstocksWebSocketError("LTP message is missing data")
    ltp = data.get("ltp")
    if isinstance(ltp, bool) or not isinstance(ltp, (int, float)) or ltp <= 0:
        raise IndstocksWebSocketError("LTP message contains an invalid last traded price")

    timestamp_ms = int(timestamp_ms)
    current_ms = int(time.time() * 1000) if now_ms is None else now_ms
    age_ms = current_ms - timestamp_ms
    if age_ms > max_age_seconds * 1000:
        raise IndstocksWebSocketError("stale LTP message rejected")
    if age_ms < -max_future_skew_seconds * 1000:
        raise IndstocksWebSocketError("future-dated LTP message rejected")

    previous = (last_timestamp_by_token or {}).get(token)
    if previous is not None and timestamp_ms <= previous:
        raise IndstocksWebSocketError("duplicate or out-of-order LTP message rejected")
    if last_timestamp_by_token is not None:
        last_timestamp_by_token[token] = timestamp_ms

    source_time = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
    received_at = datetime.now(UTC)
    return MarketEvent(
        event_id=str(uuid4()),
        timestamp=source_time,
        instrument=token,
        payload={
            "provider": "INDstocks",
            "feed": "websocket",
            "mode": "ltp",
            "instrument_token": token,
            "ltp": float(ltp),
            "provider_timestamp_ms": timestamp_ms,
            "received_at": received_at.isoformat(),
            "source_timestamp_semantics": "provider WebSocket envelope timestamp; not asserted to be exchange trade time",
        },
    )


class IndstocksPriceWebSocket(MarketDataProvider):
    """Reconnectable read-only LTP stream for a bounded instrument subscription."""

    def __init__(
        self,
        access_token: str,
        instruments: list[str] | tuple[str, ...],
        *,
        url: str = DEFAULT_WS_URL,
        max_age_seconds: float = 5.0,
        reconnect_initial_seconds: float = 1.0,
        reconnect_max_seconds: float = 30.0,
        reconnect_stable_seconds: float = 30.0,
        connect_factory: Callable[..., Any] | None = None,
    ) -> None:
        if not access_token.strip():
            raise ValueError("INDSTOCKS_ACCESS_TOKEN is required")
        tokens = tuple(dict.fromkeys(str(item).strip() for item in instruments))
        if not tokens or len(tokens) > 3000:
            raise ValueError("subscribe to between 1 and 3000 instruments")
        if any(":" not in token or not token.split(":", 1)[1] for token in tokens):
            raise ValueError("instrument tokens must use SEGMENT:TOKEN format")
        if max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        if reconnect_initial_seconds <= 0 or reconnect_max_seconds < reconnect_initial_seconds:
            raise ValueError("invalid reconnect backoff limits")
        if reconnect_stable_seconds <= 0:
            raise ValueError("reconnect_stable_seconds must be positive")

        self._token = access_token.strip()
        self.instruments = tokens
        self.url = url
        self.max_age_seconds = max_age_seconds
        self.reconnect_initial_seconds = reconnect_initial_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self.reconnect_stable_seconds = reconnect_stable_seconds
        self._connect = connect_factory or connect
        self._last_timestamp_by_token: dict[str, int] = {}

    async def stream(self) -> AsyncIterator[MarketEvent]:
        """Yield validated LTP events; reconnect transient failures with bounded backoff.

        A brief connection is not considered healthy: the retry delay is reset only
        after the socket has remained connected for reconnect_stable_seconds.
        Cancellation propagates so the WebSocket context closes promptly.
        """
        delay = self.reconnect_initial_seconds
        diagnostic_frames_logged = 0
        while True:
            connection_started_at: float | None = None
            try:
                async with self._connect(
                    self.url,
                    additional_headers={"Authorization": self._token},
                    ping_interval=20,
                    ping_timeout=20,
                    open_timeout=10,
                    close_timeout=5,
                    max_size=1_048_576,
                ) as websocket:
                    connection_started_at = time.monotonic()
                    await websocket.send(json.dumps({
                        "action": "subscribe",
                        "mode": "ltp",
                        "instruments": list(self.instruments),
                    }))
                    async for raw_message in websocket:
                        try:
                            event = decode_ltp_message(
                                raw_message,
                                self.instruments,
                                max_age_seconds=self.max_age_seconds,
                                last_timestamp_by_token=self._last_timestamp_by_token,
                            )
                        except IndstocksWebSocketError as exc:
                            if diagnostic_frames_logged < 3:
                                preview = repr(raw_message[:300])
                                frame_type = "binary" if isinstance(raw_message, bytes) else "text"
                                LOGGER.warning(
                                    "Rejected INDstocks WebSocket frame (%s): %s; preview=%s",
                                    frame_type,
                                    exc,
                                    preview,
                                )
                                diagnostic_frames_logged += 1
                            continue
                        if event is not None:
                            yield event
                    raise ConnectionError("INDstocks WebSocket closed; reconnecting")
            except asyncio.CancelledError:
                raise
            except InvalidStatus as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in {401, 403}:
                    raise IndstocksWebSocketAuthenticationError(
                        f"INDstocks WebSocket authentication failed (HTTP {status})"
                    ) from exc
                LOGGER.warning("INDstocks WebSocket handshake failed: %s", exc)
            except (ConnectionClosed, OSError, TimeoutError) as exc:
                LOGGER.warning("INDstocks WebSocket disconnected: %s", exc)
            except Exception:
                LOGGER.exception("Unexpected INDstocks WebSocket failure")

            if (
                connection_started_at is not None
                and time.monotonic() - connection_started_at >= self.reconnect_stable_seconds
            ):
                delay = self.reconnect_initial_seconds

            await asyncio.sleep(delay)
            delay = min(delay * 2, self.reconnect_max_seconds)
