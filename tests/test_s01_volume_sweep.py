"""S01 option volume confirmation and liquidity-sweep filter (synthetic fixtures)."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from nifty_engine.market_data import MarketDataProvider, MergedMarketDataProvider
from nifty_engine.models import Candle, MarketEvent
from nifty_engine.paper_s01 import OptionVolumeFetcher, build_s01
from nifty_engine.strategies.replay import replay
from nifty_engine.strategies.s01 import Direction
from nifty_engine.strategies.s01_sweep import (
    LiquiditySweepFilter,
    S01SweepConfig,
    SweepReason,
)
from nifty_engine.strategies.s01_volume import (
    OptionVolumeBook,
    S01VolumeConfig,
    VolumeStatus,
)
from tests.test_s01_strategy import (
    CE,
    CLOSED,
    CONFIRM_START,
    SPOT,
    base_items,
    chain_event,
    kinds,
    make_strategy,
    quote_event,
)

FIVE = timedelta(minutes=5)


# ------------------------------------------------------------- volume book

def book_with(volumes, signal, start=CONFIRM_START):
    """Record len(volumes) candles before ``start`` and the signal candle at ``start``."""
    book = OptionVolumeBook(S01VolumeConfig(1.5, 20))
    for i, v in enumerate(volumes):
        book.record_history(CE, start - FIVE * (len(volumes) - i), v)
    if signal != "missing":
        book.record_history(CE, start, signal)
    return book


def test_volume_passes_at_exactly_one_and_a_half_times_the_average():
    check = book_with([100.0] * 20, 150.0).check(CE, CONFIRM_START)
    assert check.status is VolumeStatus.PASSED
    assert (check.average_volume, check.required_volume, check.history) == (100.0, 150.0, 20)


def test_volume_below_threshold_is_low():
    check = book_with([100.0] * 20, 149.0).check(CE, CONFIRM_START)
    assert check.status is VolumeStatus.LOW


def test_only_the_last_twenty_candles_are_averaged():
    # 5 old huge candles are outside the 20-candle window.
    check = book_with([10_000.0] * 5 + [100.0] * 20, 150.0).check(CE, CONFIRM_START)
    assert check.status is VolumeStatus.PASSED
    assert check.average_volume == 100.0


def test_candles_after_the_signal_are_ignored():
    book = book_with([100.0] * 20, 150.0)
    book.record_history(CE, CONFIRM_START + FIVE, 1_000_000.0)
    assert book.check(CE, CONFIRM_START).status is VolumeStatus.PASSED


@pytest.mark.parametrize(
    ("volumes", "signal", "status"),
    [
        ([100.0] * 19, 500.0, VolumeStatus.HISTORY_SHORT),
        ([0.0] * 20, 500.0, VolumeStatus.HISTORY_SHORT),
        ([100.0] * 20, None, VolumeStatus.UNKNOWN),
        ([100.0] * 19 + [None], 500.0, VolumeStatus.UNKNOWN),
        ([100.0] * 20, "missing", VolumeStatus.WAITING),
    ],
)
def test_volume_fails_closed(volumes, signal, status):
    assert book_with(volumes, signal).check(CE, CONFIRM_START).status is status


def test_live_candles_without_volume_never_hide_known_volume():
    book = book_with([100.0] * 20, 150.0)
    book.on_candle(Candle(CE, "5m", CONFIRM_START, 1, 1, 1, 1, None))
    book.on_candle(Candle(CE, "5m", CONFIRM_START, 1, 1, 1, 1, 10.0))  # known value kept
    assert book.check(CE, CONFIRM_START).status is VolumeStatus.PASSED


def test_volume_config_validation():
    with pytest.raises(ValueError):
        S01VolumeConfig(multiplier=0)
    with pytest.raises(ValueError):
        S01VolumeConfig(lookback=0)


# ------------------------------------------------------------- strategy flow

def volume_event(at, signal_volume, history=20, base=100.0):
    rows = [
        {"start": (CONFIRM_START - FIVE * (history - i)).isoformat(), "volume": base}
        for i in range(history)
    ]
    if signal_volume != "missing":
        rows.append({"start": CONFIRM_START.isoformat(), "volume": signal_volume})
    return MarketEvent(f"vol-{at.isoformat()}", at, CE, {"kind": "option_volume", "candles": rows})


def volume_strategy():
    s = make_strategy()
    s.volume_book = OptionVolumeBook(S01VolumeConfig(1.5, 20))
    requests = []
    s.request_volume = lambda *args: requests.append(args)
    return s, requests


def test_entry_waits_for_volume_then_fills_on_the_next_quote():
    s, requests = volume_strategy()
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=6), 199, 200),  # before volume: ignored
        volume_event(CLOSED + timedelta(seconds=7), 200.0),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    assert kinds(s) == [
        ("CONFIRMED", None), ("FILTER_PASSED", None), ("CONTRACT_SELECTED", None),
        ("VOLUME_WAITING", None), ("VOLUME_CONFIRMED", None), ("ENTRY_FILLED", None),
    ]
    assert requests == [(CE, CONFIRM_START, CLOSED + timedelta(seconds=30))]
    confirmed = s.audit[4].detail
    assert (confirmed["signal_volume"], confirmed["required_volume"]) == (200.0, 150.0)
    assert s.position.open_trade.entry_time == CLOSED + timedelta(seconds=8)


def test_low_volume_skips_the_entry_and_logs_numbers():
    s, _ = volume_strategy()
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        volume_event(CLOSED + timedelta(seconds=7), 120.0),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", "VOLUME_LOW")
    assert s.audit[-1].detail["average_volume"] == 100.0
    assert s.position.open_trade is None


@pytest.mark.parametrize(
    ("event_args", "reason"),
    [
        ((None,), "VOLUME_UNKNOWN"),
        ((500.0, 5), "VOLUME_HISTORY_SHORT"),
    ],
)
def test_bad_volume_data_fails_closed(event_args, reason):
    s, _ = volume_strategy()
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        volume_event(CLOSED + timedelta(seconds=7), *event_args),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    assert kinds(s)[-1] == ("ENTRY_SKIPPED", reason)


def test_no_volume_before_deadline_skips_the_entry():
    s, _ = volume_strategy()
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        volume_event(CLOSED + timedelta(seconds=7), "missing"),  # not published yet
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
        quote_event(CLOSED + timedelta(seconds=31), 199, 200),
    ])
    assert ("ENTRY_SKIPPED", "NO_VOLUME_IN_TIME") in kinds(s)
    assert s.position.open_trade is None


def test_volume_already_known_from_backfill_needs_no_request():
    s, requests = volume_strategy()
    for i in range(20):
        s.volume_book.record_history(CE, CONFIRM_START - FIVE * (20 - i), 100.0)
    s.volume_book.record_history(CE, CONFIRM_START, 300.0)
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    assert requests == []
    assert kinds(s)[-2:] == [("VOLUME_CONFIRMED", None), ("ENTRY_FILLED", None)]


def test_fetch_error_is_logged_and_entry_still_waits():
    s, _ = volume_strategy()
    error = MarketEvent("err", CLOSED + timedelta(seconds=6), CE,
                        {"kind": "option_volume", "error": "HTTP 500"})
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        error,
        volume_event(CLOSED + timedelta(seconds=9), 200.0),
        quote_event(CLOSED + timedelta(seconds=10), 199, 200),
    ])
    assert ("VOLUME_FETCH_FAILED", None) in kinds(s)
    assert kinds(s)[-1] == ("ENTRY_FILLED", None)


def test_build_s01_turns_both_rules_on_by_default():
    s = build_s01(lambda _d: [], lambda _r: None, 0.0)
    assert s.volume_book is not None and s.sweep_filter is not None
    off = build_s01(lambda _d: [], lambda _r: None, 0.0, volume_rule=False, sweep_filter=False)
    assert off.volume_book is None and off.sweep_filter is None


# ------------------------------------------------------------- volume fetcher

class FakeHistory:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    async def get_historical_candles(self, codes, interval, start_ms, end_ms):
        self.calls.append((codes, interval, start_ms, end_ms))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def ts(start):
    return int(start.timestamp())


async def test_fetcher_retries_until_the_signal_candle_appears():
    now = CLOSED + timedelta(seconds=3)
    older = {"NFO_42745": {"candles": [
        {"ts": ts(CONFIRM_START - FIVE), "o": 1, "h": 1, "l": 1, "c": 1, "v": 100}]}}
    newer = {"NFO_42745": {"candles": [
        {"ts": ts(CONFIRM_START - FIVE), "o": 1, "h": 1, "l": 1, "c": 1, "v": 100},
        {"ts": ts(CONFIRM_START), "o": 1, "h": 1, "l": 1, "c": 1, "v": 400},
        {"ts": ts(CLOSED), "o": 1, "h": 1, "l": 1, "c": 1, "v": 9}]}}  # still forming: dropped
    history = FakeHistory([RuntimeError("timeout"), older, newer])
    fetcher = OptionVolumeFetcher(history, retry_seconds=0.0, now=lambda: now)
    fetcher.request(CE, CONFIRM_START, CLOSED + timedelta(seconds=30))
    stream = fetcher.stream()
    events = [await anext(stream) for _ in range(3)]
    await stream.aclose()
    assert events[0].payload["error"] == "timeout"
    assert [r["volume"] for r in events[1].payload["candles"]] == [100.0]
    assert events[2].payload["candles"][-1] == {"start": CONFIRM_START.isoformat(), "volume": 400.0}
    assert all(e.instrument == CE and e.payload["kind"] == "option_volume" for e in events)
    assert history.calls[0][:2] == (["NFO_42745"], "5minute")
    assert history.responses == []


async def test_fetcher_stops_retrying_at_the_deadline():
    now = CLOSED + timedelta(seconds=29)
    history = FakeHistory([{"NFO_42745": {"candles": []}}])
    fetcher = OptionVolumeFetcher(history, retry_seconds=3.0, now=lambda: now)
    fetcher.request(CE, CONFIRM_START, CLOSED + timedelta(seconds=30))
    stream = fetcher.stream()
    first = await anext(stream)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(anext(stream), 0.05)  # waiting for the next request
    await stream.aclose()
    assert first.payload["candles"] == [] and len(history.calls) == 1


class Finite(MarketDataProvider):
    def __init__(self, events):
        self.events = events

    async def stream(self):
        for event in self.events:
            yield event


class Endless(MarketDataProvider):
    async def stream(self):
        await asyncio.Event().wait()
        yield  # pragma: no cover


async def test_merged_stream_ends_when_main_providers_end_despite_auxiliary():
    event = MarketEvent("a", CLOSED, SPOT, {})
    merged = MergedMarketDataProvider([Finite([event])], auxiliary=[Endless()])
    seen = [e async for e in merged.stream()]
    assert seen == [event]


# ------------------------------------------------------------- sweep filter

DAY1 = datetime(2026, 12, 2, 3, 45, tzinfo=UTC)  # 09:15 IST, previous session
DAY2 = datetime(2026, 12, 3, 3, 45, tzinfo=UTC)


def bar(start, high, low, close, instrument=SPOT):
    return Candle(instrument, "5m", start, close, high, low, close)


def sweep_filter(prev_high=25_100.0, prev_low=24_900.0, today=(), config=None):
    f = LiquiditySweepFilter(SPOT, config or S01SweepConfig(min_previous_session_candles=75))
    for i in range(75):
        f.on_candle(bar(DAY1 + FIVE * i, prev_high if i == 10 else 25_000,
                        prev_low if i == 20 else 24_990, 24_995))
    for i, (high, low, close) in enumerate(today):
        f.on_candle(bar(DAY2 + FIVE * i, high, low, close))
    return f


SIGNAL = DAY2 + FIVE * 3


@pytest.mark.parametrize(
    ("signal_bar", "direction", "reason"),
    [
        # took the previous session high (25,100) and closed back below it
        ((25_120, 25_040, 25_090), Direction.LONG, SweepReason.SWEPT_PREVIOUS_SESSION_HIGH),
        # broke the previous session high and closed above it: a breakout, allowed
        ((25_120, 25_040, 25_110), Direction.LONG, SweepReason.PASSED),
        # took today's high (25,060) and closed back below it
        ((25_070, 25_020, 25_050), Direction.LONG, SweepReason.SWEPT_SESSION_HIGH),
        ((25_050, 25_020, 25_045), Direction.LONG, SweepReason.PASSED),
        # shorts mirror on the lows: previous low 24,900, today's low 24,950
        ((24_990, 24_880, 24_910), Direction.SHORT, SweepReason.SWEPT_PREVIOUS_SESSION_LOW),
        ((24_990, 24_940, 24_960), Direction.SHORT, SweepReason.SWEPT_SESSION_LOW),
        ((24_990, 24_940, 24_945), Direction.SHORT, SweepReason.PASSED),
        # a high sweep does not block a short, and vice versa
        ((25_120, 25_040, 25_090), Direction.SHORT, SweepReason.PASSED),
    ],
)
def test_sweep_rule(signal_bar, direction, reason):
    today = [(25_060, 24_950, 25_000), (25_010, 24_990, 25_000), (25_010, 24_990, 25_000)]
    f = sweep_filter(today=[*today, signal_bar])
    assert f.evaluate(direction, SIGNAL).reason is reason


def test_sweep_levels_can_be_switched_off():
    today = [(25_060, 24_950, 25_000)] * 3 + [(25_070, 25_020, 25_050)]
    f = sweep_filter(today=today, config=S01SweepConfig(check_session=False))
    assert f.evaluate(Direction.LONG, SIGNAL).passed
    with pytest.raises(ValueError):
        S01SweepConfig(check_previous_session=False, check_session=False)


def test_sweep_fails_closed_on_missing_levels():
    f = sweep_filter(today=[(25_000, 24_990, 24_995)])
    assert f.evaluate(Direction.LONG, DAY2).reason is SweepReason.SESSION_LEVEL_UNKNOWN
    assert f.evaluate(Direction.LONG, SIGNAL).reason is SweepReason.NO_SIGNAL_CANDLE

    partial = LiquiditySweepFilter(SPOT)
    for i in range(74):  # one candle short of a full previous session
        partial.on_candle(bar(DAY1 + FIVE * i, 25_000, 24_990, 24_995))
    for i in range(4):
        partial.on_candle(bar(DAY2 + FIVE * i, 25_000, 24_990, 24_995))
    assert partial.evaluate(Direction.LONG, SIGNAL).reason is (
        SweepReason.PREVIOUS_SESSION_INCOMPLETE
    )


def test_sweep_filter_ignores_other_instruments_and_timeframes():
    f = sweep_filter(today=[(25_000, 24_990, 24_995)] * 4)
    f.on_candle(bar(SIGNAL, 99_999, 1, 50_000, instrument=CE))
    f.on_candle(Candle(SPOT, "15m", SIGNAL, 1, 99_999, 1, 1))
    assert f.evaluate(Direction.LONG, SIGNAL).passed


def test_strategy_skips_a_swept_signal_before_any_chain_work():
    s = make_strategy()
    s.sweep_filter = LiquiditySweepFilter(SPOT, S01SweepConfig(check_previous_session=False))
    earlier = bar(CONFIRM_START - FIVE, 25_010, 24_990, 25_000)
    signal = bar(CONFIRM_START, 25_030, 25_000, 25_005)  # took 25,010 and closed back inside
    replay(s, [earlier, signal, chain_event(CLOSED + timedelta(seconds=5))])
    assert kinds(s) == [("CONFIRMED", None), ("ENTRY_SKIPPED", "SWEEP_SESSION_HIGH_SWEPT")]
    assert s.audit[-1].detail["level"] == 25_010


def test_strategy_passes_a_clean_signal_through_the_sweep_filter():
    s = make_strategy()
    s.sweep_filter = LiquiditySweepFilter(SPOT, S01SweepConfig(check_previous_session=False))
    replay(s, base_items() + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ])
    assert kinds(s)[-1] == ("ENTRY_FILLED", None)


# ------------------------------------------------------------- replay comparison

def test_sweep_comparison_labels_and_volume_rule_follows_recorded_data(tmp_path):
    from datetime import date

    from nifty_engine.s01_compare import SWEEP_RULES, format_results, replay_session
    from nifty_engine.storage import SQLiteAuditStore

    store = SQLiteAuditStore(tmp_path / "c.sqlite3")
    day = date(2026, 12, 1)
    base = datetime(2026, 12, 1, 3, 46, tzinfo=UTC)
    for i in range(10):
        store.record_market_event(
            MarketEvent(f"t{i}", base + timedelta(minutes=i), SPOT, {"ltp": 25000 + i})
        )
    results = [
        replay_session(store, day, lambda _d: [], use_volatility_stop=False,
                       use_sweep_filter=flag, label=SWEEP_RULES[int(flag)])
        for flag in (False, True)
    ]
    assert [r.rule for r in results] == list(SWEEP_RULES)
    assert not results[0].volume_rule
    lines = format_results(day, results, "S01 SWEEP FILTER COMPARISON")
    assert lines[0].startswith("S01 SWEEP FILTER COMPARISON | 2026-12-01")
    assert "no option volume was recorded" in lines[1]

    store.record_market_event(MarketEvent(
        "v", base + timedelta(minutes=20), CE, {"kind": "option_volume", "candles": []}
    ))
    assert replay_session(store, day, lambda _d: [], use_volatility_stop=False).volume_rule
    store.close()
