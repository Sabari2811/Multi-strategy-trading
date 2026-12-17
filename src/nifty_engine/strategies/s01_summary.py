"""End-of-day S01 paper summary, built only from the strategy's own audit and trades."""

from collections import Counter
from datetime import date
from typing import Any

from nifty_engine.indicators import IST
from nifty_engine.strategies.s01_position import PaperTrade
from nifty_engine.strategies.s01_strategy import S01Strategy


def vwap_split(strategy: S01Strategy, trades: list[PaperTrade], day: date) -> dict[str, Any]:
    """Report only: setups and closed trades grouped by futures-VWAP agreement."""
    by_signal = getattr(strategy, "vwap_by_signal", {})
    by_trade = getattr(strategy, "signal_by_trade", {})
    readings = [d for start, d in by_signal.items()
                if start.astimezone(IST).date() == day]
    split: dict[str, Any] = {
        "setups_agree": sum(1 for d in readings if d["agrees"] is True),
        "setups_disagree": sum(1 for d in readings if d["agrees"] is False),
        "setups_no_reading": sum(1 for d in readings if d["agrees"] is None),
    }
    for key in ("agree", "disagree", "unknown"):
        split[f"trades_{key}"] = 0
        split[f"pnl_{key}_inr"] = 0.0
    for trade in trades:
        detail = by_signal.get(by_trade.get(trade.trade_id))
        agrees = None if detail is None else detail["agrees"]
        key = "unknown" if agrees is None else ("agree" if agrees else "disagree")
        split[f"trades_{key}"] += 1
        split[f"pnl_{key}_inr"] = round(split[f"pnl_{key}_inr"] + (trade.net_pnl_inr or 0.0), 2)
    return split


def format_vwap_split(split: dict[str, Any]) -> str:
    return (
        f"  futures VWAP (report only): setups agree {split['setups_agree']}, "
        f"disagree {split['setups_disagree']}, no reading {split['setups_no_reading']} | "
        f"trades agree {split['trades_agree']} (INR {split['pnl_agree_inr']:.2f}), "
        f"disagree {split['trades_disagree']} (INR {split['pnl_disagree_inr']:.2f}), "
        f"unknown {split['trades_unknown']} (INR {split['pnl_unknown_inr']:.2f})"
    )


def macd_booster_split(strategy: S01Strategy, trades: list[PaperTrade]) -> dict[str, Any]:
    """MACD booster (user 2026-12-17): trades where spot AND strike MACD agreed vs the rest."""
    by_signal = getattr(strategy, "macd_by_signal", {})
    by_trade = getattr(strategy, "signal_by_trade", {})
    split: dict[str, Any] = {"boosted": 0, "boosted_wins": 0, "boosted_pnl_inr": 0.0,
                             "plain": 0, "plain_wins": 0, "plain_pnl_inr": 0.0}
    for trade in trades:
        boosted = bool(by_signal.get(by_trade.get(trade.trade_id), {}).get("booster"))
        key = "boosted" if boosted else "plain"
        pnl = trade.net_pnl_inr or 0.0
        split[key] += 1
        split[f"{key}_wins"] += int(pnl > 0)
        split[f"{key}_pnl_inr"] = round(split[f"{key}_pnl_inr"] + pnl, 2)
    return split


def format_macd_split(split: dict[str, Any]) -> str:
    return (
        f"  MACD booster: boosted trades {split['boosted']} (won {split['boosted_wins']}, "
        f"INR {split['boosted_pnl_inr']:.2f}) | others {split['plain']} "
        f"(won {split['plain_wins']}, INR {split['plain_pnl_inr']:.2f})"
    )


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
        "futures_vwap": vwap_split(strategy, trades, day),
        "macd_booster": macd_booster_split(strategy, trades),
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
    booster = summary.get("macd_booster")
    if booster and (booster["boosted"] or booster["plain"]):
        lines.append(format_macd_split(booster))
    vwap = summary.get("futures_vwap")
    if vwap and (vwap["setups_agree"] or vwap["setups_disagree"] or vwap["setups_no_reading"]):
        lines.append(format_vwap_split(vwap))
    if summary["open_position"]:
        lines.append(f"  still open: {summary['open_position']}")
    return lines
