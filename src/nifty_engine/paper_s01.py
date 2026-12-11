"""Run Strategy 01 in PAPER mode on live read-only INDstocks data.

Two read-only sources are merged into one persisted stream:

* the option-chain poller (delta, OI, top bid/ask, security ids), and
* the LTP WebSocket for NIFTY spot and every option leg in the first chain
  snapshot, so completed option candles exist for ATR(14).

Before live data starts, completed historical candles (spot 5m and 15m, and
5m for every subscribed option leg, up to 7 days back) are backfilled into
SQLite, then every stored completed candle warms up MACD, ADX/EMA and
option ATR. A status line is printed about once a minute. Every S01 decision is written to the
``strategy_audit`` table and printed. All fills are simulated; this module
has no order placement path.
"""

import time
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from nifty_engine.backfill import (
    SPOT_HISTORY_CANDIDATES,
    BackfillTarget,
    HistoricalSource,
    backfill_candles,
    resolve_spot_history_code,
)
from nifty_engine.engine import ParallelStrategyEngine
from nifty_engine.execution import PaperExecutionEngine
from nifty_engine.indicators import IST
from nifty_engine.indstocks import filter_nifty_option_contracts, nearest_listed_expiry
from nifty_engine.market_data import MarketDataProvider, MergedMarketDataProvider
from nifty_engine.models import Candle, MarketEvent
from nifty_engine.runtime import run_paper_runtime
from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategies.s01 import S01SignalEngine
from nifty_engine.strategies.s01_config import (
    NIFTY_SPOT_TOKEN,
    approved_contract_config,
    approved_filter_config,
    approved_position_config,
    approved_signal_config,
)
from nifty_engine.strategies.s01_filter import S01EntryFilter
from nifty_engine.strategies.s01_position import (
    PaperTrade,
    S01PaperPosition,
    trade_from_dict,
    trade_to_dict,
)
from nifty_engine.strategies.s01_strategy import AuditRecord, ExitSource, S01Strategy
from nifty_engine.strategy import StrategyWorker


class ChainSource(Protocol):
    """The read-only chain poller (``IndstocksMarketDataProvider`` in live use)."""

    def stream(self) -> AsyncIterator[MarketEvent]: ...

    async def get_expiries(self) -> list[str]: ...

    async def get_option_chain(self, expiry: str) -> dict[str, Any]: ...

    async def get_instruments(self, source: str = "fno") -> list[dict[str, str]]: ...


