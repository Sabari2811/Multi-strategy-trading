"""Indicator fixtures are hand-computed; MACD(12,26,9) is also checked against a
separate whole-series reference written independently of the incremental code."""

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from nifty_engine.indicators import (
    ATR,
    EMA,
    MACD,
    CrossDetector,
    IndicatorInputError,
    SessionVWAP,
)
from nifty_engine.models import Candle

DAY1_OPEN = datetime(2026, 12, 3, 3, 45, tzinfo=UTC)  # 09:15 IST
DAY2_OPEN = datetime(2026, 12, 4, 3, 45, tzinfo=UTC)


def candle(index, high, low, close, volume=None, start=DAY1_OPEN, instrument="X", tf="5m"):
    return Candle(
        instrument=instrument,
        timeframe=tf,
        timestamp=start + timedelta(minutes=5 * index),
        open=close,
        high=high,
        low=low,
        close=close,
        volume=volume,
    )


# ---------------------------------------------------------------- EMA

def test_ema_is_not_ready_until_period_inputs_then_seeds_with_sma():
    ema = EMA(3)
    assert ema.update(1) is None
    assert ema.update(2) is None
    assert ema.update(3) == pytest.approx(2.0)
    assert ema.ready


def test_ema_hand_computed_values_after_seed():
    ema = EMA(3)  # alpha = 0.5
    values = [ema.update(x) for x in [1, 2, 3, 4, 5, 1]]
    assert values[3:] == pytest.approx([3.0, 4.0, 2.5])


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, "1", True, None])
def test_ema_rejects_non_finite_or_non_numeric_input(bad):
    with pytest.raises(IndicatorInputError):
        EMA(3).update(bad)


@pytest.mark.parametrize("bad", [0, -1, 1.5, True])
def test_ema_rejects_invalid_period(bad):
    with pytest.raises(ValueError):
        EMA(bad)


# ---------------------------------------------------------------- MACD

def reference_ema(series, period):
    """Whole-series EMA, SMA-seeded; None until seeded."""
    out = [None] * len(series)
    if len(series) < period:
        return out
    value = sum(series[:period]) / period
    out[period - 1] = value
    alpha = 2 / (period + 1)
    for i in range(period, len(series)):
        value = alpha * series[i] + (1 - alpha) * value
        out[i] = value
    return out


def reference_macd(series, fast=12, slow=26, signal=9):
    fast_line = reference_ema(series, fast)
    slow_line = reference_ema(series, slow)
    macd = [f - s for f, s in zip(fast_line, slow_line, strict=True) if s is not None]
    signal_line = reference_ema(macd, signal)
    pad = len(series) - len(macd)
    result = [None] * pad
    for m, s in zip(macd, signal_line, strict=True):
        result.append(None if s is None else (m, s))
    return result


def test_macd_small_periods_hand_computed():
    macd = MACD(2, 3, 2)
    outputs = [macd.update(x) for x in [1, 2, 3, 4]]
    # EMA2 at x=4: 3.5, EMA3 at x=4: 3.0, MACD = 0.5; MACD at x=3 was also 0.5,
    # so the signal seed SMA(0.5, 0.5) = 0.5.
    assert outputs[:3] == [None, None, None]
    assert outputs[3].macd == pytest.approx(0.5)
    assert outputs[3].signal == pytest.approx(0.5)
    assert outputs[3].histogram == pytest.approx(0.0)


def test_default_macd_becomes_ready_on_the_34th_completed_input():
    macd = MACD()
    values = [macd.update(25_000 + i) for i in range(34)]
    assert all(v is None for v in values[:33])
    assert values[33] is not None


def test_default_macd_matches_independent_reference_on_random_walk():
    rng = random.Random(20261210)
    price = 25_000.0
    series = []
    for _ in range(200):
        price += rng.uniform(-25, 25)
        series.append(round(price, 2))

    macd = MACD(12, 26, 9)
    incremental = [macd.update(x) for x in series]
    expected = reference_macd(series)

    for got, want in zip(incremental, expected, strict=True):
        if want is None:
            assert got is None
        else:
            assert got.macd == pytest.approx(want[0], abs=1e-9)
            assert got.signal == pytest.approx(want[1], abs=1e-9)


def test_macd_rejects_fast_not_shorter_than_slow():
    with pytest.raises(ValueError):
        MACD(26, 12, 9)


