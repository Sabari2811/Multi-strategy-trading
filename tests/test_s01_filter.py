"""ADX(14) and the approved S01 regime / direction / OI entry filter."""

import itertools
import random
from datetime import UTC, datetime, timedelta

import pytest

from nifty_engine.indicators import ADX, IndicatorInputError
from nifty_engine.models import Candle
from nifty_engine.strategies.s01 import Direction
from nifty_engine.strategies.s01_contract import parse_chain
from nifty_engine.strategies.s01_filter import FilterReason, S01EntryFilter, S01FilterConfig

SPOT = "NIDX:40000001"
DAY1 = datetime(2026, 12, 1, 3, 45, tzinfo=UTC)  # 09:15 IST
R = FilterReason


# ------------------------------------------------------------- ADX

def bar(i, high, low, close, tf="15m"):
    return Candle(SPOT, tf, DAY1 + timedelta(minutes=15 * i), close, high, low, close)


def reference_adx(bars, n=14):
    """Whole-series Wilder ADX written independently of the incremental class."""
    plus, minus, trs = [], [], []
    for prev, cur in itertools.pairwise(bars):
        up, down = cur[0] - prev[0], prev[1] - cur[1]
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)
        trs.append(max(cur[0] - cur[1], abs(cur[0] - prev[2]), abs(cur[1] - prev[2])))
    out = [None] * len(bars)

    def wilder_sums(values):
        sums = [None] * len(values)
        total = sum(values[:n])
        sums[n - 1] = total
        for i in range(n, len(values)):
            total = total - total / n + values[i]
            sums[i] = total
        return sums

    sp, sm, st = wilder_sums(plus), wilder_sums(minus), wilder_sums(trs)
    dx = []
    for i in range(n - 1, len(trs)):
        pdi, mdi = 100 * sp[i] / st[i], 100 * sm[i] / st[i]
        dx.append(0.0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi))
    adx = sum(dx[:n]) / n
    out[2 * n - 1] = adx
    for j in range(n, len(dx)):
        adx = (adx * (n - 1) + dx[j]) / n
        out[j + n] = adx
    return out


def test_adx_matches_independent_reference_on_random_bars():
    rng = random.Random(42)
    price, bars = 25_000.0, []
    for _ in range(120):
        price += rng.uniform(-40, 40)
        high, low = price + rng.uniform(0, 25), price - rng.uniform(0, 25)
        bars.append((round(high, 2), round(low, 2), round(price, 2)))
    adx = ADX(14)
    got = [adx.update(bar(i, h, low, c)) for i, (h, low, c) in enumerate(bars)]
    want = reference_adx(bars)
    for g, w in zip(got, want, strict=True):
        if w is None:
            assert g is None
        else:
            assert g == pytest.approx(w, abs=1e-9)


def test_adx_is_ready_on_the_28th_candle():
    adx = ADX(14)
    values = [adx.update(bar(i, 100 + i + 1, 100 + i - 1, 100 + i)) for i in range(28)]
    assert all(v is None for v in values[:27])
    assert values[27] == pytest.approx(100.0)  # a clean uptrend: DX is 100 throughout


def test_adx_is_low_for_symmetric_zigzag():
    adx = ADX(14)
    value = None
    for i in range(40):
        step = 10 if i % 2 else -10
        value = adx.update(bar(i, 100 + step + 5, 100 + step - 5, 100 + step))
    assert value < 10  # no trend: far below the 20 no-trade band


def test_adx_rejects_out_of_order_candles():
    adx = ADX(14)
    adx.update(bar(1, 101, 99, 100))
    with pytest.raises(IndicatorInputError):
        adx.update(bar(0, 101, 99, 100))


# ------------------------------------------------------------- regime/direction

def session_starts(count, days_from=0):
    """15m candle starts over real sessions (25 per session)."""
    starts = []
    i = 0
    while len(starts) < count:
        day, slot = divmod(i, 25)
        starts.append(DAY1 + timedelta(days=day + days_from, minutes=15 * slot))
        i += 1
    return starts


def trend_candles(count, step):
    out = []
    for i, start in enumerate(session_starts(count)):
        c = 25_000 + step * i
        out.append(Candle(SPOT, "15m", start, c, c + abs(step) / 2, c - abs(step) / 2, c))
    return out


def fed_filter(candles, **config):
    f = S01EntryFilter(SPOT, S01FilterConfig(**config))
    for candle in candles:
        f.on_candle(candle)
    return f


def closed_after(candles):
    """Confirmation close 5 minutes after the last 15m candle ended."""
    return candles[-1].timestamp + timedelta(minutes=20)


def oi_chain(received, put_add=0.0, call_add=0.0, spot=25_000.0, put=1_000.0, call=1_000.0,
             strikes=range(24_500, 25_550, 50)):
    data = {
        "expiry": "2026-12-08", "underlying_ltp": spot,
        "strikes": {
            str(k): {"ce": {"last_price": 100, "oi": call + call_add},
                     "pe": {"last_price": 100, "oi": put + put_add}}
            for k in strikes
        },
    }
    return parse_chain(data, received)


