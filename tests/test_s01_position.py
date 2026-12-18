"""S01 paper position lifecycle and option ATR tracking (simulated only)."""

from datetime import UTC, datetime, time, timedelta

import pytest

from nifty_engine.execution import PaperExecutionEngine, SimulatedQuote
from nifty_engine.models import Candle, OptionType
from nifty_engine.strategies.s01 import Direction
from nifty_engine.strategies.s01_atr import ATRUnavailable, OptionATRBook, option_instrument
from nifty_engine.strategies.s01_position import (
    EntryRejection,
    ExitReason,
    PositionState,
    S01PaperPosition,
    S01PositionConfig,
)

CLOSED = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)  # 10:30 IST
OPT = "NFO:42745"
LOT = 65


def config(**overrides):
    values = {
        "lots_per_trade": 2,
        "max_trades_per_day": 3,
        "atr_stop_multiplier": 1.5,
        "reward_to_risk": 3.0,
        "forced_exit_time": time(15, 10),
        "earliest_entry_time": time(9, 30),
        "cooldown": None,
        "fees_per_order_inr": 20.0,
        "max_loss_per_trade_inr": 4_000.0,
    }
    values.update(overrides)
    return S01PositionConfig(**values)


def position(slippage_bps=0.0, **overrides):
    return S01PaperPosition(config(**overrides), PaperExecutionEngine(slippage_bps))


def quote(seconds_after=2, bid=199.0, ask=200.0, base=CLOSED):
    return SimulatedQuote(bid=bid, ask=ask, timestamp=base + timedelta(seconds=seconds_after))


def enter(pos, atr=10.0, q=None, closed=CLOSED):
    return pos.try_enter(
        direction=Direction.LONG, instrument=OPT, lot_size=LOT, atr=atr,
        confirmation_closed_at=closed, quote=q or quote(base=closed),
    )


# ------------------------------------------------------------- entry

def test_entry_fills_at_ask_with_two_lots_and_atr_based_levels():
    pos = position()
    trade = enter(pos)
    assert pos.state is PositionState.OPEN
    assert trade.quantity == 130
    assert trade.entry_price == 200.0
    assert trade.stop == pytest.approx(185.0)  # 200 - 1.5 * 10
    assert trade.target == pytest.approx(245.0)  # 200 + 3 * 15
    assert trade.entry_time == CLOSED + timedelta(seconds=2)


def test_entry_slippage_makes_fill_worse_than_ask():
    trade = enter(position(slippage_bps=10))
    assert trade.entry_price > 200.0


def test_no_second_entry_while_position_is_open():
    pos = position()
    enter(pos)
    assert enter(pos, q=quote(60)) is EntryRejection.POSITION_OPEN


def test_quote_from_before_the_confirmation_close_is_rejected():
    assert enter(position(), q=quote(-1)) is EntryRejection.QUOTE_BEFORE_SIGNAL


