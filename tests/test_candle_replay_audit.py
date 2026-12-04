"""Focused replay/restart audit for the shared NSE candle pipeline."""

from datetime import UTC, datetime

from nifty_engine.candles import CandleBuilder
from nifty_engine.models import Candle, MarketEvent
from nifty_engine.storage import SQLiteAuditStore

SESSION_DATE = "2026-12-03"


def ltp(event_id: str, local_time: str, price: float) -> MarketEvent:
    timestamp = datetime.fromisoformat(f"{SESSION_DATE}T{local_time}+05:30")
    return MarketEvent(
        event_id=event_id,
        timestamp=timestamp.astimezone(UTC),
        instrument="NIFTY",
        payload={"mode": "ltp", "ltp": price},
    )


def test_replay_closes_all_timeframes_at_their_exact_session_boundaries():
    builder = CandleBuilder()
    events = [
        ltp("open", "09:15:01", 100),
        ltp("before-5m", "09:19:59", 105),
        ltp("at-5m", "09:20:00", 103),
        ltp("before-15m", "09:29:59", 110),
    ]

    emitted = [candle for event in events for candle in builder.on_event(event)]
    assert {(c.timeframe, c.timestamp) for c in emitted} == {
        ("1m", datetime(2026, 12, 3, 3, 45, tzinfo=UTC)),
        ("1m", datetime(2026, 12, 3, 3, 49, tzinfo=UTC)),
        ("1m", datetime(2026, 12, 3, 3, 50, tzinfo=UTC)),
        ("5m", datetime(2026, 12, 3, 3, 45, tzinfo=UTC)),
        ("5m", datetime(2026, 12, 3, 3, 50, tzinfo=UTC)),
    }

    five_minute = next(
        c for c in emitted
        if c.timeframe == "5m"
        and c.timestamp == datetime(2026, 12, 3, 3, 50, tzinfo=UTC)
    )
    assert (
        five_minute.open, five_minute.high, five_minute.low, five_minute.close
    ) == (103, 103, 103, 103)

    final = builder.on_event(ltp("at-15m", "09:30:00", 108))
    candle_15m = next(c for c in final if c.timeframe == "15m")
    assert candle_15m.timestamp == datetime(2026, 12, 3, 3, 45, tzinfo=UTC)
    assert (candle_15m.open, candle_15m.high, candle_15m.low, candle_15m.close) == (
        100, 110, 100, 110,
    )
    assert {
        (c.timeframe, c.timestamp) for c in final
    } == {
        ("1m", datetime(2026, 12, 3, 3, 59, tzinfo=UTC)),
        ("5m", datetime(2026, 12, 3, 3, 55, tzinfo=UTC)),
        ("15m", datetime(2026, 12, 3, 3, 45, tzinfo=UTC)),
    }
    assert (final[0].open, final[0].high, final[0].low, final[0].close) == (
        110, 110, 110, 110,
    )


def test_fresh_builder_does_not_restore_an_unfinished_bar_after_restart():
    before_restart = CandleBuilder()
    assert before_restart.on_event(ltp("before-restart", "09:15:10", 100)) == []

    after_restart = CandleBuilder()
    assert after_restart.on_event(ltp("after-restart-1", "09:16:10", 101)) == []
    completed = after_restart.on_event(ltp("after-restart-2", "09:17:00", 102))

    minute = next(c for c in completed if c.timeframe == "1m")
    assert minute.timestamp == datetime(2026, 12, 3, 3, 46, tzinfo=UTC)
    assert (minute.open, minute.high, minute.low, minute.close) == (101, 101, 101, 101)
    assert not any(c.timeframe in {"5m", "15m"} for c in completed)


def test_completed_candles_survive_sqlite_close_and_reopen(tmp_path):
    database = tmp_path / "candle-restart.sqlite3"
    candle = Candle(
        instrument="NIFTY",
        timeframe="5m",
        timestamp=datetime(2026, 12, 3, 3, 45, tzinfo=UTC),
        open=100,
        high=105,
        low=99,
        close=104,
        volume=None,
    )

    first_store = SQLiteAuditStore(database)
    assert first_store.record_candle(candle) is True
    first_store.close()

    reopened_store = SQLiteAuditStore(database)
    assert reopened_store.load_candles("NIFTY", "5m") == [candle]
    reopened_store.close()


def test_pre_open_and_post_close_ticks_do_not_start_session_bars():
    builder = CandleBuilder()
    assert builder.on_event(ltp("pre-open", "09:14:59", 99)) == []
    assert builder.on_event(ltp("post-close", "15:30:01", 101)) == []
    assert builder.close_session(datetime(2026, 12, 3).date()) == []