def with_baseline(f, candles):
    """Neutral chain snapshots once a minute, 40 to 30 minutes before the close."""
    closed = closed_after(candles)
    for minutes in range(40, 29, -1):
        f.on_chain(oi_chain(closed - timedelta(minutes=minutes)))
    return f


UP = trend_candles(55, 10)
DOWN = trend_candles(55, -10)


def test_uptrend_with_put_build_up_passes_long_with_one_to_three():
    f = with_baseline(fed_filter(UP), UP)
    closed = closed_after(UP)
    result = f.evaluate(Direction.LONG, closed, oi_chain(closed, put_add=500, put=1_100))
    assert result.reason is R.PASSED
    assert result.reward_to_risk == 3.0
    assert result.adx == pytest.approx(100.0)
    assert result.put_oi_added > result.call_oi_added
    assert result.pcr >= 1.0


def test_weak_trend_band_gives_one_to_two():
    f = with_baseline(fed_filter(UP, adx_no_trade_below=20, adx_trend_from=100.5), UP)
    closed = closed_after(UP)
    result = f.evaluate(Direction.LONG, closed, oi_chain(closed, put_add=500))
    assert (result.reason, result.reward_to_risk) == (R.PASSED, 2.0)


def test_low_adx_is_range_no_trade():
    f = with_baseline(fed_filter(UP, adx_no_trade_below=100.5, adx_trend_from=101), UP)
    closed = closed_after(UP)
    assert f.evaluate(Direction.LONG, closed, oi_chain(closed, put_add=500)).reason is (
        R.REGIME_RANGE
    )


def test_long_against_downtrend_is_rejected_and_short_passes_with_call_build_up():
    f = with_baseline(fed_filter(DOWN), DOWN)
    closed = closed_after(DOWN)
    snap = oi_chain(closed, call_add=500, call=1_100)
    assert f.evaluate(Direction.LONG, closed, snap).reason is R.DIRECTION_AGAINST
    assert f.evaluate(Direction.SHORT, closed, snap).reason is R.PASSED


def test_oi_against_the_setup_is_rejected():
    f = with_baseline(fed_filter(UP), UP)
    closed = closed_after(UP)
    assert f.evaluate(Direction.LONG, closed, oi_chain(closed, call_add=500)).reason is (
        R.OI_AGAINST
    )


def test_pcr_below_one_rejects_long_even_with_put_build_up():
    f = with_baseline(fed_filter(UP), UP)
    closed = closed_after(UP)
    snap = oi_chain(closed, put_add=100, put=500, call=1_000)  # puts 600 vs calls 1,000
    result = f.evaluate(Direction.LONG, closed, snap)
    assert result.reason is R.OI_AGAINST
    assert result.pcr < 1.0


def test_not_enough_15m_history_is_not_ready():
    candles = UP[:27]
    f = with_baseline(fed_filter(candles), candles)
    closed = closed_after(candles)
    assert f.evaluate(Direction.LONG, closed, oi_chain(closed)).reason is R.REGIME_NOT_READY


def test_stale_15m_candle_is_rejected():
    f = with_baseline(fed_filter(UP), UP)
    late = UP[-1].timestamp + timedelta(minutes=45)
    assert f.evaluate(Direction.LONG, late, oi_chain(late)).reason is R.REGIME_STALE


def test_future_15m_candle_is_never_used():
    f = with_baseline(fed_filter(UP), UP)
    early = UP[-1].timestamp + timedelta(minutes=10)  # last 15m candle not yet ended
    result = f.evaluate(Direction.LONG, early, oi_chain(early, put_add=500))
    assert result.reason is R.PASSED  # judged on the previous, completed candle


def test_missing_baseline_fails_oi_gate():
    f = fed_filter(UP)
    closed = closed_after(UP)
    assert f.evaluate(Direction.LONG, closed, oi_chain(closed)).reason is R.OI_NO_BASELINE


def test_less_than_thirty_minutes_of_snapshots_fails_closed():
    f = fed_filter(UP)
    closed = closed_after(UP)
    for minutes in range(29, 0, -1):  # 29 minutes of history only (late start)
        f.on_chain(oi_chain(closed - timedelta(minutes=minutes)))
    result = f.evaluate(Direction.LONG, closed, oi_chain(closed, put_add=500))
    assert result.reason is R.OI_NO_BASELINE


def test_snapshot_exactly_thirty_minutes_old_is_the_baseline():
    f = fed_filter(UP)
    closed = closed_after(UP)
    f.on_chain(oi_chain(closed - timedelta(minutes=30)))
    result = f.evaluate(Direction.LONG, closed, oi_chain(closed, put_add=500))
    assert result.reason is R.PASSED
    assert (result.put_oi_added, result.call_oi_added) == (11 * 500, 0)


def test_oi_change_is_measured_against_thirty_minutes_ago_not_the_open():
    f = fed_filter(UP)
    closed = closed_after(UP)
    f.on_chain(oi_chain(closed - timedelta(minutes=34), put_add=-400))  # older: puts lower
    f.on_chain(oi_chain(closed - timedelta(minutes=30)))  # newest one >= 30 min old
    f.on_chain(oi_chain(closed - timedelta(minutes=10), put_add=900))  # too recent
    result = f.evaluate(Direction.LONG, closed, oi_chain(closed, call_add=100))
    assert result.reason is R.OI_AGAINST
    assert (result.put_oi_added, result.call_oi_added) == (0, 11 * 100)


