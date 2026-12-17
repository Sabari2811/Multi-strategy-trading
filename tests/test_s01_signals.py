"""Strategy 01 setup detection: state machine permutations and indicator wiring."""

import random
from datetime import UTC, datetime, timedelta

import pytest

from nifty_engine.models import Candle
from nifty_engine.strategies.s01 import (
    Direction,
    S01EventKind,
    S01SetupTracker,
    S01SignalConfig,
    S01SignalEngine,
)

K = S01EventKind
T0 = datetime(2026, 12, 3, 3, 45, tzinfo=UTC)  # 09:15 IST
SPOT = "NIDX:40000001"


def ts(i):
    return T0 + timedelta(minutes=5 * i)


def run_tracker(steps, window=3):
    """steps: list of (ema_cross, macd_cross). Returns [(index, kind, direction, n)]."""
    tracker = S01SetupTracker(window)
    out = []
    for i, (ema, macd) in enumerate(steps):
        for event in tracker.step(ema, macd, ts(i)):
            out.append((i, event.kind, event.direction, event.candles_after_setup))
    return out, tracker


# ------------------------------------------------------------- tracker rules

@pytest.mark.parametrize("delay", [1, 2, 3])
def test_bullish_confirms_on_each_of_the_next_three_candles(delay):
    steps = [(1, 0)] + [(0, 0)] * (delay - 1) + [(0, 1)]
    events, tracker = run_tracker(steps)
    assert events == [
        (0, K.SETUP_STARTED, Direction.LONG, 0),
        (delay, K.CONFIRMED, Direction.LONG, delay),
    ]
    assert tracker.pending is None


@pytest.mark.parametrize("delay", [1, 2, 3])
def test_bearish_confirms_on_each_of_the_next_three_candles(delay):
    steps = [(-1, 0)] + [(0, 0)] * (delay - 1) + [(0, -1)]
    events, _ = run_tracker(steps)
    assert events[-1] == (delay, K.CONFIRMED, Direction.SHORT, delay)


def test_setup_expires_after_three_candles_and_fourth_candle_macd_does_not_confirm():
    events, tracker = run_tracker([(1, 0), (0, 0), (0, 0), (0, 0), (0, 1)])
    assert events == [
        (0, K.SETUP_STARTED, Direction.LONG, 0),
        (3, K.EXPIRED, Direction.LONG, 3),
    ]
    assert tracker.pending is None


def test_macd_cross_on_the_same_candle_as_ema_cross_does_not_confirm():
    events, tracker = run_tracker([(1, 1), (0, 0), (0, 0), (0, 0)])
    assert events == [
        (0, K.SETUP_STARTED, Direction.LONG, 0),
        (3, K.EXPIRED, Direction.LONG, 3),
    ]
    assert tracker.pending is None


def test_macd_cross_against_the_setup_is_ignored_and_a_later_matching_cross_confirms():
    events, _ = run_tracker([(1, 0), (0, -1), (0, 1)])
    assert events == [
        (0, K.SETUP_STARTED, Direction.LONG, 0),
        (2, K.CONFIRMED, Direction.LONG, 2),
    ]


def test_only_the_first_matching_macd_cross_confirms():
    events, _ = run_tracker([(1, 0), (0, 1), (0, -1), (0, 1)])
    assert [e[1] for e in events] == [K.SETUP_STARTED, K.CONFIRMED]


def test_macd_cross_without_a_prior_ema_cross_does_nothing():
    events, tracker = run_tracker([(0, 1), (0, -1), (0, 1)])
    assert events == []
    assert tracker.pending is None


def test_opposite_ema_cross_cancels_and_starts_new_setup_in_new_direction():
    events, tracker = run_tracker([(1, 0), (0, 0), (-1, 0), (0, -1)])
    assert events == [
        (0, K.SETUP_STARTED, Direction.LONG, 0),
        (2, K.CANCELLED_OPPOSITE_CROSS, Direction.LONG, 2),
        (2, K.SETUP_STARTED, Direction.SHORT, 0),
        (3, K.CONFIRMED, Direction.SHORT, 1),
    ]
    assert tracker.pending is None


def test_new_setup_window_restarts_from_the_opposite_cross():
    steps = [(1, 0), (-1, 0), (0, 0), (0, 0), (0, -1)]
    events, _ = run_tracker(steps)
    assert events[-1] == (4, K.CONFIRMED, Direction.SHORT, 3)


def test_opposite_ema_cross_with_same_candle_macd_does_not_confirm_new_setup():
    events, tracker = run_tracker([(1, 0), (-1, -1)])
    assert [e[1] for e in events] == [
        K.SETUP_STARTED, K.CANCELLED_OPPOSITE_CROSS, K.SETUP_STARTED,
    ]
    assert tracker.pending is not None
    assert tracker.pending.direction is Direction.SHORT


