"""NIFTY futures volume check for a possible S01 VWAP source (read-only)."""

from datetime import UTC, date, datetime, timedelta

from nifty_engine.futures_vwap import (
    format_reports,
    nearest_nifty_future,
    publish_lag_seconds,
    session_reports,
)
from nifty_engine.indicators import IST
from nifty_engine.models import Candle


def row(kind="FUTIDX", expiry="12/29/2026 14:30", sid="1", under="NIFTY", exch="NSE"):
    return {"EXCH": exch, "INSTRUMENT_NAME": kind, "UNDERLYING_SCRIP_NAME": under,
            "EXPIRY_DATE": expiry, "SECURITY_ID": sid}


def test_picks_nearest_unexpired_nifty_index_future():
    rows = [
        row(expiry="11/24/2026 14:30", sid="old"),
        row(expiry="01/26/2027 14:30", sid="far"),
        row(sid="near"),
        row(kind="OPTIDX", sid="opt"),
        row(under="BANKNIFTY", sid="bank"),
        row(exch="BSE", sid="bse"),
    ]
    assert nearest_nifty_future(rows, date(2026, 12, 16))["SECURITY_ID"] == "near"
    assert nearest_nifty_future(rows, date(2027, 2, 1)) is None


def candle(minutes, volume, price=26000.0, day=datetime(2026, 12, 15, 3, 45, tzinfo=UTC)):
    return Candle("NFO_1", "5m", day + timedelta(minutes=minutes),
                  price, price + 10, price - 10, price, volume)


def test_reports_volume_coverage_and_session_vwap():
    reports = session_reports([candle(0, 100), candle(5, 300, price=26100)])
    assert len(reports) == 1
    r = reports[0]
    assert (r.candles, r.with_volume, r.zero_volume) == (2, 2, 0)
    assert r.vwap == 26075.0  # (26000*100 + 26100*300) / 400
    assert format_reports("NIFTY FUT", reports)[-1].endswith("futures VWAP is computable.")


def test_missing_volume_fails_closed_and_sessions_split():
    other_day = datetime(2026, 12, 16, 3, 45, tzinfo=UTC)
    reports = session_reports([candle(0, 100), candle(5, None), candle(0, 50, day=other_day)])
    assert [r.vwap for r in reports] == [None, 26000.0]
    assert "lack volume" in format_reports("X", reports)[-1]
    assert "not usable" in format_reports("X", [])[-1]


def test_publish_lag():
    end = datetime(2026, 12, 16, 4, 0, tzinfo=UTC)
    assert publish_lag_seconds(end, end + timedelta(seconds=7.5)) == 7.5
    assert publish_lag_seconds(end, None) is None


# ------------------------------------------------------------ report-only S01 use

import asyncio

from nifty_engine.futures_vwap import futures_vwap_at
from nifty_engine.models import MarketEvent
from nifty_engine.strategies.replay import replay
from tests.test_s01_strategy import (
    CLOSED,
    CONFIRM_START,
    base_items,
    chain_event,
    kinds,
    make_strategy,
    quote_event,
)

OPEN = datetime(2026, 12, 3, 3, 45, tzinfo=UTC)


def fut_rows(closes, volumes, start=OPEN):
    return [{"start": (start + timedelta(minutes=5 * i)).isoformat(), "high": c + 5,
             "low": c - 5, "close": c, "volume": v}
            for i, (c, v) in enumerate(zip(closes, volumes, strict=True))]


def test_vwap_at_signal_uses_session_candles_up_to_the_signal_only():
    rows = fut_rows([100, 110, 120], [10, 10, 10])
    signal = OPEN + timedelta(minutes=5)
    reading = futures_vwap_at(rows + fut_rows([1], [1], start=OPEN - timedelta(days=1)), signal)
    assert reading.reason == "OK" and reading.vwap == 105.0 and reading.close == 110
    assert reading.side() == "ABOVE"
    assert futures_vwap_at(rows, OPEN + timedelta(minutes=20)).reason == "SIGNAL_CANDLE_MISSING"
    assert futures_vwap_at(fut_rows([100, 110], [10, None]), signal).reason == "VOLUME_UNKNOWN"
    assert futures_vwap_at(fut_rows([100, 110], [0, 0]), signal).reason == "ZERO_VOLUME"
    assert futures_vwap_at(None, signal).reason == "NO_DATA"
    assert futures_vwap_at([{"start": "x"}], signal).reason == "MALFORMED"