def test_baseline_older_than_tolerance_after_a_feed_gap_is_not_used():
    f = fed_filter(UP)
    closed = closed_after(UP)
    f.on_chain(oi_chain(closed - timedelta(minutes=36)))  # 30 + 5 minute tolerance exceeded
    f.on_chain(oi_chain(closed - timedelta(minutes=5)))
    result = f.evaluate(Direction.LONG, closed, oi_chain(closed, put_add=500))
    assert result.reason is R.OI_NO_BASELINE


def test_previous_session_oi_is_never_the_baseline():
    f = fed_filter(UP)
    closed = closed_after(UP).replace(hour=4, minute=10)  # 09:40 IST
    f.on_chain(oi_chain(closed - timedelta(minutes=31)))  # 09:09 IST, before the open
    f.on_chain(oi_chain(closed - timedelta(days=1)))  # yesterday, same clock time
    early = S01EntryFilter(SPOT, S01FilterConfig())
    early.on_chain(oi_chain(closed - timedelta(hours=18, minutes=10)))  # yesterday 15:30
    early.on_chain(oi_chain(closed - timedelta(minutes=5)))
    assert early._oi_baseline(closed) is None
    assert f._oi_baseline(closed) is not None  # 09:09 today is the same IST date


def test_history_is_pruned_to_the_lookback_window():
    f = S01EntryFilter(SPOT, S01FilterConfig())
    start = closed_after(UP) - timedelta(hours=2)
    for seconds in range(0, 7_200, 2):  # two hours of 2-second polling
        f.on_chain(oi_chain(start + timedelta(seconds=seconds)))
    assert len(f._oi_history) <= 35 * 30 + 1


def test_out_of_order_snapshot_is_ignored():
    f = fed_filter(UP)
    closed = closed_after(UP)
    f.on_chain(oi_chain(closed - timedelta(minutes=5)))
    f.on_chain(oi_chain(closed - timedelta(minutes=31)))  # arrives late: ignored
    assert f.evaluate(Direction.LONG, closed, oi_chain(closed, put_add=500)).reason is (
        R.OI_NO_BASELINE
    )


def test_window_without_five_strikes_each_side_is_incomplete():
    f = with_baseline(fed_filter(UP), UP)
    closed = closed_after(UP)
    snap = oi_chain(closed, put_add=500, strikes=range(24_800, 25_250, 50))  # 9 strikes
    assert f.evaluate(Direction.LONG, closed, snap).reason is R.OI_INCOMPLETE


def test_missing_oi_on_one_strike_is_incomplete():
    f = with_baseline(fed_filter(UP), UP)
    closed = closed_after(UP)
    snap = oi_chain(closed, put_add=500)
    data = {
        "expiry": "2026-12-08", "underlying_ltp": 25_000,
        "strikes": {
            str(q.strike).removesuffix(".0"): {} for q in snap.quotes
        },
    }
    for q in snap.quotes:
        side = "ce" if q.option_type.value == "CE" else "pe"
        entry = {"last_price": 100}
        if not (q.strike == 25_000 and side == "pe"):
            entry["oi"] = q.oi
        data["strikes"][str(q.strike).removesuffix(".0")][side] = entry
    assert f.evaluate(Direction.LONG, closed, parse_chain(data, closed)).reason is (
        R.OI_INCOMPLETE
    )


def test_negative_oi_is_treated_as_missing():
    snap = parse_chain(
        {"expiry": "2026-12-08", "strikes": {"25000": {"ce": {"oi": -5}}}},
        datetime(2026, 12, 3, 5, 0, tzinfo=UTC),
    )
    assert snap.quotes[0].oi is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"adx_no_trade_below": 25, "adx_trend_from": 20},
        {"oi_strikes_each_side": 0},
        {"weak_trend_reward_to_risk": 3.0, "trend_reward_to_risk": 2.0},
        {"oi_lookback": timedelta(0)},
        {"oi_lookback_tolerance": timedelta(minutes=-1)},
    ],
)
def test_filter_config_validation(kwargs):
    with pytest.raises(ValueError):
        S01FilterConfig(**kwargs)


def test_approved_filter_config_matches_recorded_rules():
    from nifty_engine.strategies.s01_config import approved_filter_config

    cfg = approved_filter_config()
    assert (cfg.adx_period, cfg.ema_period) == (14, 21)
    assert (cfg.adx_no_trade_below, cfg.adx_trend_from) == (20.0, 25.0)
    assert (cfg.weak_trend_reward_to_risk, cfg.trend_reward_to_risk) == (2.0, 3.0)
    assert (cfg.oi_strikes_each_side, cfg.long_min_pcr) == (5, 1.0)
    assert (cfg.oi_lookback, cfg.oi_lookback_tolerance) == (
        timedelta(minutes=30), timedelta(minutes=5))
