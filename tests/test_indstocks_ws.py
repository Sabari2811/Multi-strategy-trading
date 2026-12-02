import json

import pytest

from nifty_engine.market_data import MarketDataProvider
from nifty_engine.indstocks_ws import (
    IndstocksPriceWebSocket,
    IndstocksWebSocketError,
    decode_ltp_message,
    websocket_instrument_token,
)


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
        (json.dumps({"mode": "ltp", "instrument": "999", "timestamp": 1, "data": {"ltp": 10}}),
         "unknown or ambiguous"),
        (json.dumps({"mode": "ltp", "instrument": "40000001", "timestamp": 1, "data": {"ltp": 0}}),
         "invalid last traded price"),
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



def test_indstocks_websocket_implements_shared_market_provider_contract():
    provider = IndstocksPriceWebSocket("test-token", ["NIDX:40000001"])
    assert isinstance(provider, MarketDataProvider)
