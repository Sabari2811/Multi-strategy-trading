"""Proposed market-based ATR stop rule and the recorded-session stop comparison."""

from datetime import UTC, date, datetime, timedelta

import pytest

from nifty_engine.models import Candle, MarketEvent
from nifty_engine.s01_compare import format_results, replay_session, session_days
from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategies.s01 import Direction
from nifty_engine.strategies.s01_position import EntryRejection
from nifty_engine.strategies.s01_stop import VolatilityStopConfig, VolatilityStopRule
from tests.test_s01_position import CLOSED, position, quote

SPOT = "NIDX:40000001"
T0 = datetime(2026, 12, 1, 3, 45, tzinfo=UTC)


def spot_candles(ranges):
    out, price = [], 25000.0
    for i, r in enumerate(ranges):
        out.append(Candle(SPOT, "15m", T0 + timedelta(minutes=15 * i),
                          price, price + r, price, price + r / 2, None))
        price += r / 2
    return out


def rule_after(ranges, **cfg):
    rule = VolatilityStopRule(SPOT, VolatilityStopConfig(lookback_candles=60, min_history=40, **cfg))
    for c in spot_candles(ranges):
        rule.on_candle(c)
    return rule


def test_not_ready_until_enough_history_then_normal_for_steady_ranges():
    assert rule_after([20] * 30).choose() is None
    choice = rule_after([20] * 80).choose()
    assert (choice.multiplier, choice.regime) == (1.5, "NORMAL")


def test_volatile_and_quiet_regimes():
    volatile = rule_after([20] * 70 + [80] * 6).choose()
    assert (volatile.multiplier, volatile.regime) == (2.0, "VOLATILE") and volatile.ratio > 1.2
    quiet = rule_after([40] * 70 + [5] * 12).choose()
    assert (quiet.multiplier, quiet.regime) == (1.25, "QUIET") and quiet.ratio < 0.8


def test_rule_ignores_other_instruments_and_timeframes():
    rule = VolatilityStopRule(SPOT)
    rule.on_candle(Candle("NFO:1", "15m", T0, 1, 2, 1, 1, None))
    rule.on_candle(Candle(SPOT, "5m", T0, 1, 2, 1, 1, None))
    assert not rule.ready


def test_config_validation():
    with pytest.raises(ValueError):
        VolatilityStopConfig(quiet_below=1.3, volatile_above=1.2)
    with pytest.raises(ValueError):
        VolatilityStopConfig(quiet_multiplier=2.0)


def test_entry_uses_the_override_multiplier_and_keeps_the_loss_cap():
    def try_with(atr):
        return position().try_enter(
            direction=Direction.LONG, instrument="NFO:42745", lot_size=65, atr=atr,
            confirmation_closed_at=CLOSED, quote=quote(), atr_multiplier=2.0,
        )

    assert try_with(10.0).stop == pytest.approx(180.0)  # 200 - 2.0 x 10
    assert try_with(20.0) is EntryRejection.MAX_LOSS_EXCEEDED  # 40 x 130 > 4,000


def test_replay_rebuilds_candles_from_stored_ticks_and_ignores_later_days(tmp_path):
    store = SQLiteAuditStore(tmp_path / "c.sqlite3")
    day = date(2026, 12, 1)
    base = datetime(2026, 12, 1, 3, 46, tzinfo=UTC)  # 09:16 IST
    for i in range(30):
        when = base + timedelta(minutes=i)
        store.record_market_event(MarketEvent(f"t{i}", when, SPOT, {"ltp": 25000 + i}))
    store.record_market_event(MarketEvent("next-day", base + timedelta(days=1), SPOT, {"ltp": 1}))
    store.record_candle(Candle(SPOT, "5m", base - timedelta(days=1), 1, 1, 1, 1, None))
    for flag in (False, True):
        result = replay_session(store, day, lambda _d: [], use_volatility_stop=flag)
        assert result.events == 30 and result.trades == [] and result.rejected_ticks == 0
    assert store.load_candles(SPOT, "5m", before=base) != []
    assert store.load_candles(SPOT, "5m", before=base - timedelta(days=2)) == []
    lines = format_results(day, [result])
    assert lines[0].startswith("S01 STOP COMPARISON | 2026-12-01")
    empty = replay_session(store, date(2026, 12, 5), lambda _d: [], use_volatility_stop=False)
    assert "No stored ticks" in format_results(date(2026, 12, 5), [empty])[-1]
    store.close()


def test_session_days_skips_weekends():
    assert session_days(date(2026, 12, 11), date(2026, 12, 14)) == [
        date(2026, 12, 11), date(2026, 12, 14)
    ]