def test_after_confirmation_a_new_ema_cross_is_needed():
    events, _ = run_tracker([(1, 0), (0, 1), (0, -1), (0, 1)])
    assert [e[1] for e in events] == [K.SETUP_STARTED, K.CONFIRMED]


def test_after_expiry_a_new_ema_cross_starts_fresh():
    events, _ = run_tracker([(1, 0), (0, 0), (0, 0), (0, 0), (-1, 0), (0, -1)])
    assert [e[1] for e in events] == [
        K.SETUP_STARTED, K.EXPIRED, K.SETUP_STARTED, K.CONFIRMED,
    ]


def test_tracker_rejects_invalid_cross_values():
    with pytest.raises(ValueError):
        S01SetupTracker().step(2, 0, ts(0))


def test_cancel_without_pending_setup_emits_nothing():
    assert S01SetupTracker().cancel(K.CANCELLED_DATA_GAP, ts(0)) == []


# ------------------------------------------------------------- engine wiring

def spot(i, close, start=T0, instrument=SPOT, tf="5m"):
    return Candle(
        instrument=instrument, timeframe=tf,
        timestamp=start + timedelta(minutes=5 * i),
        open=close, high=close, low=close, close=close,
    )


def session_ts(i):
    """Index i -> start of the i-th real session candle (75 x 5m per session)."""
    day, slot = divmod(i, 75)
    return T0 + timedelta(days=day, minutes=5 * slot)


def session_candle(i, close):
    return Candle(
        instrument=SPOT, timeframe="5m", timestamp=session_ts(i),
        open=close, high=close, low=close, close=close,
    )


def random_walk(seed, n):
    rng = random.Random(seed)
    price, closes = 25_000.0, []
    for _ in range(n):
        price += rng.uniform(-30, 30)
        closes.append(round(price, 2))
    return closes


def ref_ema(series, period):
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


def ref_crosses(closes):
    """Independent cross computation over the whole series (no ties occur)."""
    fast, slow = ref_ema(closes, 9), ref_ema(closes, 21)
    e12, e26 = ref_ema(closes, 12), ref_ema(closes, 26)
    first_macd = 25
    macd = [e12[i] - e26[i] for i in range(first_macd, len(closes))]
    sig = ref_ema(macd, 9)
    ready = first_macd + 8  # index 33: 34th candle
    ema_x, macd_x = [], []
    prev_e = prev_m = None
    for i in range(ready, len(closes)):
        e_side = 1 if fast[i] > slow[i] else -1
        m_side = 1 if macd[i - first_macd] > sig[i - first_macd] else -1
        ema_x.append(0 if prev_e in (None, e_side) else e_side)
        macd_x.append(0 if prev_m in (None, m_side) else m_side)
        prev_e, prev_m = e_side, m_side
    return ready, ema_x, macd_x


def engine():
    return S01SignalEngine(S01SignalConfig(spot_instrument=SPOT))


@pytest.mark.parametrize("seed", [1, 2, 3, 20261210])
def test_engine_matches_independent_cross_reference_on_random_walks(seed):
    closes = random_walk(seed, 400)
    s01 = engine()
    got = []
    for i, close in enumerate(closes):
        got += [
            (e.candle_start, e.kind, e.direction)
            for e in s01.on_candle(session_candle(i, close))
        ]

    ready, ema_x, macd_x = ref_crosses(closes)
    tracker = S01SetupTracker(3)
    want = []
    for offset, (e, m) in enumerate(zip(ema_x, macd_x, strict=True)):
        i = ready + offset
        t = session_ts(i)
        if i % 75 == 0:
            want += [
                (ev.candle_start, ev.kind, ev.direction)
                for ev in tracker.cancel(K.CANCELLED_SESSION_CHANGE, t)
            ]
        want += [(ev.candle_start, ev.kind, ev.direction) for ev in tracker.step(e, m, t)]

    assert got == want
    assert any(kind is K.SETUP_STARTED for _, kind, _ in got)


def test_combined_random_walks_exercise_confirmation_and_expiry():
    kinds = set()
    for seed in range(1, 30):
        s01 = engine()
        for i, close in enumerate(random_walk(seed, 400)):
            kinds |= {e.kind for e in s01.on_candle(session_candle(i, close))}
    assert {K.SETUP_STARTED, K.CONFIRMED, K.EXPIRED} <= kinds


