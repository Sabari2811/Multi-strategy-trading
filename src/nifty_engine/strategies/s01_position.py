"""Strategy 01 single-position paper lifecycle (step 6). Simulated only.

User decisions (2026-12-10): 2 lots per trade, INR 20 fees per order,
earliest entry 09:30 IST, at most 3 trades per IST day,
no new trade while a position is open, stop = 1.5 x option ATR(14) below the
entry premium, target = 3 x the stop distance above entry, forced exit at
15:10 IST. S01 always buys an option (CE for LONG, PE for SHORT), so the
stop is below entry and the target above.

Price conventions (conservative):

* Entry fills at the ask of the first eligible quote after the confirmation
  candle closed, plus slippage, via ``PaperExecutionEngine``. No ask, no entry.
* ``on_exit_price`` takes an executable exit price (the bid). A stop fills at
  that observed price, so a gap through the stop fills worse than the stop. A
  target fills at the target level, never better.
* ``on_option_candle`` is the replay path: if one candle touches both stop and
  target, the stop is assumed to have come first. A stop gap fills at the
  candle open when it opened below the stop.
* The end-of-day exit fills at the first executable price at or after 15:10.

A trade counts toward the daily limit once its entry fills; a rejected entry
does not count. An entry whose planned loss at the stop (stop distance x
quantity plus entry and exit fees) exceeds ``max_loss_per_trade_inr`` is
rejected. Entries before 09:30 IST (earliest_entry_time), at or after
the forced-exit time, or inside the cooldown after the last exit (when a
cooldown is configured) are rejected.
Restart recovery: ``trade_to_dict``/``trade_from_dict`` round-trip a trade
through storage, and ``restore`` rebuilds today's state (the open trade, the
closed trades for the cooldown, and the daily trade count) on a fresh
position. An open trade from an earlier day has no recorded exit; it is
reported as unresolved and never closed at an invented price.
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from math import isfinite
from typing import Any

from nifty_engine.execution import PaperExecutionEngine, SimulatedQuote
from nifty_engine.indicators import IST
from nifty_engine.models import Candle, Side, SignalAction, StrategySignal
from nifty_engine.strategies.s01 import Direction


class PositionState(StrEnum):
    FLAT = "FLAT"
    OPEN = "OPEN"


class ExitReason(StrEnum):
    STOP = "STOP"
    TARGET = "TARGET"
    END_OF_DAY = "END_OF_DAY"


class EntryRejection(StrEnum):
    POSITION_OPEN = "POSITION_OPEN"
    DAILY_LIMIT = "DAILY_LIMIT"
    AFTER_EXIT_TIME = "AFTER_EXIT_TIME"
    BEFORE_ENTRY_START = "BEFORE_ENTRY_START"
    COOLDOWN = "COOLDOWN"
    QUOTE_BEFORE_SIGNAL = "QUOTE_BEFORE_SIGNAL"
    INVALID_ATR = "INVALID_ATR"
    STOP_NOT_POSITIVE = "STOP_NOT_POSITIVE"
    MAX_LOSS_EXCEEDED = "MAX_LOSS_EXCEEDED"


@dataclass(frozen=True, slots=True)
class S01PositionConfig:
    lots_per_trade: int
    max_trades_per_day: int | None  # None = no daily trade limit
    atr_stop_multiplier: float
    reward_to_risk: float
    forced_exit_time: time
    earliest_entry_time: time
    cooldown: timedelta | None
    fees_per_order_inr: float
    max_loss_per_trade_inr: float

    def __post_init__(self) -> None:
        if self.lots_per_trade < 1 or (
            self.max_trades_per_day is not None and self.max_trades_per_day < 1
        ):
            raise ValueError("lots_per_trade and max_trades_per_day must be at least 1")
        for name in ("atr_stop_multiplier", "reward_to_risk"):
            value = getattr(self, name)
            if not isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be positive")
        if not isfinite(self.fees_per_order_inr) or self.fees_per_order_inr < 0:
            raise ValueError("fees_per_order_inr must be non-negative")
        if not isfinite(self.max_loss_per_trade_inr) or self.max_loss_per_trade_inr <= 0:
            raise ValueError("max_loss_per_trade_inr must be positive")
        for name in ("forced_exit_time", "earliest_entry_time"):
            if getattr(self, name).tzinfo is not None:
                raise ValueError(f"{name} is a naive IST wall-clock time")
        if self.earliest_entry_time >= self.forced_exit_time:
            raise ValueError("earliest_entry_time must be before forced_exit_time")
        if self.cooldown is not None and self.cooldown < timedelta(0):
            raise ValueError("cooldown cannot be negative")


@dataclass(frozen=True, slots=True)
class PaperTrade:
    trade_id: str
    instrument: str
    direction: Direction
    quantity: int
    entry_time: datetime
    entry_price: float
    atr: float
    stop: float
    target: float
    exit_time: datetime | None = None
    exit_price: float | None = None
    exit_reason: ExitReason | None = None
    fees_inr: float = 0.0

    @property
    def net_pnl_inr(self) -> float | None:
        if self.exit_price is None:
            return None
        return (self.exit_price - self.entry_price) * self.quantity - self.fees_inr


def trade_to_dict(trade: PaperTrade) -> dict[str, Any]:
    return {
        "trade_id": trade.trade_id,
        "instrument": trade.instrument,
        "direction": trade.direction.value,
        "quantity": trade.quantity,
        "entry_time": trade.entry_time.isoformat(),
        "entry_price": trade.entry_price,
        "atr": trade.atr,
        "stop": trade.stop,
        "target": trade.target,
        "exit_time": trade.exit_time.isoformat() if trade.exit_time else None,
        "exit_price": trade.exit_price,
        "exit_reason": trade.exit_reason.value if trade.exit_reason else None,
        "fees_inr": trade.fees_inr,
    }


def trade_from_dict(data: dict[str, Any]) -> PaperTrade:
    """Rebuild a stored trade; raises ValueError/KeyError/TypeError on bad rows."""
    entry_time = datetime.fromisoformat(data["entry_time"])
    exit_time = datetime.fromisoformat(data["exit_time"]) if data.get("exit_time") else None
    for when in (entry_time, exit_time):
        if when is not None and when.utcoffset() is None:
            raise ValueError("stored trade times must be timezone-aware")
    trade = PaperTrade(
        trade_id=str(data["trade_id"]),
        instrument=str(data["instrument"]),
        direction=Direction(data["direction"]),
        quantity=int(data["quantity"]),
        entry_time=entry_time,
        entry_price=float(data["entry_price"]),
        atr=float(data["atr"]),
        stop=float(data["stop"]),
        target=float(data["target"]),
        exit_time=exit_time,
        exit_price=None if data.get("exit_price") is None else float(data["exit_price"]),
        exit_reason=ExitReason(data["exit_reason"]) if data.get("exit_reason") else None,
        fees_inr=float(data.get("fees_inr", 0.0)),
    )
    prices = (trade.entry_price, trade.stop, trade.target)
    if trade.quantity < 1 or not all(isfinite(p) and p > 0 for p in prices):
        raise ValueError("stored trade has invalid quantity or prices")
    if (trade.exit_time is None) != (trade.exit_price is None):
        raise ValueError("stored trade has an exit time without a price, or the reverse")
    return trade


@dataclass(frozen=True, slots=True)
class RestoreReport:
    open_trade: PaperTrade | None
    closed_today: int
    unresolved: list[PaperTrade]


@dataclass(slots=True)
class S01PaperPosition:
    config: S01PositionConfig
    execution: PaperExecutionEngine
    strategy_id: str = "S01"
    open_trade: PaperTrade | None = None
    closed_trades: list[PaperTrade] = field(default_factory=list)
    rejections: list[tuple[datetime, EntryRejection]] = field(default_factory=list)
    _trades_today: dict[date, int] = field(default_factory=dict)

    @property
    def state(self) -> PositionState:
        return PositionState.OPEN if self.open_trade else PositionState.FLAT

    def restore(self, trades: list[PaperTrade], today: date) -> RestoreReport:
        """Rebuild today's state after a restart. Only on a fresh, flat position."""
        if self.open_trade is not None or self.closed_trades or self._trades_today:
            raise ValueError("restore only applies to a fresh position")
        todays = [t for t in trades if t.entry_time.astimezone(IST).date() == today]
        unresolved = [t for t in trades if t not in todays and t.exit_time is None]
        open_trades = [t for t in todays if t.exit_time is None]
        if len(open_trades) > 1:
            raise ValueError("more than one open S01 trade stored for today")
        closed = sorted((t for t in todays if t.exit_time is not None),
                        key=lambda t: t.exit_time)  # type: ignore[arg-type,return-value]
        self.closed_trades.extend(closed)
        if todays:
            self._trades_today[today] = len(todays)
        self.open_trade = open_trades[0] if open_trades else None
        return RestoreReport(self.open_trade, len(closed), unresolved)

    def _after_exit_time(self, when: datetime) -> bool:
        return when.astimezone(IST).time() >= self.config.forced_exit_time

    def try_enter(
        self,
        *,
        direction: Direction,
        instrument: str,
        lot_size: int,
        atr: float,
        confirmation_closed_at: datetime,
        quote: SimulatedQuote,
        reward_to_risk: float | None = None,
        atr_multiplier: float | None = None,
    ) -> PaperTrade | EntryRejection:
        """Simulate an entry, or return why none was taken.

        ``reward_to_risk`` overrides the configured value for this trade (the
        entry filter picks 1:2 or 1:3 from the regime); ``atr_multiplier``
        overrides the stop multiplier (the proposed market-based stop rule).
        """
        rr = self.config.reward_to_risk if reward_to_risk is None else reward_to_risk
        if not isfinite(rr) or rr <= 0:
            raise ValueError("reward_to_risk must be positive")
        k = self.config.atr_stop_multiplier if atr_multiplier is None else atr_multiplier
        if not isfinite(k) or k <= 0:
            raise ValueError("atr_multiplier must be positive")
        rejection = self._entry_rejection(atr, confirmation_closed_at, quote)
        if rejection is None:
            quantity = self.config.lots_per_trade * lot_size
            signal = StrategySignal(
                strategy_id=self.strategy_id,
                signal_id=_trade_id(instrument, quote.timestamp),
                timestamp=confirmation_closed_at,
                action=SignalAction.ENTER,
                reason=f"s01_{direction.value.lower()}_confirmed",
                instrument=instrument,
                side=Side.BUY,
                quantity=quantity,
            )
            fill = self.execution.simulate_fill(signal, quote)
            stop_distance = k * atr
            stop = fill.fill_price - stop_distance
            planned_loss = stop_distance * quantity + 2 * self.config.fees_per_order_inr
            if stop <= 0:
                rejection = EntryRejection.STOP_NOT_POSITIVE
            elif planned_loss > self.config.max_loss_per_trade_inr:
                rejection = EntryRejection.MAX_LOSS_EXCEEDED
            else:
                trade = PaperTrade(
                    trade_id=signal.signal_id,
                    instrument=instrument,
                    direction=direction,
                    quantity=quantity,
                    entry_time=quote.timestamp,
                    entry_price=fill.fill_price,
                    atr=atr,
                    stop=stop,
                    target=fill.fill_price + rr * stop_distance,
                    fees_inr=self.config.fees_per_order_inr,
                )
                day = quote.timestamp.astimezone(IST).date()
                self._trades_today[day] = self._trades_today.get(day, 0) + 1
                self.open_trade = trade
                return trade
        self.rejections.append((quote.timestamp, rejection))
        return rejection

    def _entry_rejection(
        self, atr: float, confirmation_closed_at: datetime, quote: SimulatedQuote
    ) -> EntryRejection | None:
        if self.open_trade is not None:
            return EntryRejection.POSITION_OPEN
        if quote.timestamp < confirmation_closed_at:
            return EntryRejection.QUOTE_BEFORE_SIGNAL
        local_time = quote.timestamp.astimezone(IST).time()
        if local_time < self.config.earliest_entry_time:
            return EntryRejection.BEFORE_ENTRY_START
        if self._after_exit_time(quote.timestamp):
            return EntryRejection.AFTER_EXIT_TIME
        last = self.closed_trades[-1] if self.closed_trades else None
        if (
            self.config.cooldown is not None
            and last is not None
            and last.exit_time is not None
            and quote.timestamp < last.exit_time + self.config.cooldown
        ):
            return EntryRejection.COOLDOWN
        day = quote.timestamp.astimezone(IST).date()
        limit = self.config.max_trades_per_day
        if limit is not None and self._trades_today.get(day, 0) >= limit:
            return EntryRejection.DAILY_LIMIT
        if not isfinite(atr) or atr <= 0:
            return EntryRejection.INVALID_ATR
        return None

    def on_exit_price(self, when: datetime, price: float) -> PaperTrade | None:
        """Check stop, target and end of day against an executable exit price."""
        trade = self.open_trade
        if trade is None:
            return None
        if not isfinite(price) or price <= 0:
            raise ValueError("exit price must be positive and finite")
        if when < trade.entry_time:
            raise ValueError("exit price is older than the entry")
        if price <= trade.stop:
            return self._close(when, price, ExitReason.STOP)
        if price >= trade.target:
            return self._close(when, trade.target, ExitReason.TARGET)
        if self._after_exit_time(when):
            return self._close(when, price, ExitReason.END_OF_DAY)
        return None

    def on_option_candle(self, candle: Candle, candle_end: datetime) -> PaperTrade | None:
        """Replay path on a completed candle of the held option; stop wins ties."""
        trade = self.open_trade
        if trade is None or candle.instrument != trade.instrument:
            return None
        if candle_end <= trade.entry_time:
            return None
        # The candle holding the entry also holds pre-entry prices: it may
        # trigger the stop (pessimistic) but never the target (optimistic).
        holds_entry = candle.timestamp <= trade.entry_time
        if candle.low <= trade.stop:
            return self._close(candle_end, min(candle.open, trade.stop), ExitReason.STOP)
        if not holds_entry and candle.high >= trade.target:
            return self._close(candle_end, trade.target, ExitReason.TARGET)
        if self._after_exit_time(candle_end):
            return self._close(candle_end, candle.close, ExitReason.END_OF_DAY)
        return None

    def _close(self, when: datetime, price: float, reason: ExitReason) -> PaperTrade:
        assert self.open_trade is not None
        closed = replace(
            self.open_trade,
            exit_time=when,
            exit_price=price,
            exit_reason=reason,
            fees_inr=self.open_trade.fees_inr + self.config.fees_per_order_inr,
        )
        self.open_trade = None
        self.closed_trades.append(closed)
        return closed


def _trade_id(instrument: str, entry_time: datetime) -> str:
    """Deterministic id so the same replay always produces the same trade log."""
    return f"S01-{instrument}-{entry_time.astimezone(IST).isoformat()}"
