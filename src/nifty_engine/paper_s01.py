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

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from typing import Any, Protocol

from nifty_engine.backfill import (
    SPOT_HISTORY_CANDIDATES,
    BackfillTarget,
    HistoricalSource,
    backfill_candles,
    parse_candles,
    resolve_spot_history_code,
)
from nifty_engine.engine import ParallelStrategyEngine
from nifty_engine.execution import PaperExecutionEngine
from nifty_engine.futures_vwap import nearest_nifty_future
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
    approved_option_trend_config,
    approved_position_config,
    approved_signal_config,
    approved_sweep_config,
    approved_volume_config,
)
from nifty_engine.strategies.s01_filter import S01EntryFilter
from nifty_engine.strategies.s01_option_trend import OptionTrendBook
from nifty_engine.strategies.s01_position import (
    PaperTrade,
    S01PaperPosition,
    trade_from_dict,
    trade_to_dict,
)
from nifty_engine.strategies.s01_strategy import AuditRecord, ExitSource, S01Strategy
from nifty_engine.strategies.s01_summary import format_summary, session_summary
from nifty_engine.strategies.s01_sweep import LiquiditySweepFilter
from nifty_engine.strategies.s01_volume import OptionVolumeBook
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
        summary_at: dt_time = dt_time(15, 15),
        on_summary: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._inner, self._strategy, self._printer = inner, strategy, printer
        self._every, self._clock = every_seconds, clock
        self._summary_at, self._on_summary = summary_at, on_summary
        self._summarized: set[date] = set()
        self._last_day: date | None = None
        self.ticks = 0
        self.chains = 0

    def summarize(self, day: date, *, partial: bool) -> None:
        """Print (and hand on) the session summary once per IST day."""
        if day in self._summarized:
            return
        self._summarized.add(day)
        summary = session_summary(self._strategy, day)
        summary["partial"] = partial
        for line in format_summary(summary):
            self._printer(line + (" | run stopped before 15:15 IST" if partial and
                                  line.startswith("S01 SESSION SUMMARY") else ""))
        if self._on_summary is not None:
            self._on_summary(summary)

    async def stream(self) -> AsyncIterator[MarketEvent]:
        source = self._inner.stream()
        next_at = self._clock() + self._every
        try:
            async for event in source:
                local = event.timestamp.astimezone(IST)
                self._last_day = local.date()
                if local.time() >= self._summary_at:
                    self.summarize(local.date(), partial=False)
                if event.payload.get("mode") == "ltp":
                    self.ticks += 1
                elif event.payload.get("kind") == "option_chain":
                    self.chains += 1
                if self._clock() >= next_at:
                    next_at = self._clock() + self._every
                    self._printer(self.line())
                yield event
        finally:
            if self._last_day is not None:
                self.summarize(self._last_day, partial=True)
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


def seed_oi_history(strategy: S01Strategy, store: SQLiteAuditStore, now: datetime) -> int:
    """Give the rolling OI lookback the chain snapshots this session already recorded."""
    cfg = strategy.entry_filter.config
    start = now - cfg.oi_lookback - cfg.oi_lookback_tolerance
    return strategy.seed_oi_history(store.iter_market_events(start, now))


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
    *,
    volume_rule: bool = True,
    sweep_filter: bool = True,
    option_trend: bool = True,
) -> S01Strategy:
    signal_config = approved_signal_config()
    strategy = S01Strategy(
        signals=S01SignalEngine(signal_config),
        contract_config=approved_contract_config(),
        position=S01PaperPosition(approved_position_config(), PaperExecutionEngine(slippage_bps)),
        contracts_for_expiry=contracts_for_expiry,
        exit_source=ExitSource.QUOTES,
        entry_filter=S01EntryFilter(signal_config.spot_instrument, approved_filter_config()),
        on_audit=on_audit,
    )
    if volume_rule:
        strategy.volume_book = OptionVolumeBook(approved_volume_config())
    if sweep_filter:
        strategy.sweep_filter = LiquiditySweepFilter(
            signal_config.spot_instrument, approved_sweep_config()
        )
    if option_trend:
        strategy.option_trend = OptionTrendBook(approved_option_trend_config())
    return strategy