class StatusProvider(MarketDataProvider):
    """Pass events through unchanged; print a status line about once a minute."""

    def __init__(
        self,
        inner: MarketDataProvider,
        strategy: S01Strategy,
        printer: Callable[[str], None],
        every_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner, self._strategy, self._printer = inner, strategy, printer
        self._every, self._clock = every_seconds, clock
        self.ticks = 0
        self.chains = 0

    async def stream(self) -> AsyncIterator[MarketEvent]:
        source = self._inner.stream()
        next_at = self._clock() + self._every
        try:
            async for event in source:
                if event.payload.get("mode") == "ltp":
                    self.ticks += 1
                elif event.payload.get("kind") == "option_chain":
                    self.chains += 1
                if self._clock() >= next_at:
                    next_at = self._clock() + self._every
                    self._printer(self.line())
                yield event
        finally:
            close = getattr(source, "aclose", None)
            if close is not None:
                await close()

    def line(self) -> str:
        r = self._strategy.readiness()
        local = datetime.now(IST).strftime("%H:%M:%S")
        return (
            f"[STATUS {local}] ticks {self.ticks} | chain snapshots {self.chains} | "
            f"setups ready {r['setups']} | filter ready {r['filter']} | "
            f"warm option ATR {r['warm_option_atr']} | position {r['position']} | "
            f"trades closed {r['trades_closed']}"
        )


def backfill_targets(
    spot_history_code: str | None, option_tokens: Sequence[str]
) -> list[BackfillTarget]:
    targets = []
    if spot_history_code:
        targets += [
            BackfillTarget(spot_history_code, NIFTY_SPOT_TOKEN, "5m"),
            BackfillTarget(spot_history_code, NIFTY_SPOT_TOKEN, "15m"),
        ]
    targets += [
        BackfillTarget(f"NFO_{token.removeprefix('NFO:')}", token, "5m") for token in option_tokens
    ]
    return targets


def chain_option_tokens(chain: dict[str, Any]) -> list[str]:
    """``NFO:<security_id>`` for every CE/PE leg in a chain body."""
    tokens = []
    for sides in (chain.get("strikes") or {}).values():
        if not isinstance(sides, dict):
            continue
        for key in ("ce", "pe"):
            leg = sides.get(key)
            security_id = str((leg or {}).get("security_id") or "").strip()
            if security_id and ":" not in security_id and "_" not in security_id:
                tokens.append(f"NFO:{security_id}")
    return sorted(set(tokens))


def warm_up_candles(store: SQLiteAuditStore, option_tokens: Sequence[str]) -> list[Candle]:
    candles = store.load_candles(NIFTY_SPOT_TOKEN, "5m", limit=500)
    candles += store.load_candles(NIFTY_SPOT_TOKEN, "15m", limit=200)
    for token in option_tokens:
        candles += store.load_candles(token, "5m", limit=100)
    return candles


def apply_retention(
    store: SQLiteAuditStore,
    raw_retention_days: int | None,
    now: datetime,
    printer: Callable[[str], None],
) -> None:
    """Delete raw ticks and chain snapshots older than the retention window, if set."""
    if raw_retention_days is not None:
        if raw_retention_days < 1:
            raise ValueError("raw_retention_days must be at least 1")
        removed = store.prune_market_events(now - timedelta(days=raw_retention_days))
        printer(f"STORAGE | removed {removed} raw events older than {raw_retention_days} days "
                f"| database {store.size_bytes() / 1e6:.0f} MB")
    else:
        printer(f"STORAGE | keeping all raw events | database {store.size_bytes() / 1e6:.0f} MB")


def restore_position(
    strategy: S01Strategy,
    store: SQLiteAuditStore,
    session_date: date,
    option_tokens: Sequence[str],
    printer: Callable[[str], None],
) -> None:
    """Reload today's S01 trades and persist every future entry and exit."""
    trades: list[PaperTrade] = []
    for row in store.load_paper_trades(strategy.strategy_id):
        try:
            trades.append(trade_from_dict(row))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"stored S01 trade is unreadable: {exc}") from exc
    report = strategy.position.restore(trades, session_date)
    trade = report.open_trade
    if trade is not None:
        printer(
            f"RESTORED | open {trade.trade_id} | qty {trade.quantity} | entry {trade.entry_price:g} "
            f"| stop {trade.stop:g} | target {trade.target:g} | closed today {report.closed_today}"
        )
        if trade.instrument not in option_tokens:
            printer(f"RESTORED warning: {trade.instrument} is not in the current chain; "
                    "its exit waits until the leg is quoted again")
    elif report.closed_today:
        printer(f"RESTORED | no open trade | closed today {report.closed_today}")
    for stale in report.unresolved:
        printer(f"UNRESOLVED | {stale.trade_id} from an earlier day has no recorded exit; "
                "it was not restored and no exit price was invented")

    def save(t: PaperTrade) -> None:
        store.save_paper_trade(
            strategy.strategy_id, t.trade_id, t.entry_time, t.exit_time is None, trade_to_dict(t)
        )

    strategy.on_trade = save


def build_s01(
    contracts_for_expiry: Callable[[date], list[dict[str, str]]],
    on_audit: Callable[[AuditRecord], None],
    slippage_bps: float,
) -> S01Strategy:
    signal_config = approved_signal_config()
    return S01Strategy(
        signals=S01SignalEngine(signal_config),
        contract_config=approved_contract_config(),
        position=S01PaperPosition(approved_position_config(), PaperExecutionEngine(slippage_bps)),
        contracts_for_expiry=contracts_for_expiry,
        exit_source=ExitSource.QUOTES,
        entry_filter=S01EntryFilter(signal_config.spot_instrument, approved_filter_config()),
        on_audit=on_audit,
    )


