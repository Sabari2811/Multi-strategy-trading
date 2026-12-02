import httpx
import pytest

from nifty_engine.indstocks import (
    IndstocksError,
    IndstocksMarketDataProvider,
    select_nearest_nifty_option_pair,
)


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

def test_filters_and_validates_nifty_option_contract_master_rows():
    from nifty_engine.indstocks import filter_nifty_option_contracts

    rows = [
        {
            "EXCH": "NSE", "SEGMENT": "D", "INSTRUMENT_NAME": "OPTIDX",
            "SYMBOL_NAME": "", "UNDERLYING_SCRIP_NAME": "NIFTY",
            "EXPIRY_DATE": "12/08/2026 14:00", "SECURITY_ID": "111",
            "TRADING_SYMBOL": "NIFTY08DEC26CE25000", "STRIKE_PRICE": "25000",
            "OPTION_TYPE": "CE", "LOT_UNITS": "65", "TICK_SIZE": "0.05",
        },
        {
            "EXCH": "NSE", "SEGMENT": "D", "INSTRUMENT_NAME": "OPTIDX",
            "SYMBOL_NAME": "", "UNDERLYING_SCRIP_NAME": "NIFTY",
            "EXPIRY_DATE": "12/08/2026 14:00", "SECURITY_ID": "112",
            "TRADING_SYMBOL": "NIFTY08DEC26PE25000", "STRIKE_PRICE": "25000",
            "OPTION_TYPE": "PE", "LOT_UNITS": "65", "TICK_SIZE": "0.05",
        },
        {
            "EXCH": "NSE", "SEGMENT": "D", "INSTRUMENT_NAME": "OPTIDX",
            "SYMBOL_NAME": "", "UNDERLYING_SCRIP_NAME": "BANKNIFTY",
            "EXPIRY_DATE": "12/08/2026 14:00", "SECURITY_ID": "113",
            "TRADING_SYMBOL": "BANKNIFTY", "STRIKE_PRICE": "50000",
            "OPTION_TYPE": "CE", "LOT_UNITS": "30", "TICK_SIZE": "0.05",
        },
    ]
    contracts = filter_nifty_option_contracts(rows, "2026-12-08")
    assert [row["SECURITY_ID"] for row in contracts] == ["111", "112"]
    assert {row["OPTION_TYPE"] for row in contracts} == {"CE", "PE"}


def test_rejects_nifty_option_contract_with_invalid_lot_size():
    from nifty_engine.indstocks import filter_nifty_option_contracts

    row = {
        "EXCH": "NSE", "INSTRUMENT_NAME": "OPTIDX", "SYMBOL_NAME": "NIFTY",
        "EXPIRY_DATE": "2026-12-08", "SECURITY_ID": "111",
        "TRADING_SYMBOL": "NIFTY08DEC26CE25000", "STRIKE_PRICE": "25000",
        "OPTION_TYPE": "CE", "LOT_UNITS": "0", "TICK_SIZE": "0.05",
    }
    with pytest.raises(IndstocksError, match="non-positive"):
        filter_nifty_option_contracts([row], "2026-12-08")


def test_rejects_empty_nifty_option_contract_selection():
    from nifty_engine.indstocks import filter_nifty_option_contracts

    with pytest.raises(IndstocksError, match="no NSE NIFTY OPTIDX"):
        filter_nifty_option_contracts([], "2026-12-08")


def test_filters_using_actual_indstocks_fno_master_schema():
    from nifty_engine.indstocks import filter_nifty_option_contracts

    rows = [
        {
            "EXCH": "NSE", "SEGMENT": "D", "INSTRUMENT_NAME": "OPTIDX",
            "SYMBOL_NAME": "", "UNDERLYING_SCRIP_NAME": "NIFTY",
            "EXPIRY_DATE": "12/08/2026 14:00", "SECURITY_ID": "42694",
            "TRADING_SYMBOL": "NIFTY-Dec2026-24650-CE", "STRIKE_PRICE": "24650.00000",
            "OPTION_TYPE": "CE", "LOT_UNITS": "65", "TICK_SIZE": "5",
        },
        {
            "EXCH": "NSE", "SEGMENT": "D", "INSTRUMENT_NAME": "OPTIDX",
            "SYMBOL_NAME": "", "UNDERLYING_SCRIP_NAME": "NIFTY",
            "EXPIRY_DATE": "12/08/2026 14:00", "SECURITY_ID": "42639",
            "TRADING_SYMBOL": "NIFTY-Dec2026-23650-PE", "STRIKE_PRICE": "23650.00000",
            "OPTION_TYPE": "PE", "LOT_UNITS": "65", "TICK_SIZE": "5",
        },
        {
            "EXCH": "NSE", "SEGMENT": "D", "INSTRUMENT_NAME": "OPTIDX",
            "SYMBOL_NAME": "", "UNDERLYING_SCRIP_NAME": "BANKNIFTY",
            "EXPIRY_DATE": "12/08/2026 14:00", "SECURITY_ID": "69160",
            "TRADING_SYMBOL": "BANKNIFTY-Dec2026-67200-CE", "STRIKE_PRICE": "67200",
            "OPTION_TYPE": "CE", "LOT_UNITS": "30", "TICK_SIZE": "5",
        },
        {
            "EXCH": "NSE", "SEGMENT": "D", "INSTRUMENT_NAME": "FUTIDX",
            "SYMBOL_NAME": "", "UNDERLYING_SCRIP_NAME": "NIFTY",
            "EXPIRY_DATE": "12/08/2026 14:00", "SECURITY_ID": "999",
            "TRADING_SYMBOL": "NIFTY-FUT", "STRIKE_PRICE": "0",
            "OPTION_TYPE": "XX", "LOT_UNITS": "65", "TICK_SIZE": "5",
        },
    ]

    contracts = filter_nifty_option_contracts(rows, "2026-12-08")
    assert [row["SECURITY_ID"] for row in contracts] == ["42639", "42694"]
    assert {row["OPTION_TYPE"] for row in contracts} == {"CE", "PE"}
    assert all(row["SEGMENT"] == "D" for row in contracts)

def test_selects_nearest_strike_with_both_call_and_put_contracts():
    contracts = [
        {"STRIKE_PRICE": "25000", "OPTION_TYPE": "CE", "SECURITY_ID": "1"},
        {"STRIKE_PRICE": "25000", "OPTION_TYPE": "PE", "SECURITY_ID": "2"},
        {"STRIKE_PRICE": "25100", "OPTION_TYPE": "CE", "SECURITY_ID": "3"},
        {"STRIKE_PRICE": "25100", "OPTION_TYPE": "PE", "SECURITY_ID": "4"},
    ]

    call, put = select_nearest_nifty_option_pair(contracts, 25080)

    assert call["SECURITY_ID"] == "3"
    assert put["SECURITY_ID"] == "4"


def test_nearest_pair_rejects_missing_common_strike():
    contracts = [
        {"STRIKE_PRICE": "25000", "OPTION_TYPE": "CE", "SECURITY_ID": "1"},
        {"STRIKE_PRICE": "25100", "OPTION_TYPE": "PE", "SECURITY_ID": "2"},
    ]

    with pytest.raises(IndstocksError, match="both CE and PE"):
        select_nearest_nifty_option_pair(contracts, 25050)


def test_nearest_pair_rejects_invalid_spot():
    with pytest.raises(ValueError, match="positive finite"):
        select_nearest_nifty_option_pair([], 0)
