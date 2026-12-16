import json
import threading
import urllib.request
from datetime import UTC, date, datetime
from http.server import ThreadingHTTPServer

import pytest

from nifty_engine.dashboard import _connect, _handler, build_state
from nifty_engine.models import Candle
from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategies.s01_config import NIFTY_SPOT_TOKEN

DAY = date(2026, 12, 15)
OPT = "NFO:12345"


def _trade(trade_id, entry, exit_=None, **extra):
    data = {
        "trade_id": trade_id, "instrument": OPT, "direction": "LONG_CALL", "quantity": 150,
        "entry_time": entry, "entry_price": 100.0, "atr": 10.0, "stop": 85.0, "target": 130.0,
        "exit_time": exit_, "exit_price": None, "exit_reason": None, "fees_inr": 40.0,
    }
    data.update(extra)
    return data


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "t.sqlite3"
    store = SQLiteAuditStore(path)
    # Previous IST day (must be excluded): 2026-12-14 15:00 IST.
    store.record_strategy_audit("S01", datetime(2026, 12, 14, 9, 30, tzinfo=UTC), "CONFIRMED", {})
    store.record_strategy_audit("S01", datetime(2026, 12, 15, 4, 0, tzinfo=UTC), "CONFIRMED", {})
    store.record_strategy_audit("S01", datetime(2026, 12, 15, 4, 1, tzinfo=UTC), "ENTRY_FILLED", {})
    store.record_strategy_audit(
        "S01", datetime(2026, 12, 15, 5, 0, tzinfo=UTC), "ENTRY_SKIPPED", {"reason": "DAILY_LIMIT"}
    )
    won = _trade("a", "2026-12-15T04:01:00+00:00", "2026-12-15T04:30:00+00:00",
                 exit_price=130.0, exit_reason="TARGET")
    store.save_paper_trade("S01", "a", datetime.fromisoformat(won["entry_time"]), False, won)
    still_open = _trade("b", "2026-12-15T06:00:00+00:00")
    store.save_paper_trade("S01", "b", datetime.fromisoformat(still_open["entry_time"]), True,
                           still_open)
    for minute in (0, 5):
        store.record_candle(Candle(NIFTY_SPOT_TOKEN, "5m",
                                   datetime(2026, 12, 15, 4, minute, tzinfo=UTC),
                                   100, 110, 90, 105, None))
    # 2026-12-14 20:00 UTC is 2026-12-15 01:30 IST: inside the IST day, before 00:00 UTC.
    store.record_candle(Candle(NIFTY_SPOT_TOKEN, "5m", datetime(2026, 12, 14, 20, 0, tzinfo=UTC),
                               1, 1, 1, 1, None))
    store.record_candle(Candle(NIFTY_SPOT_TOKEN, "5m", datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
                               1, 1, 1, 1, None))
    store.close()
    return path


def test_state_counts_one_ist_session_from_stored_rows(db):
    conn = _connect(db)
    state = build_state(conn, DAY, datetime(2026, 12, 15, 7, 0, tzinfo=UTC))
    k = state["kpis"]
    assert (k["setups_confirmed"], k["entries"], k["trades_closed"], k["wins"]) == (1, 1, 1, 1)
    assert k["net_pnl_inr"] == (130.0 - 100.0) * 150 - 40.0
    assert state["skips"] == {"DAILY_LIMIT": 1}
    assert state["exits"] == {"TARGET": 1}
    assert state["open_trade"]["trade_id"] == "b"
    # No tick stored for the open leg: no invented mark or open P&L.
    assert state["open_trade"]["mark"] is None
    assert state["open_trade"]["unrealized_pnl_inr"] is None
    assert len(state["candles"]) == 3
    assert state["feed_stale"] is True
    assert state["days"] == ["2026-12-15", "2026-12-14"]


def test_dashboard_is_read_only(db):
    conn = _connect(db)
    with pytest.raises(Exception, match="readonly"):
        conn.execute("DELETE FROM paper_trades")


def test_http_api_serves_page_and_state(db):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(db))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as page:
            assert b"S01" in page.read()
        with urllib.request.urlopen(base + "/api/state?date=2026-12-15") as res:
            assert json.loads(res.read())["kpis"]["trades_closed"] == 1
    finally:
        server.shutdown()
