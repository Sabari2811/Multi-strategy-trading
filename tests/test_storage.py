import sqlite3
from datetime import UTC, datetime

import pytest

from nifty_engine.models import Candle, MarketEvent, PaperFill, Side, SignalAction, StrategySignal
from nifty_engine.storage import SQLiteAuditStore


def test_audit_store_records_signal_and_simulated_fill(tmp_path):
    store = SQLiteAuditStore(tmp_path / "audit.sqlite3")
    now = datetime.now(UTC)
    signal = StrategySignal(
        strategy_id="S1", signal_id="sig-1", timestamp=now,
        action=SignalAction.ENTER, reason="test entry", instrument="NIFTY_TEST_CE",
        side=Side.BUY, quantity=1, reference_price=100, planned_max_loss_inr=50,
        raw_data={"spot_close": 25000},
    )
    store.record_signal(signal, True, "risk_checks_passed")
    fill = PaperFill(
        fill_id="fill-1", strategy_id="S1", signal_id="sig-1", timestamp=now,
        instrument="NIFTY_TEST_CE", side=Side.BUY, quantity=1, fill_price=101,
    )
    store.record_fill(fill)
    count = store._connection.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    fill_count = store._connection.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0]
    assert count == 1
    assert fill_count == 1
    store.close()


def test_store_rejects_non_simulated_fill(tmp_path):
    store = SQLiteAuditStore(tmp_path / "audit.sqlite3")
    fill = PaperFill(
        fill_id="fill-1", strategy_id="S1", signal_id="sig-1",
        timestamp=datetime.now(UTC), instrument="NIFTY_TEST_CE",
        side=Side.BUY, quantity=1, fill_price=101, simulated=False,
    )
    try:
        with pytest.raises(ValueError, match="non-simulated"):
            store.record_fill(fill)
    finally:
        store.close()


def test_market_events_are_idempotent_and_keep_timestamp_provenance(tmp_path):
    store = SQLiteAuditStore(tmp_path / "market.sqlite3")
    event = MarketEvent(
        event_id="evt-1",
        timestamp=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        instrument="NFO:42745",
        payload={
            "provider": "INDstocks",
            "feed": "websocket",
            "mode": "ltp",
            "ltp": 224.5,
            "provider_timestamp_ms": 1_796_201_324_280,
            "received_at": "2026-12-02T04:00:00.100000+00:00",
            "source_timestamp_semantics": "provider WebSocket envelope timestamp; not asserted to be exchange trade time",
        },
    )

    assert store.record_market_event(event) is True
    assert store.record_market_event(event) is False
    row = store._connection.execute(
        """SELECT source_timestamp, source_timestamp_semantics, received_at,
        provider, feed, instrument FROM market_events WHERE event_id = ?""",
        ("evt-1",),
    ).fetchone()
    assert row is not None
    assert row[0] is not None
    assert "not asserted to be exchange trade time" in row[1]
    assert row[2] == "2026-12-02T04:00:00.100000+00:00"
    assert row[3:6] == ("INDstocks", "websocket", "NFO:42745")
    store.close()


def test_market_event_without_source_timestamp_stays_null(tmp_path):
    store = SQLiteAuditStore(tmp_path / "market.sqlite3")
    event = MarketEvent(
        event_id="evt-rest",
        timestamp=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        instrument="NIFTY",
        payload={
            "provider": "INDstocks",
            "feed": "rest_option_chain",
            "source_timestamp": None,
            "received_at": "2026-12-02T09:30:00+05:30",
        },
    )

    assert store.record_market_event(event) is True
    row = store._connection.execute(
        "SELECT source_timestamp, received_at FROM market_events WHERE event_id = ?",
        ("evt-rest",),
    ).fetchone()
    assert row == (None, "2026-12-02T09:30:00+05:30")
    store.close()


def test_candles_are_idempotent_and_load_in_chronological_order(tmp_path):
    store = SQLiteAuditStore(tmp_path / "market.sqlite3")
    first = Candle(
        instrument="NIFTY", timeframe="5m",
        timestamp=datetime(2026, 12, 2, 3, 45, tzinfo=UTC),
        open=100, high=105, low=99, close=104, volume=1000,
    )
    second = Candle(
        instrument="NIFTY", timeframe="5m",
        timestamp=datetime(2026, 12, 2, 3, 50, tzinfo=UTC),
        open=104, high=108, low=103, close=107, volume=1200,
    )

    assert store.record_candle(first) is True
    assert store.record_candle(first) is False
    assert store.record_candle(second) is True
    loaded = store.load_candles("NIFTY", "5m")
    assert loaded == [first, second]
    assert store.load_candles("NIFTY", "5m", limit=1) == [second]
    store.close()


def test_candle_load_limit_is_validated(tmp_path):
    store = SQLiteAuditStore(tmp_path / "market.sqlite3")
    with pytest.raises(ValueError, match="limit"):
        store.load_candles("NIFTY", "5m", limit=0)
    store.close()


def test_legacy_non_nullable_candle_volume_migrates_without_data_loss(tmp_path):
    database = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute(
        """CREATE TABLE candles (
            instrument TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            PRIMARY KEY (instrument, timeframe, timestamp)
        )"""
    )
    connection.execute(
        """INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        ("NIFTY", "1m", "2026-12-03T03:45:00+00:00", 100, 101, 99, 100.5, 55),
    )
    connection.commit()
    connection.close()

    store = SQLiteAuditStore(database)
    volume_info = next(
        row for row in store._connection.execute("PRAGMA table_info(candles)")
        if row[1] == "volume"
    )
    assert volume_info[3] == 0
    old = store.load_candles("NIFTY", "1m")
    assert len(old) == 1
    assert old[0].volume == 55

    unknown_volume = Candle(
        "NIFTY", "1m", datetime(2026, 12, 3, 3, 46, tzinfo=UTC),
        100, 102, 99, 101, None,
    )
    assert store.record_candle(unknown_volume)
    assert store.load_candles("NIFTY", "1m")[-1].volume is None
    store.close()