class OptionVolumeFetcher(MarketDataProvider):
    """Fetch the selected option's historical 5m candles when S01 asks.

    Live candles are built from LTP ticks and have no volume, so the volume
    rule needs the provider's historical candles (field ``v``). One request
    per confirmed setup; if the signal candle is not in the response yet, it
    retries every ``retry_seconds`` until the entry deadline. Each response
    becomes an ``option_volume`` event (completed candles only), so it is also
    stored and can be replayed. A failed request becomes an event with
    ``error``. Read-only.
    """

    def __init__(
        self,
        source: HistoricalSource,
        lookback: timedelta = timedelta(days=7),
        retry_seconds: float = 3.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._source, self._lookback, self._retry, self._now = (
            source, lookback, retry_seconds, now,
        )
        self._requests: asyncio.Queue[tuple[str, datetime, datetime]] = asyncio.Queue()
        self.requests = 0

    def request(self, instrument: str, signal_start: datetime, deadline: datetime) -> None:
        self._requests.put_nowait((instrument, signal_start, deadline))

    async def stream(self) -> AsyncIterator[MarketEvent]:
        while True:
            instrument, signal_start, deadline = await self._requests.get()
            attempt = 0
            while True:
                attempt += 1
                event, found = await self._fetch(instrument, signal_start, attempt)
                yield event
                if found or self._now() + timedelta(seconds=self._retry) > deadline:
                    break
                await asyncio.sleep(self._retry)

    async def _fetch(
        self, instrument: str, signal_start: datetime, attempt: int
    ) -> tuple[MarketEvent, bool]:
        self.requests += 1
        now = self._now()
        code = f"NFO_{instrument.removeprefix('NFO:')}"
        payload: dict[str, Any] = {"kind": "option_volume", "signal_start": signal_start.isoformat()}
        found = False
        try:
            data = await self._source.get_historical_candles(
                [code], "5minute",
                int((now - self._lookback).timestamp() * 1000), int(now.timestamp() * 1000),
            )
            entry = data.get(code) if isinstance(data, dict) else None
            candles, _ = parse_candles(
                entry.get("candles") if isinstance(entry, dict) else None, instrument, "5m", now
            )
            payload["candles"] = [
                {"start": c.timestamp.isoformat(), "volume": c.volume} for c in candles
            ]
            found = any(c.timestamp == signal_start for c in candles)
        except (RuntimeError, ValueError) as exc:
            payload["error"] = str(exc)
        event_id = f"volume-{instrument}-{signal_start.isoformat()}-{attempt}"
        return MarketEvent(event_id, now, instrument, payload), found


class FuturesVWAPFetcher(MarketDataProvider):
    """Report-only: fetch the NIFTY future's 5m history when S01 confirms a setup.

    Retries every ``retry_seconds`` until the signal candle appears or the
    deadline passes, then yields one ``futures_vwap`` event (stored, so it can
    be replayed). It never affects entries. Read-only.
    """

    def __init__(
        self,
        source: HistoricalSource,
        scrip_code: str,
        retry_seconds: float = 3.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._source, self._code, self._retry, self._now = source, scrip_code, retry_seconds, now
        self._requests: asyncio.Queue[tuple[datetime, datetime]] = asyncio.Queue()

    def request(self, signal_start: datetime, deadline: datetime) -> None:
        self._requests.put_nowait((signal_start, deadline))

    async def stream(self) -> AsyncIterator[MarketEvent]:
        while True:
            signal_start, deadline = await self._requests.get()
            while True:
                payload, found = await self._fetch(signal_start)
                if found or "error" in payload or self._now() + timedelta(
                    seconds=self._retry
                ) > deadline:
                    break
                await asyncio.sleep(self._retry)
            yield MarketEvent(
                f"futures-vwap-{signal_start.isoformat()}", self._now(), "NIFTY_FUT", payload
            )

    async def _fetch(self, signal_start: datetime) -> tuple[dict[str, Any], bool]:
        now = self._now()
        session_open = datetime.combine(signal_start.astimezone(IST).date(), dt_time(9, 15),
                                        tzinfo=IST)
        payload: dict[str, Any] = {"kind": "futures_vwap", "scrip_code": self._code,
                                   "signal_start": signal_start.isoformat()}
        try:
            data = await self._source.get_historical_candles(
                [self._code], "5minute",
                int(session_open.timestamp() * 1000), int(now.timestamp() * 1000),
            )
            entry = data.get(self._code) if isinstance(data, dict) else None
            candles, _ = parse_candles(
                entry.get("candles") if isinstance(entry, dict) else None, self._code, "5m", now
            )
            payload["candles"] = [
                {"start": c.timestamp.isoformat(), "high": c.high, "low": c.low,
                 "close": c.close, "volume": c.volume}
                for c in candles
            ]
            return payload, any(c.timestamp == signal_start for c in candles)
        except (RuntimeError, ValueError) as exc:
            payload["error"] = str(exc)
            return payload, False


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
    sweep_filter: bool = True,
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

    strategy = build_s01(
        contracts_for_expiry, on_audit, slippage_bps, sweep_filter=sweep_filter
    )
    auxiliary: list[MarketDataProvider] = []
    futures_note = "off (no historical source)"
    if historical is not None:
        fetcher = OptionVolumeFetcher(historical)
        strategy.request_volume = fetcher.request
        auxiliary.append(fetcher)
        future = nearest_nifty_future(master, session_date)
        if future is not None:
            code = f"NFO_{future['SECURITY_ID'].strip()}"
            vwap_fetcher = FuturesVWAPFetcher(historical, code)
            strategy.request_futures_vwap = vwap_fetcher.request
            auxiliary.append(vwap_fetcher)
            futures_note = f"report only, {future.get('TRADING_SYMBOL', '').strip() or code}"
        else:
            futures_note = "off (no NIFTY future found in the F&O master)"
    restore_position(strategy, store, session_date, option_tokens, printer)
    used = strategy.warm_up(warm_up_candles(store, option_tokens))
    oi_seeded = seed_oi_history(strategy, store, datetime.now(UTC))
    printer(
        f"S01 PAPER | expiry {expiry} | {len(option_tokens)} option legs subscribed | "
        f"{used} stored candles used for warm-up | started {datetime.now(UTC).isoformat()}"
    )
    readiness = strategy.readiness()
    printer(
        f"WARM-UP | setups ready {readiness['setups']} | filter ready {readiness['filter']} | "
        f"warm option ATR {readiness['warm_option_atr']} | "
        f"warm option EMA/MACD {readiness['warm_option_trend']} | "
        f"stored chain snapshots for 30m OI {oi_seeded}"
    )
    volume_note = "" if auxiliary else " (no historical source: entries will be skipped)"
    printer(
        f"FILTERS | option volume confirmation on{volume_note} | liquidity-sweep filter "
        f"{'on' if sweep_filter else 'off'} | strike EMA/MACD agreement on | "
        f"futures VWAP {futures_note}"
    )

    merged = MergedMarketDataProvider(
        [chain_source, price_stream_factory([NIFTY_SPOT_TOKEN, *option_tokens])],  # type: ignore[list-item]
        auxiliary=auxiliary,
    )
    provider = StatusProvider(
        merged, strategy, printer, status_every_seconds,
        on_summary=lambda summary: store.record_strategy_audit(
            strategy.strategy_id, datetime.now(UTC), "SESSION_SUMMARY", summary
        ),
    )
    engine = ParallelStrategyEngine([StrategyWorker(strategy)])
    await run_paper_runtime(provider, store, engine, max_events=max_events)
    return strategy
