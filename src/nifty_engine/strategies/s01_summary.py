"""End-of-day S01 paper summary, built only from the strategy's own audit and trades."""

from collections import Counter
from datetime import date
from typing import Any

from nifty_engine.indicators import IST
from nifty_engine.strategies.s01_strategy import S01Strategy


def session_summary(strategy: S01Strategy, day: date) -> dict[str, Any]:
    """Counts and P&L for one IST session; nothing is estimated."""
    records = [r for r in strategy.audit if r.time.astimezone(IST).date() == day]
    trades = [
        t for t in strategy.position.closed_trades
        if t.entry_time.astimezone(IST).date() == day
    ]
    skips = Counter(str(r.detail.get("reason")) for r in records if r.kind == "ENTRY_SKIPPED")
    pnl = [t.net_pnl_inr or 0.0 for t in trades]
    wins = sum(1 for p in pnl if p > 0)
    open_trade = strategy.position.open_trade
    return {
        "date": day.isoformat(),
        "setups_confirmed": sum(1 for r in records if r.kind == "CONFIRMED"),
        "entries": sum(1 for r in records if r.kind == "ENTRY_FILLED"),
        "trades_closed": len(trades),
        "wins": wins,
        "losses": len(trades) - wins,
        "win_rate_pct": round(100.0 * wins / len(trades), 1) if trades else None,
        "net_pnl_inr": round(sum(pnl), 2),
        "exits": dict(Counter(t.exit_reason.value for t in trades if t.exit_reason)),
        "skips": dict(skips.most_common()),
        "open_position": open_trade.trade_id if open_trade is not None else None,
    }


def format_summary(summary: dict[str, Any]) -> list[str]:
    rate = summary["win_rate_pct"]
    rate_text = "n/a" if rate is None else f"{rate:g}%"
    head = (
        f"S01 SESSION SUMMARY {summary['date']} | setups {summary['setups_confirmed']} | "
        f"entries {summary['entries']} | closed {summary['trades_closed']} "
        f"(won {summary['wins']}, lost {summary['losses']}, win rate "
        f"{rate_text}) | net P&L INR {summary['net_pnl_inr']:.2f}"
    )
    lines = [head]
    if summary["exits"]:
        lines.append("  exits: " + ", ".join(f"{k} {v}" for k, v in summary["exits"].items()))
    if summary["skips"]:
        lines.append("  skipped entries: " + ", ".join(f"{k} {v}" for k, v in summary["skips"].items()))
    if summary["open_position"]:
        lines.append(f"  still open: {summary['open_position']}")
    return lines
