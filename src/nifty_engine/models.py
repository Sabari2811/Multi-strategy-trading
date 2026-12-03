"""Immutable domain models shared across isolated strategy workers."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from math import isfinite
from typing import Any


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OptionType(StrEnum):
    CE = "CE"
    PE = "PE"


class SignalAction(StrEnum):
    ENTER = "ENTER"
    EXIT = "EXIT"
    WAIT = "WAIT"


@dataclass(frozen=True, slots=True)
class Candle:
    """A completed OHLC candle; timestamp is the UTC start of its interval."""

    instrument: str
    timeframe: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None

    def __post_init__(self) -> None:
        if not self.instrument.strip() or not self.timeframe.strip():
            raise ValueError("candle instrument and timeframe are required")
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("candle timestamp must be timezone-aware")
        prices = (self.open, self.high, self.low, self.close)
        if not all(isfinite(value) for value in prices):
            raise ValueError("candle OHLC values must be finite")
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("candle high is inconsistent")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("candle low is inconsistent")
        if min(prices) < 0:
            raise ValueError("OHLC values cannot be negative")
        if self.volume is not None and (
            not isfinite(self.volume) or self.volume < 0
        ):
            raise ValueError("candle volume must be finite and non-negative when known")


@dataclass(frozen=True, slots=True)
class MarketEvent:
    event_id: str
    timestamp: datetime
    instrument: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StrategySignal:
    strategy_id: str
    signal_id: str
    timestamp: datetime
    action: SignalAction
    reason: str
    instrument: str
    side: Side | None = None
    quantity: int = 0
    reference_price: float | None = None
    planned_max_loss_inr: float = 0.0
    raw_data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PaperFill:
    fill_id: str
    strategy_id: str
    signal_id: str
    timestamp: datetime
    instrument: str
    side: Side
    quantity: int
    fill_price: float
    simulated: bool = True
