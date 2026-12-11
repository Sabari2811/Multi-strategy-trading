"""S01 worker flow and deterministic replay (paper-only, synthetic fixtures)."""

import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import pytest

from nifty_engine.execution import PaperExecutionEngine
from nifty_engine.models import Candle, MarketEvent
from nifty_engine.strategies.replay import ReplayOrderError, replay
from nifty_engine.strategies.s01 import (
    Direction,
    S01Event,
    S01EventKind,
    S01SignalConfig,
    S01SignalEngine,
)
from nifty_engine.strategies.s01_contract import S01ContractConfig
from nifty_engine.strategies.s01_filter import FilterReason, FilterResult
from nifty_engine.strategies.s01_position import S01PaperPosition, S01PositionConfig
from nifty_engine.strategies.s01_strategy import ExitSource, S01Strategy

SPOT = "NIDX:40000001"
CE = "NFO:42745"
DAY = datetime(2026, 12, 3, 3, 45, tzinfo=UTC)  # 09:15 IST
CONFIRM_START = DAY + timedelta(minutes=75)  # 10:30 IST candle
CLOSED = CONFIRM_START + timedelta(minutes=5)  # 10:35 IST
MASTER = [
    {"SECURITY_ID": "42745", "STRIKE_PRICE": "24900", "OPTION_TYPE": "CE", "LOT_UNITS": "65"},
    {"SECURITY_ID": "42746", "STRIKE_PRICE": "24900", "OPTION_TYPE": "PE", "LOT_UNITS": "65"},
]


SPOT_CONFIG = S01SignalConfig(spot_instrument=SPOT)


@dataclass
class StubSignals:
    """Confirms a LONG setup on one chosen spot candle."""

    confirm_at: datetime
    config = SPOT_CONFIG

    def on_candle(self, candle):
        if candle.timestamp == self.confirm_at:
            return [S01Event(S01EventKind.CONFIRMED, Direction.LONG, candle.timestamp,
                             candle.timestamp - timedelta(minutes=5), 1)]
        return []


def position_config(**overrides):
    values = {
        "lots_per_trade": 2, "max_trades_per_day": 3, "atr_stop_multiplier": 1.5,
        "reward_to_risk": 3.0, "forced_exit_time": time(15, 10),
        "earliest_entry_time": time(9, 30), "cooldown": None, "fees_per_order_inr": 20.0,
        "max_loss_per_trade_inr": 4_000.0,
    }
    values.update(overrides)
    return S01PositionConfig(**values)


class PassFilter:
    """Filter stub: always passes with the given reward-to-risk."""

    def __init__(self, rr=3.0, reason=FilterReason.PASSED):
        self.rr, self.reason, self.candles, self.chains = rr, reason, 0, 0

    def on_candle(self, candle):
        self.candles += 1

    def on_chain(self, snapshot):
        self.chains += 1

    def evaluate(self, direction, closed_at, snapshot):
        rr = self.rr if self.reason is FilterReason.PASSED else None
        return FilterResult(self.reason, rr, adx=30.0)


def make_strategy(signals=None, exit_source=ExitSource.QUOTES, entry_filter=None):
    return S01Strategy(
        signals=signals or StubSignals(CONFIRM_START),
        contract_config=S01ContractConfig(0.62, timedelta(seconds=30)),
        position=S01PaperPosition(position_config(), PaperExecutionEngine(0.0)),
        contracts_for_expiry=lambda expiry: MASTER if expiry == date(2026, 12, 8) else [],
        exit_source=exit_source,
        entry_filter=entry_filter or PassFilter(),
    )


def spot(start, close=25_000.0):
    return Candle(SPOT, "5m", start, close, close, close, close)


def option_candles(last_start, n=14):
    """n option candles ending with the confirmation interval; TR = 4 -> ATR 4."""
    return [
        Candle(CE, "5m", last_start - timedelta(minutes=5 * (n - 1 - i)), 200, 202, 198, 200)
        for i in range(n)
    ]


