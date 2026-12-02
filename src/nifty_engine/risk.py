"""Central safety gate. It can reject, but never alter, a strategy signal."""

from dataclasses import dataclass

from nifty_engine.config import StrategyConfig
from nifty_engine.models import SignalAction, StrategySignal


@dataclass(frozen=True, slots=True)
class RiskDecision:
    accepted: bool
    reason: str


class RiskGuard:
    def __init__(self, configs: tuple[StrategyConfig, ...]) -> None:
        self._configs = {config.strategy_id: config for config in configs}

    def check(self, signal: StrategySignal) -> RiskDecision:
        config = self._configs.get(signal.strategy_id)
        if config is None:
            return RiskDecision(False, "unknown_strategy")
        if not config.enabled:
            return RiskDecision(False, "strategy_disabled")
        if signal.action is not SignalAction.ENTER:
            return RiskDecision(True, "non_entry_signal")
        if signal.quantity <= 0:
            return RiskDecision(False, "quantity_must_be_positive")
        if signal.reference_price is None or signal.reference_price <= 0:
            return RiskDecision(False, "valid_reference_price_required")
        if signal.planned_max_loss_inr <= 0:
            return RiskDecision(False, "planned_max_loss_required")
        if signal.planned_max_loss_inr > config.max_risk_per_trade_inr:
            return RiskDecision(False, "per_trade_risk_limit_exceeded")
        if signal.planned_max_loss_inr > config.capital_inr:
            return RiskDecision(False, "capital_limit_exceeded")
        return RiskDecision(True, "risk_checks_passed")
