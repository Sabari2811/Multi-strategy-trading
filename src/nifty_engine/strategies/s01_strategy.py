"""Strategy 01 worker: setup -> contract -> ATR -> paper entry -> exit.

``S01Strategy`` plugs into the existing isolated ``StrategyWorker`` and is
driven only by completed candles and read-only market events. It is not
started by any command; enabling it in the paper runtime is a later,
explicit step.

Inputs (all read-only, all fail closed when missing or late):

* Completed NIFTY spot 5m candles -> setup detection.
* Completed NIFTY spot 15m candles -> regime (ADX) and direction (EMA) filter.
* Completed option 5m candles -> ATR(14) per option (and exits when
  ``exit_source="candles"``, the replay path).
* ``MarketEvent`` with payload ``{"kind": "option_chain", "expiries": [...],
  "expiry", "underlying_ltp", "strikes"}`` from the INDstocks chain poller (a
  nested ``"data"`` body is also accepted); the event timestamp is the
  snapshot receive time. Delta, OI and each leg's top bid/ask come from it.
  After a contract is selected, its leg's top bid/ask in the same or a later
  snapshot fills the entry; while a position is open, its leg's top bid in
  each snapshot drives exits (``exit_source="quotes"``).
* ``MarketEvent`` with payload ``{"kind": "quote", "bid": x, "ask": y}`` for
  one option instrument, as an alternative quote source.

Every chain snapshot also feeds the rolling 30-minute OI lookback. When a setup confirms, the
first chain snapshot after the close runs the approved regime, direction and
OI filter, which also sets the trade's reward-to-risk (1:2 or 1:3). The chain
snapshot and the entry quote must both
arrive within ``max_snapshot_age`` of the confirmation candle's close;
otherwise the entry is skipped and logged.

Optional approved gates (2026-12-12): ``sweep_filter`` runs on the spot
signal candle right after confirmation; ``volume_book`` checks the selected
option's signal-candle volume after contract selection. Volume comes from
``option_volume`` events (historical candles the runtime fetches through
``request_volume``) or from candles that carry volume; until it passes, no
quote can fill the entry.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from math import isfinite
from typing import Any

from nifty_engine.candles import TIMEFRAMES
from nifty_engine.execution import SimulatedQuote
from nifty_engine.futures_vwap import FuturesVWAPReading, futures_vwap_at
from nifty_engine.models import Candle, MarketEvent, StrategySignal
from nifty_engine.strategies.s01 import Direction, S01EventKind, S01SignalEngine
from nifty_engine.strategies.s01_atr import ATRUnavailable, OptionATRBook, option_instrument
from nifty_engine.strategies.s01_contract import (
    ChainSnapshot,
    OptionQuote,
    S01ContractConfig,
    SelectionReason,
    parse_chain,
    select_contract,
)
from nifty_engine.strategies.s01_filter import S01EntryFilter
from nifty_engine.strategies.s01_option_trend import OptionTrendBook
from nifty_engine.strategies.s01_position import EntryRejection, PaperTrade, S01PaperPosition
from nifty_engine.strategies.s01_stop import VolatilityStopRule
from nifty_engine.strategies.s01_sweep import LiquiditySweepFilter
from nifty_engine.strategies.s01_volume import OptionVolumeBook, VolumeStatus
from nifty_engine.strategy import Strategy


class ExitSource(StrEnum):
    QUOTES = "quotes"
    CANDLES = "candles"


@dataclass(frozen=True, slots=True)
class AuditRecord:
    time: datetime
    kind: str
    detail: dict[str, Any]


@dataclass(slots=True)
class _PendingEntry:
    direction: Direction
    confirmation_start: datetime
    closed_at: datetime
    deadline: datetime
    instrument: str | None = None
    lot_size: int | None = None
    atr: float | None = None
    reward_to_risk: float | None = None
    atr_multiplier: float | None = None
    volume_confirmed: bool = False
    volume_requested: bool = False


def candle_end(candle: Candle) -> datetime:
    return candle.timestamp + timedelta(minutes=TIMEFRAMES[candle.timeframe])


@dataclass(slots=True)
class S01Strategy(Strategy):
    signals: S01SignalEngine
    contract_config: S01ContractConfig
    position: S01PaperPosition
    contracts_for_expiry: Callable[[date], list[dict[str, str]]]
    exit_source: ExitSource
    entry_filter: S01EntryFilter
    strategy_id: str = "S01"
    atr_book: OptionATRBook = field(default_factory=OptionATRBook)
    audit: list[AuditRecord] = field(default_factory=list)
    on_audit: Callable[[AuditRecord], None] | None = None
    on_trade: Callable[[PaperTrade], None] | None = None  # entry and exit, for restarts
    stop_rule: VolatilityStopRule | None = None  # None = approved fixed multiplier
    # Approved 2026-12-12: option volume confirmation (None = rule off) and the
    # liquidity-sweep filter (None = filter off).
    volume_book: OptionVolumeBook | None = None
    # Asks the runtime to fetch the selected option's historical 5m volume:
    # (instrument, signal candle start, deadline).
    request_volume: Callable[[str, datetime, datetime], None] | None = None
    sweep_filter: LiquiditySweepFilter | None = None
    # User decision 2026-12-16: NIFTY futures VWAP is REPORT ONLY. The runtime
    # fetches it per confirmed setup (signal start, deadline); it never blocks.
    request_futures_vwap: Callable[[datetime, datetime], None] | None = None
    # Approved 2026-12-17: the selected strike's own 5m EMA9>EMA21 and
    # MACD>signal must agree at entry (None = check off).
    option_trend: OptionTrendBook | None = None
    futures_vwap_deadline: timedelta = timedelta(seconds=90)
    vwap_by_signal: dict[datetime, dict[str, Any]] = field(default_factory=dict)
    # User 2026-12-17: MACD is a booster, never a gate. Per setup: whether spot
    # and the selected strike's MACD agreed with the trade at entry.
    macd_by_signal: dict[datetime, dict[str, Any]] = field(default_factory=dict)
    signal_by_trade: dict[str, datetime] = field(default_factory=dict)
    _setup_direction: dict[datetime, Direction] = field(default_factory=dict)
    _pending: _PendingEntry | None = None
    _last_candle: dict[tuple[str, str], datetime] = field(default_factory=dict)

    def readiness(self) -> dict[str, Any]:
        return {
            "setups": getattr(self.signals, "ready", None),
            "filter": getattr(self.entry_filter, "ready", None),
            "warm_option_atr": self.atr_book.warm_instruments,
            "warm_option_trend": (None if self.option_trend is None
                                  else self.option_trend.warm_instruments),
            "position": self.position.state.value,
            "trades_closed": len(self.position.closed_trades),
        }

    # ---------------------------------------------------------------- warm-up

    def warm_up(self, candles: list[Candle]) -> int:
        """Prime indicators from stored completed candles; no trading decisions.

        Candles are applied in arrival order. Setups seen during warm-up are
        discarded, so only live candles can lead to an entry.
        """
        used = 0
        for candle in sorted(candles, key=lambda c: (candle_end(c), c.instrument, c.timeframe)):
            if not self._is_new(candle):
                continue
            used += 1
            if candle.instrument == self.signals.config.spot_instrument:
                if candle.timeframe == "15m":
                    self.entry_filter.on_candle(candle)
                    if self.stop_rule is not None:
                        self.stop_rule.on_candle(candle)
                elif candle.timeframe == self.signals.config.timeframe:
                    self.signals.on_candle(candle)
                    if self.sweep_filter is not None:
                        self.sweep_filter.on_candle(candle)
            elif candle.instrument.startswith("NFO:") and candle.timeframe == "5m":
                self.atr_book.track(candle.instrument)
                self.atr_book.on_candle(candle)
                if self.option_trend is not None:
                    self.option_trend.track(candle.instrument)
                    self.option_trend.on_candle(candle)
                if self.volume_book is not None:
                    self.volume_book.on_candle(candle)
        tracker = getattr(self.signals, "tracker", None)
        if tracker is not None:
            tracker.pending = None
        return used

    def seed_oi_history(self, events: Iterable[MarketEvent]) -> int:
        """Feed recorded chain snapshots to the OI lookback after a restart.

        Only OI is taken from them: no setup, selection, quote or exit runs on
        a stored snapshot. Invalid snapshots are ignored. Returns the count used.
        """
        used = 0
        for event in events:
            if event.payload.get("kind") != "option_chain":
                continue
            nested = event.payload.get("data")
            body = nested if isinstance(nested, dict) else event.payload
            try:
                snapshot = parse_chain(body, event.timestamp)
            except (TypeError, ValueError):
                continue
            self.entry_filter.on_chain(snapshot)
            used += 1
        return used

    def _is_new(self, candle: Candle) -> bool:
        key = (candle.instrument, candle.timeframe)
        last = self._last_candle.get(key)
        if last is not None and candle.timestamp <= last:
            return False
        self._last_candle[key] = candle.timestamp
        return True

    # ---------------------------------------------------------------- inputs

    def on_candle(self, candle: Candle) -> StrategySignal | None:
        arrived = candle_end(candle)
        if not self._is_new(candle):
            # Already applied (for example during warm-up after a restart).
            return None
        self._expire_pending(arrived)
        if candle.instrument == self.signals.config.spot_instrument:
            if candle.timeframe == "15m":
                self.entry_filter.on_candle(candle)
                if self.stop_rule is not None:
                    self.stop_rule.on_candle(candle)
                return None
            events = self.signals.on_candle(candle)
            if self.sweep_filter is not None and candle.timeframe == self.signals.config.timeframe:
                self.sweep_filter.on_candle(candle)
            for event in events:
                self._log(arrived, event.kind.value, direction=event.direction.value)
                if event.kind is S01EventKind.CONFIRMED:
                    self._setup_direction[candle.timestamp] = event.direction
                    self._record_spot_macd(event.direction, candle.timestamp)
                    if self.request_futures_vwap is not None:
                        self.request_futures_vwap(
                            candle.timestamp, arrived + self.futures_vwap_deadline
                        )
                    self._on_confirmed(event.direction, candle.timestamp, arrived)
            return None
        if candle.instrument.startswith("NFO:"):
            self.atr_book.track(candle.instrument)
            self.atr_book.on_candle(candle)
            if self.option_trend is not None:
                self.option_trend.track(candle.instrument)
                self.option_trend.on_candle(candle)
            if self.volume_book is not None:
                self.volume_book.on_candle(candle)
            if self.exit_source is ExitSource.CANDLES:
                self._record_exit(self.position.on_option_candle(candle, arrived))
        return None

    def on_market_event(self, event: MarketEvent) -> StrategySignal | None:
        self._expire_pending(event.timestamp)
        kind = event.payload.get("kind")
        if kind == "option_chain":
            self._on_chain(event)
        elif kind == "quote":
            self._on_quote(event)
        elif kind == "option_volume":
            self._on_volume(event)
        elif kind == "futures_vwap":
            self._on_futures_vwap(event)
        return None

    def _record_spot_macd(self, direction: Direction, start: datetime) -> None:
        state = getattr(self.signals, "macd_state", None)
        spot = None if state is None else (state[0] > state[1] if direction is Direction.LONG
                                           else state[0] < state[1])
        self.macd_by_signal[start] = {"spot_agrees": spot, "strike_agrees": None,
                                      "booster": False}

    def _record_strike_macd(
        self, start: datetime, macd: float | None, signal: float | None
    ) -> None:
        """S01 buys the option, so a strike MACD above signal agrees for CE and PE alike."""
        entry = self.macd_by_signal.setdefault(
            start, {"spot_agrees": None, "strike_agrees": None, "booster": False}
        )
        entry["strike_agrees"] = None if macd is None or signal is None else macd > signal
        entry["booster"] = entry["spot_agrees"] is True and entry["strike_agrees"] is True

    def _on_futures_vwap(self, event: MarketEvent) -> None:
        """Report only: log where the future closed against its session VWAP."""
        try:
            signal_start = datetime.fromisoformat(str(event.payload.get("signal_start")))
        except ValueError:
            return
        direction = self._setup_direction.get(signal_start)
        if direction is None or signal_start in self.vwap_by_signal:
            return
        error = event.payload.get("error")
        reading = (FuturesVWAPReading(None, None, "REQUEST_FAILED") if error
                   else futures_vwap_at(event.payload.get("candles"), signal_start))
        side = reading.side()
        agrees = None if side is None else (
            side == "ABOVE" if direction is Direction.LONG else side == "BELOW"
        )
        detail = {"signal_start": signal_start.isoformat(), "direction": direction.value,
                  "reason": reading.reason, "vwap": reading.vwap,
                  "futures_close": reading.close, "side": side, "agrees": agrees}
        self.vwap_by_signal[signal_start] = detail
        self._log(event.timestamp, "FUTURES_VWAP", **detail)

    # ---------------------------------------------------------------- flow

    def _on_confirmed(self, direction: Direction, start: datetime, closed_at: datetime) -> None:
        if self.position.open_trade is not None:
            self._skip(closed_at, EntryRejection.POSITION_OPEN.value)
            return
        if self.sweep_filter is not None:
            sweep = self.sweep_filter.evaluate(direction, start)
            if not sweep.passed:
                self._skip(closed_at, f"SWEEP_{sweep.reason.value}", **sweep.detail())
                return
        self._pending = _PendingEntry(
            direction=direction,
            confirmation_start=start,
            closed_at=closed_at,
            deadline=closed_at + self.contract_config.max_snapshot_age,
        )

    def _on_chain(self, event: MarketEvent) -> None:
        pending = self._pending
        nested = event.payload.get("data")
        body = nested if isinstance(nested, dict) else event.payload
        try:
            snapshot = parse_chain(body, event.timestamp)
        except (TypeError, ValueError) as exc:
            if pending is not None and pending.instrument is None:
                self._skip(event.timestamp, "CHAIN_INVALID", error=str(exc))
            else:
                self._log(event.timestamp, "CHAIN_INVALID", error=str(exc))
            return
        self.entry_filter.on_chain(snapshot)

        if pending is not None and event.timestamp >= pending.closed_at:
            if pending.instrument is None:
                self._select(pending, event, snapshot)
            pending = self._pending
            if pending is not None and pending.instrument is not None and self._volume_ok(pending):
                leg = _leg(snapshot, pending.instrument)
                if leg is not None and leg.bid is not None and leg.ask is not None:
                    self._handle_quote(pending.instrument, event.timestamp, leg.bid, leg.ask)
            return

        trade = self.position.open_trade
        if trade is not None and self.exit_source is ExitSource.QUOTES:
            leg = _leg(snapshot, trade.instrument)
            if leg is not None and leg.bid is not None and leg.ask is not None:
                self._handle_quote(trade.instrument, event.timestamp, leg.bid, leg.ask)

    def _select(self, pending: _PendingEntry, event: MarketEvent, snapshot: ChainSnapshot) -> None:
        gate = self.entry_filter.evaluate(pending.direction, pending.closed_at, snapshot)
        if not gate.passed:
            self._skip(
                event.timestamp, f"FILTER_{gate.reason.value}",
                adx=gate.adx, close=gate.close, ema=gate.ema, pcr=gate.pcr,
                put_oi_added=gate.put_oi_added, call_oi_added=gate.call_oi_added,
            )
            return
        try:
            expiries = list(event.payload.get("expiries") or [])
            result = select_contract(
                self.contract_config, pending.direction, pending.closed_at, expiries, snapshot
            )
        except (TypeError, ValueError) as exc:
            self._skip(event.timestamp, "CHAIN_INVALID", error=str(exc))
            return
        if result.reason is not SelectionReason.SELECTED or result.choice is None:
            self._skip(event.timestamp, result.reason.value)
            return
        choice = result.choice
        try:
            instrument = option_instrument(
                self.contracts_for_expiry(choice.expiry), choice.strike, choice.option_type
            )
            if choice.security_id is not None and instrument.token != f"NFO:{choice.security_id}":
                raise LookupError(
                    f"chain security_id {choice.security_id} does not match master "
                    f"{instrument.token}"
                )
            atr = self.atr_book.atr_for(instrument.token, pending.confirmation_start)
        except (LookupError, ValueError) as exc:
            reason = "ATR_UNAVAILABLE" if isinstance(exc, ATRUnavailable) else "NO_INSTRUMENT"
            self._skip(event.timestamp, reason, error=str(exc))
            return
        trend_detail: dict[str, Any] = {}
        if self.option_trend is not None:
            trend = self.option_trend.check(instrument.token, pending.confirmation_start)
            trend_detail = trend.detail()
            self._record_strike_macd(pending.confirmation_start, trend.macd, trend.signal)
            if not trend.passed:
                self._skip(event.timestamp, trend.result.value, instrument=instrument.token,
                           **trend_detail)
                return
        stop_detail: dict[str, Any] = {}
        if self.stop_rule is not None:
            stop = self.stop_rule.choose()
            if stop is None:
                self._skip(event.timestamp, "STOP_RULE_NOT_READY")
                return
            pending.atr_multiplier = stop.multiplier
            stop_detail = {"atr_multiplier": stop.multiplier, "volatility_ratio": stop.ratio,
                           "volatility_regime": stop.regime}
        pending.instrument, pending.lot_size, pending.atr = (
            instrument.token, instrument.lot_size, atr,
        )
        pending.reward_to_risk = gate.reward_to_risk
        self._log(
            event.timestamp, "FILTER_PASSED", adx=gate.adx, pcr=gate.pcr,
            put_oi_added=gate.put_oi_added, call_oi_added=gate.call_oi_added,
            reward_to_risk=gate.reward_to_risk,
        )
        self._log(
            event.timestamp, "CONTRACT_SELECTED",
            instrument=instrument.token, strike=choice.strike,
            option_type=choice.option_type.value, delta=choice.delta,
            expiry=choice.expiry.isoformat(), atr=atr, **stop_detail, **trend_detail,
        )
        self._check_volume(pending, event.timestamp)

    # ---------------------------------------------------------------- volume

    def _volume_ok(self, pending: _PendingEntry) -> bool:
        return self.volume_book is None or pending.volume_confirmed

    def _check_volume(self, pending: _PendingEntry, when: datetime) -> None:
        if self.volume_book is None or pending.instrument is None:
            return
        check = self.volume_book.check(pending.instrument, pending.confirmation_start)
        if check.status is VolumeStatus.PASSED:
            pending.volume_confirmed = True
            self._log(when, "VOLUME_CONFIRMED", instrument=pending.instrument, **check.detail())
        elif check.status is VolumeStatus.WAITING:
            if not pending.volume_requested:
                pending.volume_requested = True
                self._log(when, "VOLUME_WAITING", instrument=pending.instrument)
                if self.request_volume is not None:
                    self.request_volume(
                        pending.instrument, pending.confirmation_start, pending.deadline
                    )
        else:
            self._skip(
                when, f"VOLUME_{check.status.value}", instrument=pending.instrument,
                **check.detail(),
            )

    def _on_volume(self, event: MarketEvent) -> None:
        if self.volume_book is None:
            return
        error = event.payload.get("error")
        if error:
            self._log(event.timestamp, "VOLUME_FETCH_FAILED", instrument=event.instrument,
                      error=str(error))
        for row in event.payload.get("candles") or []:
            try:
                start = datetime.fromisoformat(str(row["start"]))
                if start.tzinfo is None:
                    raise ValueError("naive start")
                raw = row.get("volume")
                volume = None if raw is None or isinstance(raw, bool) else float(raw)
            except (KeyError, TypeError, ValueError):
                continue
            self.volume_book.record_history(event.instrument, start, volume)
        pending = self._pending
        if (
            pending is not None
            and pending.instrument == event.instrument
            and not pending.volume_confirmed
        ):
            self._check_volume(pending, event.timestamp)

    def _on_quote(self, event: MarketEvent) -> None:
        bid, ask = event.payload.get("bid"), event.payload.get("ask")
        if not all(_positive(v) for v in (bid, ask)) or ask < bid:
            self._log(event.timestamp, "QUOTE_INVALID", instrument=event.instrument)
            return
        self._handle_quote(event.instrument, event.timestamp, float(bid), float(ask))

    def _handle_quote(self, instrument: str, when: datetime, bid: float, ask: float) -> None:
        quote = SimulatedQuote(bid=bid, ask=ask, timestamp=when)
        pending = self._pending
        if pending is not None and pending.instrument == instrument:
            if not self._volume_ok(pending):
                return  # volume not confirmed yet; never fill on an unconfirmed setup
            assert pending.lot_size is not None and pending.atr is not None
            self._pending = None
            result = self.position.try_enter(
                direction=pending.direction,
                instrument=pending.instrument,
                lot_size=pending.lot_size,
                atr=pending.atr,
                confirmation_closed_at=pending.closed_at,
                quote=quote,
                reward_to_risk=pending.reward_to_risk,
                atr_multiplier=pending.atr_multiplier,
            )
            if isinstance(result, EntryRejection):
                self._skip(when, result.value)
            else:
                if self.on_trade is not None:
                    self.on_trade(result)
                self.signal_by_trade[result.trade_id] = pending.confirmation_start
                macd = self.macd_by_signal.get(pending.confirmation_start, {})
                self._log(
                    when, "ENTRY_FILLED", macd_spot_agrees=macd.get("spot_agrees"),
                    macd_strike_agrees=macd.get("strike_agrees"),
                    macd_booster=macd.get("booster", False), trade_id=result.trade_id,
                    instrument=result.instrument, quantity=result.quantity,
                    price=result.entry_price, stop=result.stop, target=result.target,
                )
            return

        trade = self.position.open_trade
        if (
            self.exit_source is ExitSource.QUOTES
            and trade is not None
            and trade.instrument == instrument
            and when >= trade.entry_time
        ):
            self._record_exit(self.position.on_exit_price(when, bid))

    def _expire_pending(self, now: datetime) -> None:
        pending = self._pending
        if pending is not None and now > pending.deadline:
            if pending.instrument is None:
                reason = "NO_CHAIN_IN_TIME"
            elif not self._volume_ok(pending):
                reason = "NO_VOLUME_IN_TIME"
            else:
                reason = "NO_QUOTE_IN_TIME"
            self._skip(pending.deadline, reason)

    def _record_exit(self, closed: PaperTrade | None) -> None:
        if closed is None or closed.exit_time is None or closed.exit_reason is None:
            return
        if self.on_trade is not None:
            self.on_trade(closed)
        self._log(
            closed.exit_time, f"EXIT_{closed.exit_reason.value}", trade_id=closed.trade_id,
            price=closed.exit_price, net_pnl_inr=closed.net_pnl_inr,
        )

    def _skip(self, when: datetime, reason: str, **detail: Any) -> None:
        self._pending = None
        self._log(when, "ENTRY_SKIPPED", reason=reason, **detail)

    def _log(self, when: datetime, kind: str, **detail: Any) -> None:
        record = AuditRecord(when, kind, detail)
        self.audit.append(record)
        if self.on_audit is not None:
            self.on_audit(record)


def _leg(snapshot: ChainSnapshot, token: str) -> OptionQuote | None:
    security_id = token.removeprefix("NFO:")
    return next((q for q in snapshot.quotes if q.security_id == security_id), None)


def _positive(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(value)
        and value > 0
    )
