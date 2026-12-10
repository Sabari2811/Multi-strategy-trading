"""Run Strategy 01 in PAPER mode on live read-only INDstocks data.

Two read-only sources are merged into one persisted stream:

* the option-chain poller (delta, OI, top bid/ask, security ids), and
* the LTP WebSocket for NIFTY spot and every option leg in the first chain
  snapshot, so completed option candles exist for ATR(14).

Completed candles already in SQLite warm up MACD, ADX/EMA and option ATR
before live data starts. Every S01 decision is written to the
``strategy_audit`` table and printed. All fills are simulated; this module
has no order placement path.
"""

from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any, Protocol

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
from nifty_engine.strategies.s01_position import S01PaperPosition
from nifty_engine.strategies.s01_strategy import AuditRecord, ExitSource, S01Strategy
from nifty_engine.strategy import StrategyWorker


class ChainSource(Protocol):
    """The read-only chain poller (``IndstocksMarketDataProvider`` in live use)."""

    def stream(self) -> AsyncIterator[MarketEvent]: ...

    async def get_expiries(self) -> list[str]: ...

    async def get_option_chain(self, expiry: str) -> dict[str, Any]: ...

    async def get_instruments(self, source: str = "fno") -> list[dict[str, str]]: ...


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
) -> S01Strategy:
    session_date = today or datetime.now(IST).date()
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

    strategy = build_s01(contracts_for_expiry, on_audit, slippage_bps)
    used = strategy.warm_up(warm_up_candles(store, option_tokens))
    printer(
        f"S01 PAPER | expiry {expiry} | {len(option_tokens)} option legs subscribed | "
        f"{used} stored candles used for warm-up | started {datetime.now(UTC).isoformat()}"
    )

    provider = MergedMarketDataProvider(
        [chain_source, price_stream_factory([NIFTY_SPOT_TOKEN, *option_tokens])]  # type: ignore[list-item]
    )
    engine = ParallelStrategyEngine([StrategyWorker(strategy)])
    await run_paper_runtime(provider, store, engine, max_events=max_events)
    return strategy
