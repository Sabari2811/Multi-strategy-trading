"""Historical candle backfill (documented INDstocks format) and the S01 status line."""

from datetime import UTC, datetime, timedelta

import pytest

from nifty_engine.backfill import (
    BackfillTarget,
    backfill_candles,
    parse_candles,
    resolve_spot_history_code,
)
from nifty_engine.indstocks import IndstocksError
from nifty_engine.paper_s01 import StatusProvider, backfill_targets
from nifty_engine.storage import SQLiteAuditStore

OPEN = datetime(2026, 12, 10, 3, 45, tzinfo=UTC)  # 09:15 IST
NOW = datetime(2026, 12, 10, 5, 2, tzinfo=UTC)  # 10:32 IST


def row(minutes_after_open, o=100, h=102, low=99, c=101, v=1000):
    ts = int((OPEN + timedelta(minutes=minutes_after_open)).timestamp())
    return {"ts": ts, "o": o, "h": h, "l": low, "c": c, "v": v}


def test_parse_keeps_completed_on_grid_candles_with_open_time_as_start():
    candles, skipped = parse_candles([row(0), row(5)], "NFO:1", "5m", NOW)
    assert skipped == 0
    assert [c.timestamp for c in candles] == [OPEN, OPEN + timedelta(minutes=5)]
    assert (candles[0].open, candles[0].high, candles[0].low, candles[0].close) == (100, 102, 99, 101)
    assert candles[0].volume == 1000


def test_parse_drops_a_candle_that_has_not_finished():
    # 10:30 IST 5m candle ends 10:35, after NOW (10:32): not stored.
    candles, skipped = parse_candles([row(70), row(75)], "NFO:1", "5m", NOW)
    assert [c.timestamp for c in candles] == [OPEN + timedelta(minutes=70)]
    assert skipped == 1


@pytest.mark.parametrize(
    "bad",
    [
        row(-15),  # pre-open
        row(3),  # off the 09:15 grid
        row(380),  # 15:35 IST, after close
        row(0, h=98),  # high below open/close
        {"ts": "x", "o": 1, "h": 1, "l": 1, "c": 1},
        {"o": 1, "h": 1, "l": 1, "c": 1},
        row(0, o=None),
    ],
)
def test_parse_skips_bad_rows_without_repairing(bad):
    candles, skipped = parse_candles([bad], "NFO:1", "5m", NOW + timedelta(days=1))
    assert (candles, skipped) == ([], 1)


def test_parse_keeps_missing_or_negative_volume_as_none():
    candles, _ = parse_candles([row(0, v=None), row(5, v=-1)], "NFO:1", "5m", NOW)
    assert [c.volume for c in candles] == [None, None]


def test_fifteen_minute_grid():
    candles, skipped = parse_candles([row(15), row(20)], "X", "15m", NOW)
    assert [c.timestamp for c in candles] == [OPEN + timedelta(minutes=15)]
    assert skipped == 1


class FakeHistory:
    def __init__(self, data=None, fail_codes=()):
        self.calls = []
        self.data = data or {}
        self.fail_codes = set(fail_codes)

    async def get_historical_candles(self, scrip_codes, interval, start_ms, end_ms):
        self.calls.append((tuple(scrip_codes), interval, start_ms, end_ms))
        if self.fail_codes & set(scrip_codes):
            raise IndstocksError("HTTP 400")
        return {code: self.data[code] for code in scrip_codes if code in self.data}


@pytest.mark.asyncio
async def test_backfill_batches_by_five_stores_and_reports(tmp_path):
    store = SQLiteAuditStore(tmp_path / "b.sqlite3")
    tokens = [f"NFO:{i}" for i in range(7)]
    targets = backfill_targets("NSE_40000001", tokens)
    data = {f"NFO_{i}": {"candles": [row(0), row(5)]} for i in range(6)}  # NFO_6 missing
    data["NSE_40000001"] = {"candles": [row(0), row(15)]}
    source = FakeHistory(data)

    report = await backfill_candles(source, store, targets, now=NOW, pause_seconds=0)

    assert [(len(codes), interval) for codes, interval, *_ in source.calls] == [
        (5, "5minute"), (3, "5minute"), (1, "15minute"),
    ]
    _, _, start_ms, end_ms = source.calls[0]
    assert end_ms - start_ms == 7 * 86_400_000
    assert report.stored[("NFO:0", "5m")] == 2
    assert report.stored[("NIDX:40000001", "15m")] == 2
    assert report.missing == ["NFO_6 5minute"]
    assert len(store.load_candles("NFO:3", "5m")) == 2
    store.close()


