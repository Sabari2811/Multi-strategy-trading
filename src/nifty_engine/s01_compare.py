"""Replay one recorded session through S01 to compare one rule on and off.

Two comparisons use it: the fixed vs the proposed stop rule
(``--compare-s01-stops``) and the liquidity-sweep filter off vs on
(``--compare-s01-sweep``).

The option volume rule needs the ``option_volume`` events that live runs
store from 2026-12-12 on. A recorded day without any is replayed with the
volume rule off, and the result says so (``volume_rule`` False), because
otherwise every entry would be skipped for missing volume.

Inputs are only what the live paper run stored: raw LTP ticks and option-chain
snapshots for the day (``market_events``, in the order they were stored) and
completed candles from before that day for warm-up. Candles for the day are
rebuilt from the stored ticks, exactly as the live runtime builds them.
Nothing is written to the database and nothing is fetched except the F&O
instrument master (for lot sizes and tokens). Simulated fills only.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from nifty_engine.candles import CandleBuilder, CandleBuildError
from nifty_engine.indicators import IST
from nifty_engine.paper_s01 import build_s01, chain_option_tokens
from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategies.s01_config import NIFTY_SPOT_TOKEN
from nifty_engine.strategies.s01_position import PaperTrade
from nifty_engine.strategies.s01_stop import VolatilityStopRule
from nifty_engine.strategies.s01_summary import (
    format_macd_split,
    format_vwap_split,
    macd_booster_split,
    vwap_split,
)

RULES = ("fixed 1.5x", "volatility (proposed)")
SWEEP_RULES = ("sweep filter off", "sweep filter on")


@dataclass(frozen=True, slots=True)
class SessionResult:
    rule: str
    trades: list[PaperTrade]
    skips: Counter[str]
    events: int
    rejected_ticks: int
    volume_rule: bool = True
    futures_vwap: dict[str, Any] | None = None
    macd_booster: dict[str, Any] | None = None

    @property
    def net_pnl_inr(self) -> float:
        return sum(t.net_pnl_inr or 0.0 for t in self.trades)


def replay_session(
    store: SQLiteAuditStore,
    day: date,
    contracts_for_expiry: Callable[[date], list[dict[str, str]]],
    *,
    use_volatility_stop: bool,
    slippage_bps: float = 5.0,
    use_sweep_filter: bool = True,
    label: str | None = None,
) -> SessionResult:
    start = datetime.combine(day, time(9, 0), tzinfo=IST)
    end = datetime.combine(day, time(15, 45), tzinfo=IST)
    skips: Counter[str] = Counter()

    def on_audit(record):  # type: ignore[no-untyped-def]
        if record.kind == "ENTRY_SKIPPED":
            skips[str(record.detail.get("reason"))] += 1

    tokens: set[str] = set()
    has_volume = False
    for event in store.iter_market_events(start, end):
        kind = event.payload.get("kind")
        if kind == "option_chain":
            tokens.update(chain_option_tokens(event.payload))
        elif kind == "option_volume":
            has_volume = True

    strategy = build_s01(
        contracts_for_expiry, on_audit, slippage_bps,
        volume_rule=has_volume, sweep_filter=use_sweep_filter,
    )
    if use_volatility_stop:
        strategy.stop_rule = VolatilityStopRule(NIFTY_SPOT_TOKEN)

    warm = store.load_candles(NIFTY_SPOT_TOKEN, "5m", limit=500, before=start)
    warm += store.load_candles(NIFTY_SPOT_TOKEN, "15m", limit=200, before=start)
    for token in sorted(tokens):
        warm += store.load_candles(token, "5m", limit=100, before=start)
    strategy.warm_up(warm)

    builder = CandleBuilder()
    events = rejected = 0
    for event in store.iter_market_events(start, end):
        try:
            completed = builder.on_event(event)
        except CandleBuildError:
            rejected += 1
            continue
        for candle in completed:
            strategy.on_candle(candle)
        strategy.on_market_event(event)
        events += 1
    rule = label or (RULES[1] if use_volatility_stop else RULES[0])
    trades = list(strategy.position.closed_trades)
    return SessionResult(
        rule, trades, skips, events, rejected, has_volume, vwap_split(strategy, trades, day),
        macd_booster_split(strategy, trades),
    )


def format_results(
    day: date, results: list[SessionResult], title: str = "S01 STOP COMPARISON"
) -> list[str]:
    lines = [f"{title} | {day.isoformat()} | simulated fills only"]
    if results and not results[0].volume_rule:
        lines.append("  Volume rule off for this day: no option volume was recorded.")
    for r in results:
        wins = sum(1 for t in r.trades if (t.net_pnl_inr or 0) > 0)
        lines.append(
            f"  {r.rule:<22} trades {len(r.trades)} | wins {wins} | net P&L INR "
            f"{r.net_pnl_inr:.2f} | events {r.events}"
        )
        for t in r.trades:
            lines.append(
                f"    {t.trade_id} | entry {t.entry_price:g} stop {t.stop:g} target {t.target:g} "
                f"| exit {t.exit_price:g} {t.exit_reason.value if t.exit_reason else ''} "
                f"| net {t.net_pnl_inr or 0:.2f}"
            )
        if r.skips:
            top = ", ".join(f"{k} {v}" for k, v in r.skips.most_common(5))
            lines.append(f"    skipped entries: {top}")
        b = r.macd_booster
        if b and (b["boosted"] or b["plain"]):
            lines.append("  " + format_macd_split(b))
        v = r.futures_vwap
        if v and (v["setups_agree"] or v["setups_disagree"] or v["setups_no_reading"]):
            lines.append("  " + format_vwap_split(v))
    if results and results[0].events == 0:
        lines.append("  No stored ticks or chain snapshots for this day: run --paper-s01 that day first.")
    return lines


def session_days(first: date, last: date) -> list[date]:
    days, day = [], first
    while day <= last:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days