def test_no_events_before_indicators_are_warm():
    s01 = engine()
    closes = [25_000 - 10 * i for i in range(20)] + [24_800 + 40 * i for i in range(13)]
    events = [s01.on_candle(spot(i, c)) for i, c in enumerate(closes)]
    assert all(e == [] for e in events)  # 33 candles: MACD not ready yet


def test_engine_ignores_other_instruments_and_timeframes():
    s01 = engine()
    assert s01.on_candle(spot(0, 100, instrument="NFO:1")) == []
    assert s01.on_candle(spot(0, 100, tf="1m")) == []
    assert s01.on_candle(spot(0, 100)) == []  # still accepted afterwards


def test_engine_rejects_duplicate_or_older_spot_candles():
    s01 = engine()
    s01.on_candle(spot(1, 100))
    with pytest.raises(ValueError):
        s01.on_candle(spot(1, 100))
    with pytest.raises(ValueError):
        s01.on_candle(spot(0, 100))


def feed_until_setup(s01, closes):
    """Feed candles until a setup is left pending; return the next index."""
    for i, close in enumerate(closes):
        s01.on_candle(session_candle(i, close))
        if s01.tracker.pending is not None and (i + 2) % 75 > 1:
            return i + 1
    raise AssertionError("fixture never produced a pending setup")


def test_data_gap_inside_session_cancels_pending_setup_and_ignores_that_candle():
    s01 = engine()
    closes = random_walk(7, 300)
    nxt = feed_until_setup(s01, closes)
    # Skip one 5m interval inside the same session.
    events = s01.on_candle(session_candle(nxt + 1, closes[nxt]))
    assert [e.kind for e in events] == [K.CANCELLED_DATA_GAP]
    assert s01.tracker.pending is None


def test_new_session_cancels_pending_setup():
    s01 = engine()
    closes = random_walk(7, 300)
    nxt = feed_until_setup(s01, closes)
    next_day = session_ts(nxt).replace(hour=3, minute=45) + timedelta(days=1)
    events = s01.on_candle(spot(0, closes[nxt], start=next_day))
    assert events[0].kind is K.CANCELLED_SESSION_CHANGE
    assert all(e.kind is not K.CONFIRMED for e in events)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"spot_instrument": " "},
        {"spot_instrument": SPOT, "timeframe": "15m"},
        {"spot_instrument": SPOT, "ema_fast": 21, "ema_slow": 9},
        {"spot_instrument": SPOT, "confirmation_window": 0},
    ],
)
def test_config_validation(kwargs):
    with pytest.raises(ValueError):
        S01SignalConfig(**kwargs)


# ------------------------------------------------------------- EMA-only (2026-12-17)

def test_ema_only_tracker_confirms_on_the_cross_candle_and_ignores_macd():
    tracker = S01SetupTracker(3, require_macd=False)
    up = tracker.step(1, 0, ts(0))
    assert [e.kind for e in up] == [K.SETUP_STARTED, K.CONFIRMED]
    assert up[1].direction.value == "LONG" and up[1].candle_start == ts(0)
    assert tracker.pending is None
    assert tracker.step(0, 1, ts(1)) == []  # a MACD cross alone does nothing
    down = tracker.step(-1, 0, ts(2))
    assert [e.kind for e in down] == [K.SETUP_STARTED, K.CONFIRMED]
    assert down[1].direction.value == "SHORT"


def test_ema_only_engine_is_ready_before_macd_and_confirms_every_cross():
    ema_only = S01SignalEngine(S01SignalConfig(spot_instrument=SPOT, require_macd=False))
    closes = random_walk(7, 300)
    confirmed, starts = [], []
    for i, close in enumerate(closes):
        for e in ema_only.on_candle(session_candle(i, close)):
            (confirmed if e.kind is K.CONFIRMED else starts).append(e.candle_start)
        if i == 21:  # EMA(21) warm after 21 candles; MACD(12,26,9) needs 34
            assert ema_only.ready
    assert confirmed and confirmed == starts  # every EMA cross confirms on its own candle


def test_approved_config_drops_macd():
    from nifty_engine.strategies.s01_config import (
        approved_option_trend_config,
        approved_signal_config,
    )

    assert approved_signal_config().require_macd is False
    assert approved_option_trend_config().require_macd is False


def test_engine_exposes_spot_macd_state_for_the_booster():
    e = S01SignalEngine(S01SignalConfig(spot_instrument=SPOT, require_macd=False))
    for i, close in enumerate(random_walk(3, 40)):
        e.on_candle(session_candle(i, close))
        if i == 20:
            assert e.macd_state is None  # MACD(12,26,9) needs 34 candles
    assert e.macd_state is not None and len(e.macd_state) == 2