@pytest.mark.asyncio
async def test_failed_request_is_reported_and_others_continue(tmp_path):
    store = SQLiteAuditStore(tmp_path / "f.sqlite3")
    targets = [
        BackfillTarget("NSE_40000001", "NIDX:40000001", "5m"),
        BackfillTarget("NSE_40000001", "NIDX:40000001", "15m"),
    ]
    source = FakeHistory({"NSE_40000001": {"candles": [row(0)]}})
    source.fail_codes = set()

    async def flaky(codes, interval, start_ms, end_ms):
        if interval == "5minute":
            raise IndstocksError("HTTP 400 invalid scrip")
        return {"NSE_40000001": {"candles": [row(0)]}}

    source.get_historical_candles = flaky
    report = await backfill_candles(source, store, targets, now=NOW, pause_seconds=0)
    assert len(report.failed_requests) == 1
    assert report.stored[("NIDX:40000001", "15m")] == 1
    store.close()


@pytest.mark.asyncio
async def test_backfill_never_overwrites_a_stored_candle(tmp_path):
    store = SQLiteAuditStore(tmp_path / "o.sqlite3")
    source = FakeHistory({"NFO_1": {"candles": [row(0, c=101)]}})
    target = [BackfillTarget("NFO_1", "NFO:1", "5m")]
    await backfill_candles(source, store, target, now=NOW, pause_seconds=0)
    source.data["NFO_1"] = {"candles": [row(0, c=100.5)]}
    report = await backfill_candles(source, store, target, now=NOW, pause_seconds=0)
    assert report.stored[("NFO:1", "5m")] == 0
    assert store.load_candles("NFO:1", "5m")[0].close == 101
    store.close()


@pytest.mark.asyncio
async def test_backfill_argument_validation(tmp_path):
    store = SQLiteAuditStore(tmp_path / "v.sqlite3")
    with pytest.raises(ValueError):
        await backfill_candles(FakeHistory(), store, [], now=datetime(2026, 12, 10))
    with pytest.raises(ValueError):
        await backfill_candles(FakeHistory(), store, [], now=NOW, lookback=timedelta(days=8))
    with pytest.raises(ValueError):
        await backfill_candles(
            FakeHistory(), store, [BackfillTarget("A", "A", "1m")], now=NOW
        )
    store.close()


# ------------------------------------------------------------- status line

class Ticks:
    def __init__(self, events):
        self.events = events

    async def stream(self):
        for event in self.events:
            yield event


class StubStrategy:
    audit = ()
    position = type("P", (), {"closed_trades": [], "open_trade": None})()

    def readiness(self):
        return {"setups": False, "filter": False, "warm_option_atr": 3,
                "position": "FLAT", "trades_closed": 0}


@pytest.mark.asyncio
async def test_status_provider_counts_and_prints_on_schedule():
    from nifty_engine.models import MarketEvent

    events = [
        MarketEvent("t1", NOW, "NFO:1", {"mode": "ltp"}),
        MarketEvent("c1", NOW, "NIFTY", {"kind": "option_chain"}),
        MarketEvent("t2", NOW, "NFO:1", {"mode": "ltp"}),
    ]
    clock_values = iter([0.0, 10.0, 61.0, 61.0, 70.0])
    lines = []
    provider = StatusProvider(
        Ticks(events), StubStrategy(), lines.append, 60.0, clock=lambda: next(clock_values)
    )
    got = [e.event_id async for e in provider.stream()]
    assert got == ["t1", "c1", "t2"]
    assert (provider.ticks, provider.chains) == (2, 1)
    assert len(lines) == 2  # one status line, then the partial session summary at stop
    assert "ticks 1 | chain snapshots 1" in lines[0]
    assert lines[1].startswith("S01 SESSION SUMMARY 2026-12-10")
    assert lines[1].endswith("run stopped before 15:15 IST")
    assert "warm option ATR 3" in lines[0]


