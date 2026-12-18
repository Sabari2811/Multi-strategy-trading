from datetime import UTC, datetime

import pytest

from nifty_engine.indstocks import IndstocksAuthenticationError, IndstocksError
from nifty_engine.indstocks_poll import IndstocksPricePoller, rest_scrip_code

T0 = datetime(2026, 12, 18, 4, 0, tzinfo=UTC)


def test_rest_scrip_code_converts_websocket_token():
    assert rest_scrip_code("NIDX:40000001") == "NIDX_40000001"
    with pytest.raises(ValueError):
        rest_scrip_code("NIDX40000001")


async def _take(poller, n):
    out = []
    async for event in poller.stream():
        out.append(event)
        if len(out) == n:
            break
    return out


async def _no_sleep(_):
    return None


@pytest.mark.asyncio
async def test_emits_ltp_events_with_strictly_increasing_local_times():
    calls = []

    async def fetch(codes):
        calls.append(codes)
        return {"NIDX_40000001": 25660.25, "NFO_58620": 203.95, "NFO_999": 1.0}

    poller = IndstocksPricePoller(
        fetch, ["NIDX:40000001", "NFO:58620"], clock=lambda: T0, sleep=_no_sleep
    )
    events = await _take(poller, 4)
    assert calls[0] == ["NIDX_40000001", "NFO_58620"]
    assert [e.instrument for e in events] == ["NIDX:40000001", "NFO:58620"] * 2
    assert all(e.payload["mode"] == "ltp" and e.payload["feed"] == "rest_poll" for e in events)
    assert "provider_timestamp_ms" not in events[0].payload
    assert events[2].timestamp > events[0].timestamp


@pytest.mark.asyncio
async def test_retries_transient_errors_and_stops_on_auth_failure():
    results = [IndstocksError("boom"), {"NIDX_40000001": 1.5}]

    async def fetch(codes):
        item = results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    poller = IndstocksPricePoller(fetch, ["NIDX:40000001"], clock=lambda: T0, sleep=_no_sleep)
    assert (await _take(poller, 1))[0].payload["ltp"] == 1.5

    async def denied(codes):
        raise IndstocksAuthenticationError("HTTP 401")

    with pytest.raises(IndstocksAuthenticationError):
        await _take(IndstocksPricePoller(denied, ["NIDX:40000001"], sleep=_no_sleep), 1)
