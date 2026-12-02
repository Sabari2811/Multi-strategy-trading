"""Validated application and strategy configuration."""

from dataclasses import dataclass
from enum import StrEnum


class TradingMode(StrEnum):
    PAPER = "PAPER"


@dataclass(frozen=True, slots=True)
class StrategyConfig:
    strategy_id: str
    enabled: bool = False
    capital_inr: float = 0.0
    max_risk_per_trade_inr: float = 0.0
    max_trades_per_day: int = 1

    def __post_init__(self) -> None:
        if not self.strategy_id.strip():
            raise ValueError("strategy_id cannot be empty")
        if self.capital_inr < 0 or self.max_risk_per_trade_inr < 0:
            raise ValueError("capital and risk limits cannot be negative")
        if self.max_risk_per_trade_inr > self.capital_inr:
            raise ValueError("per-trade risk cannot exceed allocated capital")
        if self.max_trades_per_day < 1:
            raise ValueError("max_trades_per_day must be at least 1")


@dataclass(frozen=True, slots=True)
class AppConfig:
    mode: TradingMode = TradingMode.PAPER
    timezone: str = "Asia/Kolkata"
    database_path: str = "data/trading.sqlite3"
    raw_data_path: str = "data/raw"
    strategies: tuple[StrategyConfig, ...] = ()

    def __post_init__(self) -> None:
        if self.mode is not TradingMode.PAPER:
            raise ValueError("Only PAPER mode is supported")
        ids = [item.strategy_id for item in self.strategies]
        if len(ids) != len(set(ids)):
            raise ValueError("strategy_id values must be unique")
