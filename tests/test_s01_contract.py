"""S01 contract selection: nearest weekly expiry, ITM, |Delta| > 0.62."""

from datetime import UTC, date, datetime, timedelta

import pytest

from nifty_engine.models import OptionType
from nifty_engine.strategies.s01 import Direction
from nifty_engine.strategies.s01_contract import (
    ChainSnapshot,
    OptionQuote,
    S01ContractConfig,
    SelectionReason,
    nearest_expiry,
    parse_chain,
    select_contract,
)

CLOSED = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)  # 10:30 IST, Thursday
EXPIRIES = ["2026-12-15", "2026-12-08", "2026-12-29"]
CONFIG = S01ContractConfig(delta_threshold=0.62, max_snapshot_age=timedelta(seconds=30))
R = SelectionReason


def chain(strikes, spot=25_000.0, expiry="2026-12-08", received=CLOSED + timedelta(seconds=5)):
    return parse_chain({"expiry": expiry, "underlying_ltp": spot, "strikes": strikes}, received)


def side(delta, price=100.0):
    return {"last_price": price, "greeks": {"delta": delta}}


STRIKES = {
    "24700": {"ce": side(0.82, 360), "pe": side(-0.18, 40)},
    "24800": {"ce": side(0.74, 280), "pe": side(-0.26, 60)},
    "24900": {"ce": side(0.64, 190), "pe": side(-0.36, 90)},
    "25000": {"ce": side(0.52, 120), "pe": side(-0.48, 115)},
    "25100": {"ce": side(0.40, 70), "pe": side(-0.61, 170)},
    "25200": {"ce": side(0.30, 45), "pe": side(-0.70, 240)},
    "25300": {"ce": side(0.21, 30), "pe": side(-0.79, 320)},
}


def select(direction, snapshot, expiries=EXPIRIES, config=CONFIG):
    return select_contract(config, direction, CLOSED, expiries, snapshot)


# ------------------------------------------------------------- expiry

def test_nearest_expiry_on_or_after_session_date():
    assert nearest_expiry(EXPIRIES, date(2026, 12, 3)) == date(2026, 12, 8)


def test_expiry_day_uses_that_days_expiry():
    assert nearest_expiry(EXPIRIES, date(2026, 12, 8)) == date(2026, 12, 8)
    assert nearest_expiry(EXPIRIES, date(2026, 12, 9)) == date(2026, 12, 15)


def test_no_future_expiry_and_malformed_expiry():
    assert nearest_expiry(["2026-11-01"], date(2026, 12, 3)) is None
    with pytest.raises(ValueError):
        nearest_expiry(["08/12/2026"], date(2026, 12, 3))


# ------------------------------------------------------------- strike choice

def test_long_picks_itm_ce_with_delta_closest_above_threshold():
    result = select(Direction.LONG, chain(STRIKES))
    assert result.reason is R.SELECTED
    choice = result.choice
    assert (choice.strike, choice.option_type, choice.delta) == (24_900, OptionType.CE, 0.64)
    assert choice.expiry == date(2026, 12, 8)
    assert choice.last_price == 190


def test_short_picks_itm_pe_and_skips_delta_at_or_below_threshold():
    result = select(Direction.SHORT, chain(STRIKES))
    # 25100 PE has |delta| 0.61 (not > 0.62); 25200 PE at -0.70 is the nearest eligible.
    assert (result.choice.strike, result.choice.option_type) == (25_200, OptionType.PE)


def test_delta_exactly_at_threshold_is_not_eligible():
    strikes = {"24900": {"ce": side(0.62)}, "24800": {"ce": side(0.70)}}
    assert select(Direction.LONG, chain(strikes)).choice.strike == 24_800


def test_high_delta_otm_strike_is_not_eligible():
    # A CE at/above spot is not ITM even if the feed reports a high delta.
    strikes = {"25000": {"ce": side(0.66)}, "25050": {"ce": side(0.65)}}
    result = select(Direction.LONG, chain(strikes))
    assert result.reason is R.NO_ELIGIBLE_STRIKE
    assert result.excluded_strikes == 2


@pytest.mark.parametrize(
    "bad_side",
    [
        {"last_price": 100},  # no greeks
        {"last_price": 100, "greeks": {}},  # no delta
        {"last_price": 100, "greeks": {"delta": None}},
        {"last_price": 100, "greeks": {"delta": float("nan")}},
        {"last_price": 100, "greeks": {"delta": "0.7"}},
        {"last_price": 100, "greeks": {"delta": 1.2}},  # impossible delta
        {"greeks": {"delta": 0.7}},  # no price
        {"last_price": 0, "greeks": {"delta": 0.7}},
    ],
)
def test_missing_or_invalid_fields_exclude_the_strike(bad_side):
    result = select(Direction.LONG, chain({"24800": {"ce": bad_side}}))
    assert result.reason is R.NO_ELIGIBLE_STRIKE


def test_tie_on_delta_goes_to_strike_nearer_spot():
    strikes = {"24800": {"ce": side(0.70)}, "24900": {"ce": side(0.70)}}
    assert select(Direction.LONG, chain(strikes)).choice.strike == 24_900


# ------------------------------------------------------------- snapshot checks

def test_snapshot_taken_before_candle_close_is_rejected():
    snap = chain(STRIKES, received=CLOSED - timedelta(seconds=1))
    assert select(Direction.LONG, snap).reason is R.SNAPSHOT_BEFORE_SIGNAL


def test_stale_snapshot_is_rejected():
    snap = chain(STRIKES, received=CLOSED + timedelta(seconds=31))
    assert select(Direction.LONG, snap).reason is R.SNAPSHOT_STALE


def test_snapshot_for_another_expiry_is_rejected():
    snap = chain(STRIKES, expiry="2026-12-15")
    assert select(Direction.LONG, snap).reason is R.SNAPSHOT_EXPIRY_MISMATCH


def test_missing_underlying_price_is_rejected():
    snap = chain(STRIKES, spot=None)
    assert select(Direction.LONG, snap).reason is R.NO_UNDERLYING_PRICE


def test_no_upcoming_expiry_is_rejected():
    assert select(Direction.LONG, chain(STRIKES), expiries=["2026-11-24"]).reason is R.NO_EXPIRY


# ------------------------------------------------------------- parsing / config

def test_parse_chain_keeps_missing_values_as_none():
    snap = parse_chain(
        {"expiry": "2026-12-08", "strikes": {"25000": {"ce": {"last_price": 120}}, "bad": {}}},
        CLOSED,
    )
    assert snap.underlying_price is None
    assert snap.quotes == (OptionQuote(25_000, OptionType.CE, None, 120.0),)


def test_parse_chain_requires_aware_time_and_strikes():
    with pytest.raises(ValueError):
        parse_chain({"expiry": "2026-12-08", "strikes": {}}, datetime(2026, 12, 3))
    with pytest.raises(TypeError):
        parse_chain({"expiry": "2026-12-08"}, CLOSED)


@pytest.mark.parametrize("threshold", [0, 1, -0.5, float("nan")])
def test_config_rejects_invalid_threshold(threshold):
    with pytest.raises(ValueError):
        S01ContractConfig(delta_threshold=threshold, max_snapshot_age=timedelta(seconds=30))


def test_config_rejects_non_positive_age():
    with pytest.raises(ValueError):
        S01ContractConfig(delta_threshold=0.62, max_snapshot_age=timedelta(0))


def test_snapshot_dataclass_is_immutable():
    snap = ChainSnapshot(date(2026, 12, 8), 25_000.0, CLOSED, ())
    with pytest.raises(AttributeError):
        snap.underlying_price = 1.0
