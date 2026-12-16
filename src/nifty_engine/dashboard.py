"""Read-only local S01 paper-trading dashboard.

Serves one page on 127.0.0.1 that reads the same SQLite file the paper run writes
(``data/trading.sqlite3`` by default). It opens the database read-only, never writes,
never calls INDstocks and has no order path. Every number it shows comes from rows the
paper run stored; nothing is estimated or filled in.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from nifty_engine.indicators import IST
from nifty_engine.strategies.s01_config import NIFTY_SPOT_TOKEN

STRATEGY_ID = "S01"
FEED_STALE_SECONDS = 30.0  # matches the S01 snapshot-age rule


def _connect(path: str | Path) -> sqlite3.Connection:
    uri = f"file:{Path(path).resolve().as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    return connection


def _day_bounds_utc(day: date) -> tuple[str, str]:
    start = datetime.combine(day, datetime.min.time(), tzinfo=IST)
    end = start + timedelta(days=1)
    return start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat()


def _in_day(value: str, day: date) -> bool:
    return datetime.fromisoformat(value).astimezone(IST).date() == day


def _latest_price(connection: sqlite3.Connection, instrument: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT event_timestamp, payload_json FROM market_events "
        "WHERE instrument = ? ORDER BY event_timestamp DESC LIMIT 1",
        (instrument,),
    ).fetchone()
    if row is None:
        return None
    ltp = json.loads(row["payload_json"]).get("ltp")
    if ltp is None:
        return None
    return {"time": row["event_timestamp"], "ltp": float(ltp)}


def session_days(connection: sqlite3.Connection) -> list[str]:
    """IST dates that have S01 audit rows or trades, newest first."""
    stamps = [r[0] for r in connection.execute(
        "SELECT timestamp FROM strategy_audit WHERE strategy_id = ?", (STRATEGY_ID,)
    )]
    stamps += [r[0] for r in connection.execute(
        "SELECT entry_time FROM paper_trades WHERE strategy_id = ?", (STRATEGY_ID,)
    )]
    days = {datetime.fromisoformat(s).astimezone(IST).date().isoformat() for s in stamps}
    return sorted(days, reverse=True)


def build_state(connection: sqlite3.Connection, day: date, now: datetime) -> dict[str, Any]:
    """Everything the page shows for one IST session, from stored rows only."""
    audit = []
    for row in connection.execute(
        "SELECT timestamp, kind, detail_json FROM strategy_audit "
        "WHERE strategy_id = ? ORDER BY timestamp, audit_id",
        (STRATEGY_ID,),
    ):
        if _in_day(row["timestamp"], day):
            audit.append({
                "time": row["timestamp"], "kind": row["kind"],
                "detail": json.loads(row["detail_json"]),
            })

    trades = []
    for row in connection.execute(
        "SELECT payload_json FROM paper_trades WHERE strategy_id = ? ORDER BY entry_time",
        (STRATEGY_ID,),
    ):
        trade = json.loads(row["payload_json"])
        if _in_day(trade["entry_time"], day):
            entry, exit_price = trade["entry_price"], trade.get("exit_price")
            trade["net_pnl_inr"] = (
                None if exit_price is None
                else round((exit_price - entry) * trade["quantity"] - trade.get("fees_inr", 0.0), 2)
            )
            trades.append(trade)

    closed = [t for t in trades if t["net_pnl_inr"] is not None]
    open_trade = next((t for t in trades if t.get("exit_time") is None), None)
    if open_trade is not None:
        mark = _latest_price(connection, open_trade["instrument"])
        open_trade = dict(open_trade)
        open_trade["mark"] = mark
        open_trade["unrealized_pnl_inr"] = (
            None if mark is None
            else round((mark["ltp"] - open_trade["entry_price"]) * open_trade["quantity"], 2)
        )

    wins = sum(1 for t in closed if t["net_pnl_inr"] > 0)
    skips = Counter(
        str(a["detail"].get("reason")) for a in audit if a["kind"] == "ENTRY_SKIPPED"
    )
    summary_rows = [a for a in audit if a["kind"] == "SESSION_SUMMARY"]

    start, end = _day_bounds_utc(day)
    candles = [
        {"t": r["timestamp"], "o": r["open"], "h": r["high"], "l": r["low"], "c": r["close"]}
        for r in connection.execute(
            "SELECT timestamp, open, high, low, close FROM candles "
            "WHERE instrument = ? AND timeframe = '5m' AND timestamp >= ? AND timestamp < ? "
            "ORDER BY timestamp",
            (NIFTY_SPOT_TOKEN, start, end),
        )
    ]

    spot = _latest_price(connection, NIFTY_SPOT_TOKEN)
    feed_age = None
    if spot is not None:
        feed_age = (now - datetime.fromisoformat(spot["time"])).total_seconds()

    return {
        "date": day.isoformat(),
        "generated_at": now.isoformat(),
        "days": session_days(connection),
        "kpis": {
            "setups_confirmed": sum(1 for a in audit if a["kind"] == "CONFIRMED"),
            "entries": sum(1 for a in audit if a["kind"] == "ENTRY_FILLED"),
            "trades_closed": len(closed),
            "wins": wins,
            "losses": len(closed) - wins,
            "win_rate_pct": round(100.0 * wins / len(closed), 1) if closed else None,
            "net_pnl_inr": round(sum(t["net_pnl_inr"] for t in closed), 2),
            "skips_total": sum(skips.values()),
        },
        "skips": dict(skips.most_common()),
        "exits": dict(Counter(t["exit_reason"] for t in closed if t.get("exit_reason"))),
        "trades": trades,
        "open_trade": open_trade,
        "session_summary": summary_rows[-1]["detail"] if summary_rows else None,
        "spot": spot,
        "feed_age_seconds": None if feed_age is None else round(feed_age, 1),
        "feed_stale": feed_age is None or feed_age > FEED_STALE_SECONDS,
        "candles": candles,
        "events": audit[-200:],
    }


def _handler(db_path: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:  # keep the terminal quiet
            return

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path == "/":
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
                return
            if url.path != "/api/state":
                self._send(404, b"not found", "text/plain")
                return
            query = parse_qs(url.query)
            now = datetime.now(IST)
            try:
                day = date.fromisoformat(query.get("date", [now.date().isoformat()])[0])
                connection = _connect(db_path)
                try:
                    state = build_state(connection, day, now)
                finally:
                    connection.close()
            except (ValueError, sqlite3.Error) as exc:
                body = json.dumps({"error": str(exc)}).encode("utf-8")
                self._send(500, body, "application/json")
                return
            self._send(200, json.dumps(state).encode("utf-8"), "application/json")

    return Handler


def serve_dashboard(db_path: str | Path, host: str = "127.0.0.1", port: int = 8050) -> None:
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found; run --paper-s01 once to create it")
    server = ThreadingHTTPServer((host, port), _handler(path))
    print(f"S01 DASHBOARD | read-only | {path} | open http://{host}:{port}/  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    finally:
        server.server_close()


PAGE = (Path(__file__).with_name("dashboard.html")).read_text(encoding="utf-8")