@pytest.mark.asyncio
async def test_paper_runner_backfills_before_warm_up(tmp_path):
    from datetime import date

    from nifty_engine.models import MarketEvent
    from nifty_engine.paper_s01 import run_paper_s01
    from tests.test_s01_live_data import FakeChainSource, ListProvider

    store = SQLiteAuditStore(tmp_path / "r.sqlite3")
    chain = {"underlying_ltp": 25000, "expiry": "2099-12-22",
             "strikes": {"25000": {"ce": {"security_id": "1"}}}}
    spot_rows = [row(0, 25000, 25020, 24990, 25010), row(15, 25010, 25030, 25000, 25020)]
    history = FakeHistory({"NIDX_26000": {"candles": spot_rows},
                           "NFO_1": {"candles": [row(0)]}})
    lines = []
    await run_paper_s01(
        FakeChainSource([MarketEvent("c", NOW, "NIFTY", {})], chain),
        lambda tokens: ListProvider([]),
        store, max_events=1, printer=lines.append, today=date(2099, 12, 1),
        historical=history,
    )
    assert "SPOT HISTORY | using NIDX_26000" in lines
    backfill_line = next(line for line in lines if line.startswith("BACKFILL |"))
    assert "new spot 5m 2" in backfill_line and "new spot 15m 2" in backfill_line
    assert "new option 5m 1" in backfill_line
    assert any("stored candles used for warm-up" in line and "5 stored" in line for line in lines)
    assert any(line.startswith("WARM-UP |") for line in lines)
    store.close()


@pytest.mark.asyncio
async def test_spot_code_resolver_skips_failures_and_wrong_instruments():
    history = FakeHistory(
        {
            "NIDX_40000001": {"candles": []},
            "NSE_40000001": {"candles": [row(0, 101, 102, 100, 101)]},  # some other price series
            "NSE_26000": {"candles": [row(0, 25000, 25010, 24990, 25005)]},
        },
        fail_codes={"NIDX_26000"},
    )
    result = await resolve_spot_history_code(
        history, ["NIDX_40000001", "NIDX_26000", "NSE_40000001", "NSE_26000"], 25050.0,
        now=NOW, pause_seconds=0,
    )
    assert result.code == "NSE_26000"
    assert [call[0] for call in history.calls] == [
        ("NIDX_40000001",), ("NIDX_26000",), ("NSE_40000001",), ("NSE_26000",)
    ]
    assert "no candles" in result.attempts[0]
    assert "request failed" in result.attempts[1]
    assert "does not match" in result.attempts[2]


@pytest.mark.asyncio
async def test_spot_code_resolver_returns_none_without_a_match_or_valid_spot():
    history = FakeHistory({"A": {"candles": [row(0, 101, 102, 100, 101)]}})
    assert (await resolve_spot_history_code(history, ["A"], 25000.0, now=NOW)).code is None
    none_spot = await resolve_spot_history_code(history, ["A"], float("nan"), now=NOW)
    assert none_spot.code is None
    assert len(history.calls) == 1  # no request without a spot price to check against


@pytest.mark.asyncio
async def test_paper_runner_skips_spot_backfill_when_no_code_matches(tmp_path):
    from datetime import date

    from nifty_engine.models import MarketEvent
    from nifty_engine.paper_s01 import run_paper_s01
    from tests.test_s01_live_data import FakeChainSource, ListProvider

    store = SQLiteAuditStore(tmp_path / "r.sqlite3")
    chain = {"underlying_ltp": 25000, "expiry": "2099-12-22",
             "strikes": {"25000": {"ce": {"security_id": "1"}}}}
    history = FakeHistory({"NFO_1": {"candles": [row(0)]}})
    lines = []
    await run_paper_s01(
        FakeChainSource([MarketEvent("c", NOW, "NIFTY", {})], chain),
        lambda tokens: ListProvider([]),
        store, max_events=1, printer=lines.append, today=date(2099, 12, 1),
        historical=history,
    )
    assert "SPOT HISTORY | no code matched; spot warms from live candles only" in lines
    assert sum(line.startswith("SPOT HISTORY tried") for line in lines) == 4
    backfill_line = next(line for line in lines if line.startswith("BACKFILL |"))
    assert "new spot 5m 0" in backfill_line and "missing 0" in backfill_line
    store.close()
