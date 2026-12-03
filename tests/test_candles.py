from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from nifty_engine.candles import CandleBuildError, CandleBuilder
from nifty_engine.models import MarketEvent

IST = ZoneInfo("Asia/Kolkata")


def event(event_id, local_time, price, instrument="NIFTY"):
    return MarketEvent(
        event_id=event_id,
        timestamp=datetime.fromisoformat(f"2026-12-03T{local_time}:00+05:30").astimezone(UTC),
        instrument=instrument,
        payload={"mode": "ltp", "ltp": price},
    )


def test_builds_1m_5m_and_15m_from_session_anchored_ltp_events():
    builder = CandleBuilder()
    assert builder.on_event(event("e1", "09:15:01", 100)) == []
    assert builder.on_event(event("e2", "09:15:30", 105)) == []

    completed = builder.on_event(event("e3", "09:16:00", 102))
    minute = next(candle for candle in completed if candle.timeframe == "1m")
    assert minute.timestamp == datetime(2026, 12, 3, 3, 45, tzinfo=UTC)
    assert (minute.open, minute.high, minute.low, minute.close) == (100, 105, 100, 105)
    assert minute.volume is None

    builder.on_event(event("e4", "09:19:59", 110))
    completed = builder.on_event(event("e5", "09:20:00", 108))
    five_minute = next(candle for candle in completed if candle.timeframe == "5m")
    assert five_minute.timestamp == datetime(2026, 12, 3, 3, 45, tzinfo=UTC)
    assert (five_minute.open, five_minute.high, five_minute.low, five_minute.close) == (
        100, 110, 100, 110,
    )


def test_does_not_create_empty_intervals_and_finalizes_only_observed_bars():
    builder = CandleBuilder()
    builder.on_event(event("e1", "09:15:01", 100))
    completed = builder.on_event(event("e2", "09:25:01", 105))

    five_minute_starts = {
        candle.timestamp for candle in completed if candle.timeframe == "5m"
    }
    assert five_minute_starts == {datetime(2026, 12, 3, 3, 45, tzinfo=UTC)}
    assert not any(
        candle.timestamp == datetime(2026, 12, 3, 3, 50, tzinfo=UTC)
        for candle in completed
    )


def test_close_session_finalizes_last_observed_candles():
    builder = CandleBuilder()
    builder.on_event(event("e1", "15:29:59", 200))
    completed = builder.close_session(datetime(2026, 12, 3).date())

    assert {candle.timeframe for candle in completed} == {"1m", "5m", "15m"}
    assert all(candle.volume is None for candle in completed)
    assert builder.close_session(datetime(2026, 12, 3).date()) == []


def test_out_of_session_tick_closes_expired_bar_but_does_not_start_another():
    builder = CandleBuilder()
    builder.on_event(event("e1", "15:29:59", 200))
    completed = builder.on_event(event("e2", "15:30:01", 201))

    assert {candle.timeframe for candle in completed} == {"1m", "5m", "15m"}
    assert builder.close_session(datetime(2026, 12, 3).date()) == []


def test_rejects_duplicate_or_out_of_order_tick_timestamps():
    builder = CandleBuilder()
    builder.on_event(event("e1", "09:15:10", 100))
    with pytest.raises(CandleBuildError, match="duplicate or out-of-order"):
        builder.on_event(event("e2", "09:15:10", 101))
    with pytest.raises(CandleBuildError, match="duplicate or out-of-order"):
        builder.on_event(event("e3", "09:15:09", 99))


@pytest.mark.parametrize("price", [0, -1, float("nan"), float("inf")])
def test_rejects_invalid_ltp_values(price):
    builder = CandleBuilder()
    with pytest.raises(CandleBuildError, match="price"):
        builder.on_event(event("bad", "09:15:00", price))


def test_ignores_non_ltp_events():
    builder = CandleBuilder()
    non_ltp = MarketEvent(
        "snapshot",
        datetime(2026, 12, 3, 3, 45, tzinfo=UTC),
        "NIFTY",
        {"mode": "quote"},
    )
    assert builder.on_event(non_ltp) == []


def test_replay_into_fresh_builder_reproduces_same_completed_candles():
    events = [
        event("e1", "09:15:01", 100),
        event("e2", "09:16:01", 101),
        event("e3", "09:20:01", 102),
    ]
    first = CandleBuilder()
    second = CandleBuilder()

    first_result = [c for item in events for c in first.on_event(item)]
    second_result = [c for item in events for c in second.on_event(item)]
    assert first_result == second_result