def vwap_event(at, rows):
    return MarketEvent(f"fv-{at}", at, "NIFTY_FUT", {
        "kind": "futures_vwap", "signal_start": CONFIRM_START.isoformat(), "candles": rows,
    })


def session_rows(signal_close):
    n = int((CONFIRM_START - OPEN).total_seconds() // 300) + 1
    return fut_rows([26000.0] * (n - 1) + [signal_close], [100] * n)


def test_strategy_requests_and_logs_futures_vwap_without_blocking_the_entry():
    s = make_strategy()
    requested = []
    s.request_futures_vwap = lambda start, deadline: requested.append((start, deadline))
    replay(s, base_items() + [
        vwap_event(CLOSED + timedelta(seconds=4), session_rows(25900.0)),  # below VWAP
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    assert requested == [(CONFIRM_START, CLOSED + timedelta(seconds=90))]
    vwap = next(r.detail for r in s.audit if r.kind == "FUTURES_VWAP")
    assert (vwap["side"], vwap["agrees"], vwap["reason"]) == ("BELOW", False, "OK")
    assert ("ENTRY_FILLED", None) in kinds(s)  # report only: a LONG below VWAP still trades
    trade_id = next(r.detail["trade_id"] for r in s.audit if r.kind == "ENTRY_FILLED")
    assert s.signal_by_trade[trade_id] == CONFIRM_START


def test_failed_or_duplicate_vwap_events_are_logged_once_and_never_block():
    s = make_strategy()
    failed = MarketEvent("f", CLOSED + timedelta(seconds=3), "NIFTY_FUT", {
        "kind": "futures_vwap", "signal_start": CONFIRM_START.isoformat(), "error": "HTTP 500"})
    replay(s, base_items() + [
        failed, vwap_event(CLOSED + timedelta(seconds=4), session_rows(26100.0)),
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    logs = [r.detail for r in s.audit if r.kind == "FUTURES_VWAP"]
    assert len(logs) == 1 and logs[0]["reason"] == "REQUEST_FAILED" and logs[0]["agrees"] is None
    assert ("ENTRY_FILLED", None) in kinds(s)


def test_summary_splits_trades_by_vwap_agreement():
    from nifty_engine.strategies.s01_summary import format_summary, session_summary

    s = make_strategy()
    replay(s, base_items() + [
        vwap_event(CLOSED + timedelta(seconds=4), session_rows(26100.0)),  # above: agrees
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
        quote_event(CLOSED + timedelta(minutes=20), 230, 231),
    ])
    split = session_summary(s, CONFIRM_START.astimezone(IST).date())["futures_vwap"]
    assert split["setups_agree"] == 1 and split["trades_agree"] == 1
    assert split["pnl_agree_inr"] > 0 and split["trades_unknown"] == 0
    text = format_summary(session_summary(s, CONFIRM_START.astimezone(IST).date()))
    assert any("futures VWAP (report only)" in line for line in text)


def test_fetcher_retries_until_signal_candle_then_yields_one_event():
    from nifty_engine.paper_s01 import FuturesVWAPFetcher

    class History:
        def __init__(self):
            self.calls = 0

        async def get_historical_candles(self, codes, interval, start_ms, end_ms):
            self.calls += 1
            ts = int(CONFIRM_START.timestamp())
            rows = [] if self.calls == 1 else [{"ts": ts, "o": 1, "h": 2, "l": 1, "c": 2, "v": 9}]
            return {codes[0]: {"candles": rows}}

    history = History()
    fetcher = FuturesVWAPFetcher(history, "NFO_99", retry_seconds=0,
                                 now=lambda: CLOSED + timedelta(seconds=10))
    fetcher.request(CONFIRM_START, CLOSED + timedelta(seconds=90))

    async def first():
        stream = fetcher.stream()
        event = await anext(stream)
        await stream.aclose()
        return event

    event = asyncio.run(first())
    assert history.calls == 2
    assert event.payload["kind"] == "futures_vwap" and event.payload["candles"][0]["volume"] == 9