def chain_event(at, delta=0.64, expiries=("2026-12-08",)):
    return MarketEvent(
        f"chain-{at.isoformat()}", at, "NIFTY-CHAIN",
        {"kind": "option_chain", "expiries": list(expiries), "data": {
            "expiry": "2026-12-08", "underlying_ltp": 25_000,
            "strikes": {"24900": {"ce": {"last_price": 200, "greeks": {"delta": delta}}}},
        }},
    )


def quote_event(at, bid, ask):
    return MarketEvent(f"q-{at.isoformat()}", at, CE, {"kind": "quote", "bid": bid, "ask": ask})


def merge(*groups):
    from nifty_engine.strategies.replay import arrival_time

    items = [item for group in groups for item in group]
    return sorted(items, key=arrival_time)


def kinds(strategy):
    return [(r.kind, r.detail.get("reason")) for r in strategy.audit]


def base_items():
    spots = [spot(CONFIRM_START - timedelta(minutes=5)), spot(CONFIRM_START)]
    return merge(spots, option_candles(CONFIRM_START))


# ------------------------------------------------------------- flow

def test_confirmed_setup_selects_contract_and_fills_then_hits_target():
    s = make_strategy()
    items = base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
        quote_event(CLOSED + timedelta(minutes=20), 230, 231),
        quote_event(CLOSED + timedelta(minutes=40), 220, 221),  # 200 + 3 * 6 = 218
    ]
    replay(s, items)
    assert kinds(s) == [
        ("CONFIRMED", None), ("FILTER_PASSED", None), ("CONTRACT_SELECTED", None),
        ("ENTRY_FILLED", None), ("EXIT_TARGET", None),
    ]
    fill = s.audit[3].detail
    assert (fill["quantity"], fill["price"], fill["stop"], fill["target"]) == (130, 200, 194, 218)
    exit_ = s.audit[4].detail
    assert exit_["price"] == 218
    assert exit_["net_pnl_inr"] == pytest.approx(18 * 130 - 40)


def test_stop_exit_from_quotes():
    s = make_strategy()
    items = base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
        quote_event(CLOSED + timedelta(minutes=5), 190, 191),
    ]
    replay(s, items)
    assert s.audit[-1].kind == "EXIT_STOP"
    assert s.audit[-1].detail["price"] == 190


def test_no_chain_in_time_skips_entry():
    s = make_strategy()
    replay(s, base_items() + [chain_event(CLOSED + timedelta(seconds=31))])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "NO_CHAIN_IN_TIME")


def test_no_quote_in_time_skips_entry():
    s = make_strategy()
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=40), 199, 200),
    ])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "NO_QUOTE_IN_TIME")
    assert s.position.open_trade is None


def test_delta_not_above_threshold_skips_entry():
    s = make_strategy()
    replay(s, base_items() + [chain_event(CLOSED + timedelta(seconds=5), delta=0.62)])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "NO_ELIGIBLE_STRIKE")


def test_missing_option_candle_for_confirmation_interval_skips_entry():
    s = make_strategy()
    items = merge(
        [spot(CONFIRM_START - timedelta(minutes=5)), spot(CONFIRM_START)],
        option_candles(CONFIRM_START - timedelta(minutes=5)),
    ) + [chain_event(CLOSED + timedelta(seconds=5))]
    replay(s, items)
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "ATR_UNAVAILABLE")


def test_invalid_quote_is_logged_and_not_used():
    s = make_strategy()
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=6), 0, 200),
        quote_event(CLOSED + timedelta(seconds=7), 199, 200),
    ])
    assert ("QUOTE_INVALID", None) in kinds(s)
    assert kinds(s)[-1] == ("ENTRY_FILLED", None)


def test_confirmation_while_position_open_is_skipped():
    second = CONFIRM_START + timedelta(minutes=30)

    class TwoConfirms(StubSignals):
        def on_candle(self, candle):
            if candle.timestamp in (CONFIRM_START, second):
                return [S01Event(S01EventKind.CONFIRMED, Direction.LONG, candle.timestamp,
                                 candle.timestamp, 1)]
            return []

    s = make_strategy(signals=TwoConfirms(CONFIRM_START))
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
        spot(second),
    ])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "POSITION_OPEN")


