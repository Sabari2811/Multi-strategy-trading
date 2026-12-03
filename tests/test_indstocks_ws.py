import asyncio
import json
from types import SimpleNamespace

import pytest

import nifty_engine.indstocks_ws as indstocks_ws
from nifty_engine.indstocks_ws import (
    IndstocksPriceWebSocket,
    IndstocksWebSocketError,
    decode_ltp_message,
    websocket_instrument_token,
)
from nifty_engine.market_data import MarketDataProvider


def test_builds_websocket_tokens_from_instrument_master_segments():
    assert websocket_instrument_token("index", "NSE", "40000001") == "NIDX:40000001"
    assert websocket_instrument_token("fno", "NSE", "12345") == "NFO:12345"
    assert websocket_instrument_token("equity", "BSE", "500325") == "BSE:500325"


def test_rejects_unsupported_or_non_bare_security_ids():
    with pytest.raises(ValueError):
        websocket_instrument_token("mcx", "MCX", "123")
    with pytest.raises(ValueError):
        websocket_instrument_token("fno", "NSE", "NFO:123")


def test_decodes_documented_ltp_frame_and_preserves_provider_timestamp():
    last_timestamps = {}
    frame = json.dumps({
        "mode": "ltp",
        "instrument": "40000001",
        "timestamp": 1_780_000_000_000,
        "data": {"ltp": 25_500.25},
    })
    event = decode_ltp_message(
        frame,
        ("NIDX:40000001",),
        now_ms=1_780_000_000_500,
        last_timestamp_by_token=last_timestamps,
    )
    assert event is not None
    assert event.instrument == "NIDX:40000001"
    assert event.payload["ltp"] == 25_500.25
    assert event.payload["provider_timestamp_ms"] == 1_780_000_000_000
    assert last_timestamps["NIDX:40000001"] == 1_780_000_000_000


def test_decodes_double_encoded_ltp_frame_received_from_live_feed():
    inner_frame = json.dumps({
        "mode": "ltp",
        "instrument": "40000001",
        "timestamp": 1_780_000_000_000,
        "data": {"ltp": 25_552.7},
    })
    outer_frame = json.dumps(inner_frame)

    event = decode_ltp_message(
        outer_frame,
        ("NIDX:40000001",),
        now_ms=1_780_000_000_500,
    )

    assert event is not None
    assert event.instrument == "NIDX:40000001"
    assert event.payload["ltp"] == 25_552.7
    assert event.payload["provider_timestamp_ms"] == 1_780_000_000_000


def test_rejects_json_string_that_does_not_contain_an_object():
    with pytest.raises(IndstocksWebSocketError, match="does not contain a valid JSON object"):
        decode_ltp_message(json.dumps("not a JSON object"), ("NIDX:40000001",))


def test_ignores_heartbeat_and_non_ltp_messages():
    assert decode_ltp_message("ping", ("NIDX:40000001",)) is None
    assert decode_ltp_message(
        json.dumps({"mode": "quote", "instrument": "40000001", "data": {}}),
        ("NIDX:40000001",),
    ) is None


@pytest.mark.parametrize(
    "frame, message",
    [
        ("not-json", "invalid JSON"),
        (
            json.dumps({
                "mode": "ltp",
                "instrument": "999",
                "timestamp": 1,
                "data": {"ltp": 10},
            }),
            "unknown or ambiguous",
        ),
        (
            json.dumps({
                "mode": "ltp",
                "instrument": "40000001",
                "timestamp": 1,
                "data": {"ltp": 0},
            }),
            "invalid last traded price",
        ),
    ],
)
def test_rejects_malformed_or_unmapped_frames(frame, message):
    with pytest.raises(IndstocksWebSocketError, match=message):
        decode_ltp_message(
            frame,
            ("NIDX:40000001",),
            now_ms=1,
            max_age_seconds=100,
        )


def test_rejects_stale_future_duplicate_and_out_of_order_ticks():
    base = {
        "mode": "ltp",
        "instrument": "40000001",
        "data": {"ltp": 100},
    }
    with pytest.raises(IndstocksWebSocketError, match="stale"):
        decode_ltp_message(
            json.dumps({**base, "timestamp": 1_000}),
            ("NIDX:40000001",),
            now_ms=10_000,
        )
    with pytest.raises(IndstocksWebSocketError, match="future-dated"):
        decode_ltp_message(
            json.dumps({**base, "timestamp": 20_000}),
            ("NIDX:40000001",),
            now_ms=10_000,
        )

    seen = {"NIDX:40000001": 9_000}
    with pytest.raises(IndstocksWebSocketError, match="duplicate or out-of-order"):
        decode_ltp_message(
            json.dumps({**base, "timestamp": 9_000}),
            ("NIDX:40000001",),
            now_ms=9_100,
            last_timestamp_by_token=seen,
        )
    with pytest.raises(IndstocksWebSocketError, match="duplicate or out-of-order"):
        decode_ltp_message(
            json.dumps({**base, "timestamp": 8_999}),
            ("NIDX:40000001",),
            now_ms=9_100,
            last_timestamp_by_token=seen,
        )


def test_validates_subscription_size_and_tokens():
    with pytest.raises(ValueError, match="between 1 and 3000"):
        IndstocksPriceWebSocket("token", [])
    with pytest.raises(ValueError, match="SEGMENT:TOKEN"):
        IndstocksPriceWebSocket("token", ["40000001"])
    with pytest.raises(ValueError, match="3000"):
        IndstocksPriceWebSocket("token", [f"NFO:{i}" for i in range(3001)])
    with pytest.raises(ValueError, match="reconnect_stable_seconds"):
        IndstocksPriceWebSocket(
            "token",
            ["NIDX:40000001"],
            reconnect_stable_seconds=0,
        )


def test_indstocks_websocket_implements_shared_market_provider_contract():
    provider = IndstocksPriceWebSocket("test-token", ["NIDX:40000001"])
    assert isinstance(provider, MarketDataProvider)


@pytest.mark.asyncio
async def test_short_connections_use_exponential_backoff_until_a_stable_session():
    class ClosingWebSocket:
        async def send(self, message):
            self.message = message

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class Connection:
        async def __aenter__(self):
            return ClosingWebSocket()

        async def __aexit__(self, exc_type, exc, traceback):
            return False

    class StopRetries(Exception):
        pass

    clock_values = iter([0.0, 1.0, 2.0, 33.0, 34.0, 35.0])
    monkeypatch_time = SimpleNamespace(monotonic=lambda: next(clock_values))
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            raise StopRetries

    provider = IndstocksPriceWebSocket(
        "test-token",
        ["NIDX:40000001"],
        reconnect_initial_seconds=1,
        reconnect_max_seconds=8,
        reconnect_stable_seconds=30,
        connect_factory=lambda *args, **kwargs: Connection(),
    )
    original_time = indstocks_ws.time
    original_sleep = asyncio.sleep
    indstocks_ws.time = monkeypatch_time
    asyncio.sleep = fake_sleep
    try:
        with pytest.raises(StopRetries):
            await anext(provider.stream())
    finally:
        indstocks_ws.time = original_time
        asyncio.sleep = original_sleep

    # First brief connection: 1s. Second stable connection resets the delay:
    # 1s again. Third brief connection then backs off to 2s.
    assert delays == [1, 1, 2]
