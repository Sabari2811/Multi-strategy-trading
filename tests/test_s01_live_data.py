"""S01 live-data path: documented chain fields, merged feed, warm-up, paper runner."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from nifty_engine.indstocks import (
    IndstocksError,
    IndstocksMarketDataProvider,
    nearest_listed_expiry,
)
from nifty_engine.market_data import MarketDataProvider, MergedMarketDataProvider
from nifty_engine.models import Candle, MarketEvent, OptionType
from nifty_engine.paper_s01 import chain_option_tokens, run_paper_s01
from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategies.replay import replay
from nifty_engine.strategies.s01_contract import parse_chain

DOC_LEG_CE = {  # field names as in the INDstocks option-chain documentation
    "security_id": 45108, "trading_symbol": "NIFTY-Aug2026-24450-CE",
    "last_price": 167.9, "previous_close_price": 274.95, "oi": 1608490,
    "previous_oi": 1606988, "volume": 9079330, "top_bid_price": 166.05,
    "top_bid_quantity": 195, "top_ask_price": 167.5, "top_ask_quantity": 130,
    "iv": 10.5, "greeks": {"delta": 0.56, "gamma": 0.0011, "theta": -10.04, "vega": 13.39},
}
NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)


# ------------------------------------------------------------- chain parsing

def test_parse_chain_reads_documented_leg_fields():
    snap = parse_chain(
        {"expiry": "2026-12-08", "underlying_ltp": 24471.7,
         "strikes": {"24450": {"ce": DOC_LEG_CE}}},
        NOW,
    )
    (leg,) = snap.quotes
    assert (leg.strike, leg.option_type, leg.security_id) == (24450, OptionType.CE, "45108")
    assert (leg.delta, leg.last_price, leg.oi) == (0.56, 167.9, 1608490)
    assert (leg.bid, leg.ask) == (166.05, 167.5)
    assert snap.received_at == NOW


@pytest.mark.parametrize(
    "book",
    [
        {"top_bid_price": 0, "top_ask_price": 167.5},
        {"top_bid_price": 168, "top_ask_price": 167.5},  # crossed
        {"top_ask_price": 167.5},
        {"top_bid_price": "166", "top_ask_price": 167.5},
    ],
)
def test_missing_zero_or_crossed_book_is_no_quote(book):
    leg = {k: v for k, v in DOC_LEG_CE.items() if not k.startswith("top_")} | book
    snap = parse_chain({"expiry": "2026-12-08", "strikes": {"24450": {"ce": leg}}}, NOW)
    assert (snap.quotes[0].bid, snap.quotes[0].ask) == (None, None)


def test_chain_option_tokens_lists_every_leg_once():
    chain = {"strikes": {
        "24450": {"ce": {"security_id": 45108}, "pe": {"security_id": "45109"}},
        "24500": {"ce": {"security_id": "45108"}, "pe": {}},
        "bad": "x",
    }}
    assert chain_option_tokens(chain) == ["NFO:45108", "NFO:45109"]


# ------------------------------------------------------------- expiry and poller

def test_nearest_listed_expiry():
    expiries = ["2026-12-15", "2026-12-08"]
    assert nearest_listed_expiry(expiries, date(2026, 12, 8)) == "2026-12-08"
    assert nearest_listed_expiry(expiries, date(2026, 12, 9)) == "2026-12-15"
    with pytest.raises(IndstocksError):
        nearest_listed_expiry(["2026-12-01"], date(2026, 12, 9))
    with pytest.raises(IndstocksError):
        nearest_listed_expiry(["08/12/2026"], date(2026, 12, 1))


@pytest.mark.asyncio
async def test_chain_poller_tags_events_and_includes_expiry_list():
    def handler(request):
        if request.url.path.endswith("/expiries"):
            return httpx.Response(200, json={"data": ["2099-12-29", "2099-12-22"]})
        return httpx.Response(200, json={"data": {
            "underlying_ltp": 25000, "expiry": "2099-12-22",
            "strikes": {"25000": {"ce": DOC_LEG_CE}},
        }})

    client = httpx.AsyncClient(
        base_url="https://api.indstocks.com", transport=httpx.MockTransport(handler)
    )
    provider = IndstocksMarketDataProvider("t", client=client)
    stream = provider.stream()
    event = await anext(stream)
    await stream.aclose()
    await client.aclose()
    assert event.payload["kind"] == "option_chain"
    assert event.payload["expiry"] == "2099-12-22"
    assert event.payload["expiries"] == ["2099-12-29", "2099-12-22"]


# ------------------------------------------------------------- merged provider

class ListProvider(MarketDataProvider):
    def __init__(self, events, fail=None, delay=0.0):
        self.events, self.fail, self.delay, self.closed = events, fail, delay, False

    async def stream(self):
        try:
            for event in self.events:
                await asyncio.sleep(self.delay)
                yield event
            if self.fail:
                raise self.fail
        finally:
            self.closed = True


def ev(name, instrument="X"):
    return MarketEvent(name, NOW, instrument, {})


@pytest.mark.asyncio
async def test_merged_provider_yields_every_event_from_every_source():
    a, b = ListProvider([ev("a1"), ev("a2")]), ListProvider([ev("b1")])
    got = [e.event_id async for e in MergedMarketDataProvider([a, b]).stream()]
    assert sorted(got) == ["a1", "a2", "b1"]
    assert a.closed and b.closed


@pytest.mark.asyncio
async def test_merged_provider_propagates_a_source_failure_and_closes_others():
    slow = ListProvider([ev(f"s{i}") for i in range(100)], delay=0.01)
    bad = ListProvider([ev("b1")], fail=IndstocksError("auth failed"))
    with pytest.raises(IndstocksError, match="auth failed"):
        async for _ in MergedMarketDataProvider([slow, bad]).stream():
            pass
    await asyncio.sleep(0)
    assert slow.closed


def test_merged_provider_needs_a_source():
    with pytest.raises(ValueError):
        MergedMarketDataProvider([])


# ------------------------------------------------------------- storage

def test_strategy_audit_round_trip(tmp_path):
    store = SQLiteAuditStore(tmp_path / "a.sqlite3")
    store.record_strategy_audit("S01", NOW, "ENTRY_SKIPPED", {"reason": "NO_CHAIN_IN_TIME"})
    assert store.load_strategy_audit("S01") == [
        (NOW.isoformat(), "ENTRY_SKIPPED", {"reason": "NO_CHAIN_IN_TIME"})
    ]
    with pytest.raises(ValueError):
        store.record_strategy_audit("S01", datetime(2026, 1, 1), "X", {})
    store.close()


# ------------------------------------------------------------- strategy on chain quotes

from tests.test_s01_strategy import (
    CE,
    CLOSED,
    base_items,
    chain_event,
    kinds,
    make_strategy,
)


def chain_with_book(at, bid, ask, security_id="42745", delta=0.64):
    event = chain_event(at, delta=delta)
    leg = event.payload["data"]["strikes"]["24900"]["ce"]
    leg.update({"security_id": security_id, "top_bid_price": bid, "top_ask_price": ask})
    return event


def test_entry_fills_from_the_chain_snapshot_book_and_exits_on_later_bids():
    s = make_strategy()
    replay(s, base_items() + [
        chain_with_book(CLOSED + timedelta(seconds=5), 199, 200),
        chain_with_book(CLOSED + timedelta(seconds=7), 205, 206),
        chain_with_book(CLOSED + timedelta(minutes=30), 219, 220),
    ])
    assert [k for k, _ in kinds(s)] == [
        "CONFIRMED", "FILTER_PASSED", "CONTRACT_SELECTED", "ENTRY_FILLED", "EXIT_TARGET",
    ]
    assert s.audit[3].detail["price"] == 200
    assert s.audit[3].time == CLOSED + timedelta(seconds=5)


def test_entry_waits_for_a_later_snapshot_when_the_first_has_no_book():
    s = make_strategy()
    first = chain_event(CLOSED + timedelta(seconds=5))
    first.payload["data"]["strikes"]["24900"]["ce"]["security_id"] = "42745"
    replay(s, base_items() + [first, chain_with_book(CLOSED + timedelta(seconds=9), 199, 200)])
    assert kinds(s)[-1] == ("ENTRY_FILLED", None)
    assert s.audit[-1].time == CLOSED + timedelta(seconds=9)


def test_chain_security_id_must_match_the_master():
    s = make_strategy()
    replay(s, base_items() + [chain_with_book(CLOSED + timedelta(seconds=5), 199, 200, "99999")])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "NO_INSTRUMENT")


def test_top_level_provider_payload_shape_is_accepted():
    s = make_strategy()
    event = chain_with_book(CLOSED + timedelta(seconds=5), 199, 200)
    body = event.payload.pop("data")
    event.payload.update(body)
    replay(s, base_items() + [event])
    assert kinds(s)[-1] == ("ENTRY_FILLED", None)


# ------------------------------------------------------------- warm-up

def test_warm_up_primes_atr_without_decisions_and_ignores_replayed_candles():
    s = make_strategy()
    candles = [c for c in base_items() if isinstance(c, Candle)]
    used = s.warm_up(candles)
    assert used == len(candles)
    assert s.audit == []
    assert s.atr_book.atr_for(CE, candles[-1].timestamp) == pytest.approx(4.0)
    replay(s, candles)  # the same candles again after a restart: ignored
    assert s.audit == []


# ------------------------------------------------------------- runner

class FakeChainSource(ListProvider):
    def __init__(self, events, chain):
        super().__init__(events)
        self.chain = chain

    async def get_expiries(self):
        return ["2099-12-22"]

    async def get_option_chain(self, expiry):
        return self.chain

    async def get_instruments(self, source="fno"):
        return []


@pytest.mark.asyncio
async def test_paper_runner_subscribes_chain_legs_warms_up_and_runs(tmp_path):
    store = SQLiteAuditStore(tmp_path / "run.sqlite3")
    stored = Candle("NIDX:40000001", "5m", NOW - timedelta(days=1), 1, 1, 1, 1)
    store.record_candle(stored)
    chain = {"underlying_ltp": 25000, "expiry": "2099-12-22",
             "strikes": {"25000": {"ce": {"security_id": "1"}, "pe": {"security_id": "2"}}}}
    subscribed = []

    def price_factory(tokens):
        subscribed.extend(tokens)
        return ListProvider([ev("tick", "NIDX:40000001")])

    lines = []
    strategy = await run_paper_s01(
        FakeChainSource([ev("chain", "NIFTY")], chain), price_factory, store,
        max_events=2, printer=lines.append, today=date(2099, 12, 1),
    )
    assert lines[0].startswith("STORAGE | keeping all raw events")
    assert "1 stored candles used for warm-up" in lines[1]
    assert strategy.position.open_trade is None
    store.close()