@pytest.mark.parametrize("atr", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_atr_is_rejected(atr):
    assert enter(position(), atr=atr) is EntryRejection.INVALID_ATR


def test_stop_at_or_below_zero_is_rejected_and_not_counted():
    pos = position()
    assert enter(pos, atr=200.0) is EntryRejection.STOP_NOT_POSITIVE
    assert pos.state is PositionState.FLAT
    for i in range(3):
        trade = enter(pos, q=quote(60 * (i + 1)))
        pos.on_exit_price(trade.entry_time + timedelta(seconds=1), 100.0)
    assert len(pos.closed_trades) == 3


def test_no_daily_limit_when_max_trades_per_day_is_none():
    pos = position(max_trades_per_day=None)
    for i in range(5):
        trade = enter(pos, q=quote(60 * (i + 1)))
        assert trade.trade_id
        pos.on_exit_price(trade.entry_time + timedelta(seconds=1), 180.0)
    assert len(pos.closed_trades) == 5


def test_entry_at_or_after_forced_exit_time_is_rejected():
    late = datetime(2026, 12, 3, 9, 40, tzinfo=UTC)  # 15:10 IST
    assert enter(position(), closed=late, q=quote(0, base=late)) is (
        EntryRejection.AFTER_EXIT_TIME
    )


def test_three_trades_per_day_then_daily_limit_then_reset_next_day():
    pos = position()
    for i in range(3):
        trade = enter(pos, q=quote(60 * (i + 1)))
        assert trade.trade_id
        pos.on_exit_price(trade.entry_time + timedelta(seconds=1), 180.0)
    assert enter(pos, q=quote(600)) is EntryRejection.DAILY_LIMIT
    next_day = CLOSED + timedelta(days=1)
    assert enter(pos, closed=next_day) != EntryRejection.DAILY_LIMIT
    assert pos.state is PositionState.OPEN


def test_rejections_are_recorded():
    pos = position()
    enter(pos, q=quote(-1))
    assert pos.rejections == [(CLOSED - timedelta(seconds=1), EntryRejection.QUOTE_BEFORE_SIGNAL)]


# ------------------------------------------------------------- live exits

def test_stop_fills_at_observed_price_when_it_gaps_through():
    pos = position()
    trade = enter(pos)
    closed = pos.on_exit_price(trade.entry_time + timedelta(minutes=3), 180.0)
    assert closed.exit_reason is ExitReason.STOP
    assert closed.exit_price == 180.0
    assert closed.fees_inr == 40.0
    assert closed.net_pnl_inr == pytest.approx((180 - 200) * 130 - 40)
    assert pos.state is PositionState.FLAT


def test_target_fills_at_target_never_better():
    pos = position()
    trade = enter(pos)
    closed = pos.on_exit_price(trade.entry_time + timedelta(minutes=10), 260.0)
    assert closed.exit_reason is ExitReason.TARGET
    assert closed.exit_price == pytest.approx(245.0)


def test_price_between_levels_keeps_position_open():
    pos = position()
    trade = enter(pos)
    assert pos.on_exit_price(trade.entry_time + timedelta(minutes=1), 210.0) is None
    assert pos.state is PositionState.OPEN


def test_forced_exit_at_1510_ist():
    pos = position()
    trade = enter(pos)
    before = datetime(2026, 12, 3, 9, 39, 59, tzinfo=UTC)  # 15:09:59 IST
    assert pos.on_exit_price(before, 205.0) is None
    at_exit = datetime(2026, 12, 3, 9, 40, tzinfo=UTC)
    closed = pos.on_exit_price(at_exit, 204.0)
    assert closed.exit_reason is ExitReason.END_OF_DAY
    assert closed.exit_price == 204.0
    assert trade.trade_id == closed.trade_id


def test_exit_price_validation():
    pos = position()
    trade = enter(pos)
    with pytest.raises(ValueError):
        pos.on_exit_price(trade.entry_time + timedelta(seconds=1), 0)
    with pytest.raises(ValueError):
        pos.on_exit_price(trade.entry_time - timedelta(seconds=1), 200)


def test_no_open_position_means_no_exit():
    assert position().on_exit_price(CLOSED, 200.0) is None


# ------------------------------------------------------------- replay exits

def opt_candle(start, o, h, low, c):
    return Candle(OPT, "5m", start, o, h, low, c)


def test_replay_candle_touching_stop_and_target_exits_at_stop():
    pos = position()
    enter(pos)
    start = CLOSED + timedelta(minutes=5)
    closed = pos.on_option_candle(opt_candle(start, 200, 250, 180, 230), start + timedelta(minutes=5))
    assert closed.exit_reason is ExitReason.STOP
    assert closed.exit_price == pytest.approx(185.0)


def test_replay_gap_open_below_stop_fills_at_open():
    pos = position()
    enter(pos)
    start = CLOSED + timedelta(minutes=5)
    closed = pos.on_option_candle(opt_candle(start, 170, 175, 160, 172), start + timedelta(minutes=5))
    assert closed.exit_price == 170


def test_replay_entry_candle_cannot_hit_target_but_can_hit_stop():
    pos = position()
    enter(pos)
    start = CLOSED  # interval containing the entry
    end = start + timedelta(minutes=5)
    assert pos.on_option_candle(opt_candle(start, 200, 250, 195, 240), end) is None
    closed = pos.on_option_candle(
        opt_candle(start + timedelta(minutes=5), 240, 246, 238, 245), end + timedelta(minutes=5)
    )
    assert closed.exit_reason is ExitReason.TARGET
    pos2 = position()
    enter(pos2)
    assert pos2.on_option_candle(opt_candle(start, 200, 201, 184, 190), end).exit_reason is (
        ExitReason.STOP
    )


def test_replay_ignores_candles_before_entry_and_other_instruments():
    pos = position()
    enter(pos)
    earlier = CLOSED - timedelta(minutes=5)
    assert pos.on_option_candle(opt_candle(earlier, 200, 300, 100, 200), CLOSED) is None
    other = Candle("NFO:1", "5m", CLOSED + timedelta(minutes=5), 200, 300, 100, 200)
    assert pos.on_option_candle(other, CLOSED + timedelta(minutes=10)) is None
    assert pos.state is PositionState.OPEN


# ------------------------------------------------------------- config

@pytest.mark.parametrize(
    "overrides",
    [
        {"lots_per_trade": 0},
        {"max_trades_per_day": 0},
        {"atr_stop_multiplier": 0},
        {"reward_to_risk": float("nan")},
        {"fees_per_order_inr": -1},
        {"forced_exit_time": time(15, 10, tzinfo=UTC)},
        {"earliest_entry_time": time(15, 30)},
        {"cooldown": timedelta(minutes=-1)},
        {"max_loss_per_trade_inr": 0},
    ],
)
def test_config_validation(overrides):
    with pytest.raises(ValueError):
        config(**overrides)


# ------------------------------------------------------------- option ATR book

def atr_candle(i, instrument=OPT, tf="5m"):
    return Candle(instrument, tf, CLOSED + timedelta(minutes=5 * (i - 13)), 100, 102, 98, 100)


def test_atr_book_requires_warm_atr_covering_the_confirmation_interval():
    book = OptionATRBook()
    book.track(OPT)
    for i in range(13):
        book.on_candle(atr_candle(i))
    with pytest.raises(ATRUnavailable, match="not warm"):
        book.atr_for(OPT, CLOSED - timedelta(minutes=5))
    book.on_candle(atr_candle(13))  # 14th candle, starts at CLOSED
    assert book.atr_for(OPT, CLOSED) == pytest.approx(4.0)
    with pytest.raises(ATRUnavailable, match="confirmation interval"):
        book.atr_for(OPT, CLOSED + timedelta(minutes=5))


def test_atr_book_ignores_untracked_and_other_timeframes():
    book = OptionATRBook()
    book.on_candle(atr_candle(0))
    with pytest.raises(ATRUnavailable, match="not tracked"):
        book.atr_for(OPT, CLOSED)
    book.track(OPT)
    book.on_candle(atr_candle(0, tf="1m"))
    with pytest.raises(ATRUnavailable, match="not warm"):
        book.atr_for(OPT, CLOSED)


def test_atr_book_only_tracks_nfo_instruments():
    with pytest.raises(ValueError):
        OptionATRBook().track("NIDX:40000001")


MASTER = [
    {"SECURITY_ID": "42745", "STRIKE_PRICE": "25600", "OPTION_TYPE": "CE", "LOT_UNITS": "65"},
    {"SECURITY_ID": "42746", "STRIKE_PRICE": "25600", "OPTION_TYPE": "PE", "LOT_UNITS": "65"},
]


def test_option_instrument_maps_contract_to_token_and_lot_size():
    found = option_instrument(MASTER, 25_600, OptionType.PE)
    assert (found.token, found.lot_size) == ("NFO:42746", 65)


def test_option_instrument_fails_closed_on_no_or_duplicate_match():
    with pytest.raises(LookupError):
        option_instrument(MASTER, 25_700, OptionType.CE)
    with pytest.raises(LookupError):
        option_instrument(MASTER + [MASTER[0]], 25_600, OptionType.CE)


def test_entry_before_0930_ist_is_rejected():
    early = datetime(2026, 12, 3, 3, 59, tzinfo=UTC)  # 09:29 IST
    assert enter(position(), closed=early, q=quote(0, base=early)) is (
        EntryRejection.BEFORE_ENTRY_START
    )
    at_start = datetime(2026, 12, 3, 4, 0, tzinfo=UTC)  # 09:30 IST
    assert enter(position(), closed=at_start, q=quote(0, base=at_start)).quantity == 130


def test_cooldown_blocks_entries_until_it_passes():
    pos = position(cooldown=timedelta(minutes=10))
    trade = enter(pos)
    exit_time = trade.entry_time + timedelta(minutes=1)
    pos.on_exit_price(exit_time, 180.0)
    assert enter(pos, q=quote(base=exit_time, seconds_after=599)) is EntryRejection.COOLDOWN
    assert enter(pos, q=quote(base=exit_time, seconds_after=600)).quantity == 130


def test_trade_ids_are_deterministic():
    first, second = enter(position()), enter(position())
    assert first.trade_id == second.trade_id
    assert first.trade_id.startswith("S01-NFO:42745-2026-12-03T10:30:02")


def test_planned_loss_above_cap_is_rejected_and_not_counted():
    pos = position(max_loss_per_trade_inr=4_000.0)
    # ATR 20 -> stop distance 30 -> 30 * 130 + 40 = 3,940: allowed.
    assert enter(pos, atr=20.0).quantity == 130
    pos2 = position(max_loss_per_trade_inr=4_000.0)
    # ATR 21 -> 31.5 * 130 + 40 = 4,135: over the cap.
    assert enter(pos2, atr=21.0) is EntryRejection.MAX_LOSS_EXCEEDED
    assert pos2.state is PositionState.FLAT


def test_approved_config_matches_recorded_user_decisions():
    from nifty_engine.strategies.s01_config import (
        S01_CAPITAL_INR,
        approved_contract_config,
        approved_position_config,
    )

    cfg = approved_position_config()
    assert (cfg.lots_per_trade, cfg.max_trades_per_day) == (2, None)
    assert (cfg.atr_stop_multiplier, cfg.reward_to_risk) == (1.5, 3.0)
    assert (cfg.earliest_entry_time, cfg.forced_exit_time) == (time(9, 30), time(15, 10))
    assert cfg.cooldown == timedelta(minutes=5)
    assert (cfg.fees_per_order_inr, cfg.max_loss_per_trade_inr) == (20.0, 4_000.0)
    assert S01_CAPITAL_INR == 200_000.0
    contract = approved_contract_config()
    assert (contract.delta_threshold, contract.max_snapshot_age) == (0.62, timedelta(seconds=30))
