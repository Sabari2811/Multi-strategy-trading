from datetime import date

import httpx
import pytest

from nifty_engine.indstocks import IndstocksError, IndstocksMarketDataProvider


@pytest.mark.asyncio
async def test_reads_expiries_and_option_chain_without_order_endpoints():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/expiries"):
            return httpx.Response(200, json={"status": "success", "data": ["2026-12-08"]})
        if request.url.path.endswith("/option-chain"):
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "underlying_ltp": 25000,
                        "expiry": "2026-12-08",
                        "strikes": {
                            "25000": {
                                "ce": {"last_price": 100, "greeks": {"delta": 0.5}},
                                "pe": {"last_price": 95, "greeks": {"delta": -0.5}},
                            }
                        },
                    },
                },
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(
        base_url="https://api.indstocks.com",
        headers={"Authorization": "test-token"},
        transport=httpx.MockTransport(handler),
    )
    provider = IndstocksMarketDataProvider("test-token", client=client)
    expiry = await provider.get_next_expiry()
    chain = await provider.get_option_chain(expiry)

    assert expiry == "2026-12-08"
    assert chain["underlying_ltp"] == 25000
    assert "25000" in chain["strikes"]
    assert all(method == "GET" for method, _ in calls)
    assert all("order" not in path for _, path in calls)
    await client.aclose()


@pytest.mark.asyncio
async def test_rejects_empty_token():
    with pytest.raises(ValueError, match="ACCESS_TOKEN"):
        IndstocksMarketDataProvider(" ")


@pytest.mark.asyncio
async def test_rejects_invalid_expiry():
    client = httpx.AsyncClient(
        base_url="https://api.indstocks.com",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    provider = IndstocksMarketDataProvider("test-token", client=client)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        await provider.get_option_chain("08-12-2026")
    await client.aclose()


@pytest.mark.asyncio
async def test_surfaces_authentication_and_rate_limit_errors():
    async def run_status(status):
        client = httpx.AsyncClient(
            base_url="https://api.indstocks.com",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(status, text="provider error")
            ),
        )
        provider = IndstocksMarketDataProvider("test-token", client=client)
        with pytest.raises(IndstocksError, match=f"HTTP {status}"):
            await provider.get_expiries()
        await client.aclose()

    await run_status(403)
    await run_status(429)


@pytest.mark.asyncio
async def test_validates_historical_request_batch_size():
    client = httpx.AsyncClient(
        base_url="https://api.indstocks.com",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    provider = IndstocksMarketDataProvider("test-token", client=client)
    with pytest.raises(ValueError, match="1 to 5"):
        await provider.get_historical_candles(
            ["A", "B", "C", "D", "E", "F"], "1minute", 1, 2
        )
    await client.aclose()