# ---------------------------------------------------------------- ATR

ATR_FIXTURE = [(10, 8, 9), (11, 9, 10), (12, 10, 11.5), (11, 7, 8), (9, 8, 8.5)]


def test_atr_wilder_hand_computed():
    atr = ATR(3)
    out = [atr.update(candle(i, h, l, c)) for i, (h, l, c) in enumerate(ATR_FIXTURE)]
    # TRs: 2, 2, 2, 4.5 (gap from 11.5 close down to 7), 1
    assert out[:2] == [None, None]
    assert out[2] == pytest.approx(2.0)
    assert out[3] == pytest.approx((2.0 * 2 + 4.5) / 3)
    assert out[4] == pytest.approx((out[3] * 2 + 1.0) / 3)


def test_atr14_needs_fourteen_candles():
    atr = ATR(14)
    values = [atr.update(candle(i, 101, 99, 100)) for i in range(14)]
    assert all(v is None for v in values[:13])
    assert values[13] == pytest.approx(2.0)


def test_atr_rejects_duplicate_or_older_candles():
    atr = ATR(3)
    atr.update(candle(1, 10, 9, 9.5))
    with pytest.raises(IndicatorInputError):
        atr.update(candle(1, 10, 9, 9.5))
    with pytest.raises(IndicatorInputError):
        atr.update(candle(0, 10, 9, 9.5))


def test_atr_rejects_mixing_instruments_or_timeframes():
    atr = ATR(3)
    atr.update(candle(0, 10, 9, 9.5, instrument="A"))
    with pytest.raises(IndicatorInputError):
        atr.update(candle(1, 10, 9, 9.5, instrument="B"))
    with pytest.raises(IndicatorInputError):
        atr.update(candle(2, 10, 9, 9.5, instrument="A", tf="1m"))


# ---------------------------------------------------------------- VWAP

def test_session_vwap_hand_computed():
    vwap = SessionVWAP()
    assert vwap.update(candle(0, 102, 98, 100, volume=10)) == pytest.approx(100.0)
    # (100*10 + 103*30) / 40
    assert vwap.update(candle(1, 106, 100, 103, volume=30)) == pytest.approx(102.25)


def test_session_vwap_resets_on_new_ist_session():
    vwap = SessionVWAP()
    vwap.update(candle(0, 102, 98, 100, volume=10))
    vwap.update(candle(1, 106, 100, 103, volume=30))
    assert vwap.update(candle(0, 201, 199, 200, volume=5, start=DAY2_OPEN)) == pytest.approx(200)


def test_session_vwap_is_unavailable_for_the_session_once_volume_is_unknown():
    vwap = SessionVWAP()
    vwap.update(candle(0, 102, 98, 100, volume=10))
    assert vwap.update(candle(1, 106, 100, 103, volume=None)) is None
    assert vwap.update(candle(2, 106, 100, 103, volume=50)) is None
    assert not vwap.ready
    # A new session with known volume recovers.
    assert vwap.update(candle(0, 101, 99, 100, volume=1, start=DAY2_OPEN)) == pytest.approx(100)


def test_session_vwap_with_ltp_only_candles_never_becomes_ready():
    vwap = SessionVWAP()
    for i in range(10):
        assert vwap.update(candle(i, 101, 99, 100)) is None


def test_session_vwap_zero_volume_is_not_ready():
    vwap = SessionVWAP()
    assert vwap.update(candle(0, 101, 99, 100, volume=0)) is None


# ---------------------------------------------------------------- crosses

def run_cross(pairs):
    detector = CrossDetector()
    return [detector.update(a, b) for a, b in pairs]


def test_first_observation_is_never_a_cross():
    assert run_cross([(2, 1)]) == [0]
    assert run_cross([(1, 2)]) == [0]


def test_upward_and_downward_crosses():
    assert run_cross([(1, 2), (3, 2), (1, 2)]) == [0, 1, -1]


def test_touch_then_continue_on_same_side_is_not_a_cross():
    assert run_cross([(3, 2), (2, 2), (3, 2)]) == [0, 0, 0]


def test_cross_through_a_touch_counts_once():
    assert run_cross([(1, 2), (2, 2), (3, 2), (4, 2)]) == [0, 0, 1, 0]


def test_equal_values_before_any_side_are_ignored():
    assert run_cross([(2, 2), (3, 2), (1, 2)]) == [0, 0, -1]