def test_candle_exit_mode_uses_option_candles():
    s = make_strategy(exit_source=ExitSource.CANDLES)
    after = CONFIRM_START + timedelta(minutes=5)
    items = base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
        Candle(CE, "5m", after + timedelta(minutes=5), 200, 225, 199, 220),
    ]
    replay(s, items)
    assert s.audit[-1].kind == "EXIT_TARGET"


# ------------------------------------------------------------- replay harness

def test_replay_rejects_out_of_order_items():
    s = make_strategy()
    with pytest.raises(ReplayOrderError):
        replay(s, [spot(CONFIRM_START), spot(CONFIRM_START - timedelta(minutes=5))])


def test_replay_rejects_event_arriving_before_a_candle_is_complete():
    s = make_strategy()
    early_event = chain_event(CONFIRM_START + timedelta(minutes=2))
    with pytest.raises(ReplayOrderError):
        replay(s, [spot(CONFIRM_START), early_event])


def session_spots(seed, days=3):
    rng = random.Random(seed)
    price, out = 25_000.0, []
    for day in range(days):
        for slot in range(75):
            price += rng.uniform(-30, 30)
            start = DAY + timedelta(days=day, minutes=5 * slot)
            out.append(spot(start, round(price, 2)))
    return out


def test_full_engine_replay_is_deterministic():
    def run():
        s = make_strategy(signals=S01SignalEngine(S01SignalConfig(spot_instrument=SPOT)))
        replay(s, session_spots(16))
        return [(r.time, r.kind, tuple(sorted(r.detail.items()))) for r in s.audit]

    first, second = run(), run()
    assert first == second
    assert any(kind == "CONFIRMED" for _, kind, _ in first)
    # No chain or quotes were supplied, so every confirmation is skipped, never filled.
    assert not any(kind == "ENTRY_FILLED" for _, kind, _ in first)


def test_filter_rejection_skips_entry_with_reason():
    s = make_strategy(entry_filter=PassFilter(reason=FilterReason.REGIME_RANGE))
    replay(s, base_items() + [chain_event(CLOSED + timedelta(seconds=5))])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "FILTER_REGIME_RANGE")
    assert s.position.open_trade is None


def test_weak_trend_uses_one_to_two_target():
    s = make_strategy(entry_filter=PassFilter(rr=2.0))
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    fill = s.audit[-1].detail
    assert (fill["stop"], fill["target"]) == (194, 212)  # 200 + 2 * 6


def test_spot_15m_candles_go_to_filter_and_every_chain_feeds_baseline():
    f = PassFilter()
    s = make_strategy(entry_filter=f)
    replay(s, [
        Candle(SPOT, "15m", DAY, 1, 1, 1, 1),
        chain_event(DAY + timedelta(minutes=16)),
    ])
    assert (f.candles, f.chains) == (1, 1)


class FixedStop:
    def __init__(self, choice):
        self.choice = choice
        self.seen = []

    def on_candle(self, candle):
        self.seen.append(candle)

    def choose(self):
        return self.choice


def test_proposed_stop_rule_sets_the_multiplier_or_skips_when_not_ready():
    from nifty_engine.strategies.s01_stop import StopChoice

    s = make_strategy()
    s.stop_rule = FixedStop(StopChoice(2.0, 1.4, "VOLATILE"))
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    selected = next(r.detail for r in s.audit if r.kind == "CONTRACT_SELECTED")
    assert selected["atr_multiplier"] == 2.0 and selected["volatility_regime"] == "VOLATILE"
    fill = next(r.detail for r in s.audit if r.kind == "ENTRY_FILLED")
    assert fill["stop"] == pytest.approx(200 - 2.0 * 4)  # option ATR is 4 in this fixture

    blocked = make_strategy()
    blocked.stop_rule = FixedStop(None)
    replay(blocked, base_items() + [chain_event(CLOSED + timedelta(seconds=5))])
    assert ("ENTRY_SKIPPED", "STOP_RULE_NOT_READY") in kinds(blocked)