async def run_paper_s01(
    chain_source: ChainSource,
    price_stream_factory: Callable[[list[str]], MarketDataProvider],
    store: SQLiteAuditStore,
    *,
    slippage_bps: float = 5.0,
    max_events: int | None = None,
    printer: Callable[[str], None] = print,
    today: date | None = None,
    historical: HistoricalSource | None = None,
    spot_history_code: str | None = None,
    status_every_seconds: float = 60.0,
    raw_retention_days: int | None = None,
) -> S01Strategy:
    session_date = today or datetime.now(IST).date()
    apply_retention(store, raw_retention_days, datetime.now(UTC), printer)
    expiry = nearest_listed_expiry(await chain_source.get_expiries(), session_date)
    first_chain = await chain_source.get_option_chain(expiry)
    option_tokens = chain_option_tokens(first_chain)
    if not option_tokens:
        raise ValueError("the option chain returned no security_id values to subscribe to")
    master = await chain_source.get_instruments("fno")
    cache: dict[date, list[dict[str, str]]] = {}

    def contracts_for_expiry(value: date) -> list[dict[str, str]]:
        if value not in cache:
            try:
                cache[value] = filter_nifty_option_contracts(master, value.isoformat())
            except (RuntimeError, ValueError):
                cache[value] = []  # unknown expiry -> no instrument -> entry skipped
        return cache[value]

    def on_audit(record: AuditRecord) -> None:
        store.record_strategy_audit("S01", record.time, record.kind, record.detail)
        local = record.time.astimezone(IST).strftime("%H:%M:%S")
        printer(f"[S01 {local}] {record.kind} {record.detail}")

    if historical is not None:
        now = datetime.now(UTC)
        candidates = [spot_history_code] if spot_history_code else list(SPOT_HISTORY_CANDIDATES)
        try:
            spot_price = float(first_chain.get("underlying_ltp"))
        except (TypeError, ValueError):
            spot_price = float("nan")
        resolution = await resolve_spot_history_code(historical, candidates, spot_price, now=now)
        if resolution.code:
            printer(f"SPOT HISTORY | using {resolution.code}")
        else:
            printer("SPOT HISTORY | no code matched; spot warms from live candles only")
            for attempt in resolution.attempts:
                printer(f"SPOT HISTORY tried {attempt}")
        report = await backfill_candles(
            historical, store, backfill_targets(resolution.code, option_tokens), now=now,
        )
        spot_5m = report.stored.get((NIFTY_SPOT_TOKEN, "5m"), 0)
        spot_15m = report.stored.get((NIFTY_SPOT_TOKEN, "15m"), 0)
        options = sum(n for (inst, _), n in report.stored.items() if inst != NIFTY_SPOT_TOKEN)
        printer(
            f"BACKFILL | new spot 5m {spot_5m} | new spot 15m {spot_15m} | "
            f"new option 5m {options} | skipped {report.skipped} | "
            f"missing {len(report.missing)} | failed requests {len(report.failed_requests)}"
        )
        for problem in (report.missing + report.failed_requests)[:5]:
            printer(f"BACKFILL problem: {problem}")

    strategy = build_s01(contracts_for_expiry, on_audit, slippage_bps)
    restore_position(strategy, store, session_date, option_tokens, printer)
    used = strategy.warm_up(warm_up_candles(store, option_tokens))
    printer(
        f"S01 PAPER | expiry {expiry} | {len(option_tokens)} option legs subscribed | "
        f"{used} stored candles used for warm-up | started {datetime.now(UTC).isoformat()}"
    )
    readiness = strategy.readiness()
    printer(
        f"WARM-UP | setups ready {readiness['setups']} | filter ready {readiness['filter']} | "
        f"warm option ATR {readiness['warm_option_atr']}"
    )

    merged = MergedMarketDataProvider(
        [chain_source, price_stream_factory([NIFTY_SPOT_TOKEN, *option_tokens])]  # type: ignore[list-item]
    )
    provider = StatusProvider(merged, strategy, printer, status_every_seconds)
    engine = ParallelStrategyEngine([StrategyWorker(strategy)])
    await run_paper_runtime(provider, store, engine, max_events=max_events)
    return strategy
