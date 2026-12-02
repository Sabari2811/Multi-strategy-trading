import pytest

from nifty_engine.config import AppConfig, StrategyConfig, TradingMode


def test_rejects_duplicate_strategy_ids():
    with pytest.raises(ValueError):
        AppConfig(strategies=(StrategyConfig("S1"), StrategyConfig("S1")))


def test_only_paper_mode_exists():
    assert AppConfig().mode is TradingMode.PAPER
