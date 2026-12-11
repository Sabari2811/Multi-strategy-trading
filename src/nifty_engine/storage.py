"""Local SQLite store for market data and paper-trading audit records."""

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nifty_engine.models import Candle, MarketEvent, PaperFill, StrategySignal


class SQLiteAuditStore:
    def __init__(self, database_path: str | Path) -> None:
        path = Path(database_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._initialize()

    def _initialize(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS signals (
                signal_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                action TEXT NOT NULL,
                instrument TEXT NOT NULL,
                reason TEXT NOT NULL,
                accepted INTEGER,
                risk_reason TEXT,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_signals_strategy_time
                ON signals(strategy_id, timestamp);
            CREATE TABLE IF NOT EXISTS raw_snapshots (
                snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                instrument TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS strategy_audit (
                audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                kind TEXT NOT NULL,
                detail_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_strategy_audit_time
                ON strategy_audit(strategy_id, timestamp);
            CREATE TABLE IF NOT EXISTS paper_fills (
                fill_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                signal_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                instrument TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                fill_price REAL NOT NULL,
                simulated INTEGER NOT NULL CHECK(simulated = 1)
            );
            CREATE TABLE IF NOT EXISTS market_events (
                event_id TEXT PRIMARY KEY,
                event_timestamp TEXT NOT NULL,
                source_timestamp TEXT,
                source_timestamp_semantics TEXT,
                received_at TEXT,
                provider TEXT NOT NULL,
                feed TEXT NOT NULL,
                instrument TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_market_events_instrument_time
                ON market_events(instrument, event_timestamp);
            CREATE TABLE IF NOT EXISTS candles (
                instrument TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL,
                PRIMARY KEY (instrument, timeframe, timestamp)
            );
            CREATE INDEX IF NOT EXISTS idx_candles_time
                ON candles(timeframe, timestamp);
            CREATE TABLE IF NOT EXISTS paper_trades (
                trade_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                entry_time TEXT NOT NULL,
                is_open INTEGER NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_paper_trades_strategy
                ON paper_trades(strategy_id, entry_time);
            """
        )
        self._migrate_candle_volume_nullable()
        self._connection.commit()

    def _migrate_candle_volume_nullable(self) -> None:
        """Rebuild the legacy candles table without losing existing OHLCV rows."""
        columns = self._connection.execute("PRAGMA table_info(candles)").fetchall()
        volume_column = next((column for column in columns if column[1] == "volume"), None)
        if volume_column is None or volume_column[3] == 0:
            return

        self._connection.execute("DROP INDEX IF EXISTS idx_candles_time")
        self._connection.execute("ALTER TABLE candles RENAME TO candles_legacy")
        self._connection.execute(
            """
            CREATE TABLE candles (
                instrument TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL,
                PRIMARY KEY (instrument, timeframe, timestamp)
            )
            """
        )
        self._connection.execute(
            """
            INSERT INTO candles
            (instrument, timeframe, timestamp, open, high, low, close, volume)
            SELECT instrument, timeframe, timestamp, open, high, low, close, volume
            FROM candles_legacy
            """
        )
        self._connection.execute("DROP TABLE candles_legacy")
        self._connection.execute(
            "CREATE INDEX idx_candles_time ON candles(timeframe, timestamp)"
        )

    def record_signal(
        self, signal: StrategySignal, accepted: bool, risk_reason: str
    ) -> None:
        payload = {
            "strategy_id": signal.strategy_id,
            "signal_id": signal.signal_id,
            "timestamp": signal.timestamp.isoformat(),
            "action": signal.action.value,
            "reason": signal.reason,
            "instrument": signal.instrument,
            "side": signal.side.value if signal.side else None,
            "quantity": signal.quantity,
            "reference_price": signal.reference_price,
            "planned_max_loss_inr": signal.planned_max_loss_inr,
            "raw_data": signal.raw_data,
        }
        self._connection.execute(
            """INSERT OR IGNORE INTO signals
            (signal_id, strategy_id, timestamp, action, instrument, reason,
             accepted, risk_reason, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                signal.signal_id, signal.strategy_id, signal.timestamp.isoformat(),
                signal.action.value, signal.instrument, signal.reason, int(accepted),
                risk_reason, json.dumps(payload, default=str),
            ),
        )
        self._connection.commit()

    def record_raw_snapshot(
        self, strategy_id: str, timestamp: str, instrument: str, payload: dict[str, Any]
    ) -> None:
        self._connection.execute(
            """INSERT INTO raw_snapshots
            (strategy_id, timestamp, instrument, payload_json) VALUES (?, ?, ?, ?)""",
            (strategy_id, timestamp, instrument, json.dumps(payload, default=str)),
        )
        self._connection.commit()

    def record_fill(self, fill: PaperFill) -> None:
        if not fill.simulated:
            raise ValueError("non-simulated fills are forbidden")
        self._connection.execute(
            """INSERT OR IGNORE INTO paper_fills
            (fill_id, strategy_id, signal_id, timestamp, instrument, side,
             quantity, fill_price, simulated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (
                fill.fill_id, fill.strategy_id, fill.signal_id, fill.timestamp.isoformat(),
                fill.instrument, fill.side.value, fill.quantity, fill.fill_price,
            ),
        )
        self._connection.commit()

    def record_market_event(self, event: MarketEvent) -> bool:
        """Persist one normalized event once, retaining timestamp provenance.

        The payload is the adapter's sanitized event payload, not a claim to be
        the byte-for-byte provider frame. Source and receive timestamps remain
        separate; missing source timestamps are stored as NULL.
        """
        if event.timestamp.tzinfo is None or event.timestamp.utcoffset() is None:
            raise ValueError("market event timestamp must be timezone-aware")
        payload = event.payload
        source_timestamp = payload.get("source_timestamp")
        source_semantics = payload.get("source_timestamp_semantics")
        provider_timestamp_ms = payload.get("provider_timestamp_ms")
        if source_timestamp is None and isinstance(provider_timestamp_ms, (int, float)):
            source_timestamp = datetime.fromtimestamp(
                provider_timestamp_ms / 1000, tz=UTC
            ).isoformat()
            source_semantics = source_semantics or "provider envelope timestamp; semantics not asserted"
        received_at = payload.get("received_at")
        cursor = self._connection.execute(
            """INSERT OR IGNORE INTO market_events
            (event_id, event_timestamp, source_timestamp, source_timestamp_semantics,
             received_at, provider, feed, instrument, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event.event_id,
                event.timestamp.astimezone(UTC).isoformat(),
                str(source_timestamp) if source_timestamp is not None else None,
                str(source_semantics) if source_semantics is not None else None,
                str(received_at) if received_at is not None else None,
                str(payload.get("provider") or "unknown"),
                str(payload.get("feed") or "unknown"),
                event.instrument,
                json.dumps(payload, default=str, sort_keys=True),
            ),
        )
        self._connection.commit()
        return cursor.rowcount == 1

    def record_strategy_audit(
        self, strategy_id: str, timestamp: datetime, kind: str, detail: dict[str, Any]
    ) -> None:
        """Append one strategy decision record (setup, skip, fill, exit)."""
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("audit timestamp must be timezone-aware")
        self._connection.execute(
            "INSERT INTO strategy_audit (strategy_id, timestamp, kind, detail_json) "
            "VALUES (?, ?, ?, ?)",
            (
                strategy_id,
                timestamp.astimezone(UTC).isoformat(),
                kind,
                json.dumps(detail, sort_keys=True, default=str),
            ),
        )
        self._connection.commit()

    def load_strategy_audit(self, strategy_id: str) -> list[tuple[str, str, dict[str, Any]]]:
        rows = self._connection.execute(
            "SELECT timestamp, kind, detail_json FROM strategy_audit "
            "WHERE strategy_id = ? ORDER BY audit_id",
            (strategy_id,),
        ).fetchall()
        return [(ts, kind, json.loads(detail)) for ts, kind, detail in rows]

    def record_candle(self, candle: Candle) -> bool:
        """Persist a completed candle idempotently; existing keys are never overwritten."""
        if candle.timestamp.tzinfo is None or candle.timestamp.utcoffset() is None:
            raise ValueError("candle timestamp must be timezone-aware")
        cursor = self._connection.execute(
            """INSERT OR IGNORE INTO candles
            (instrument, timeframe, timestamp, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                candle.instrument, candle.timeframe, candle.timestamp.astimezone(UTC).isoformat(),
                candle.open, candle.high, candle.low, candle.close, candle.volume,
            ),
        )
        self._connection.commit()
        return cursor.rowcount == 1

    def load_candles(
        self, instrument: str, timeframe: str, *, limit: int = 500,
        before: datetime | None = None,
    ) -> list[Candle]:
        """Load the most recent candles (starting before ``before``) in chronological order."""
        if not instrument.strip() or not timeframe.strip():
            raise ValueError("instrument and timeframe are required")
        if limit < 1 or limit > 100_000:
            raise ValueError("limit must be between 1 and 100000")
        if before is not None and before.utcoffset() is None:
            raise ValueError("before must be timezone-aware")
        cutoff = "9999" if before is None else before.astimezone(UTC).isoformat()
        rows = self._connection.execute(
            """SELECT instrument, timeframe, timestamp, open, high, low, close, volume
            FROM candles WHERE instrument = ? AND timeframe = ? AND timestamp < ?
            ORDER BY timestamp DESC LIMIT ?""",
            (instrument, timeframe, cutoff, limit),
        ).fetchall()
        return [
            Candle(
                instrument=row[0], timeframe=row[1],
                timestamp=datetime.fromisoformat(row[2]),
                open=row[3], high=row[4], low=row[5],
                close=row[6], volume=row[7],
            )
            for row in reversed(rows)
        ]

    def iter_market_events(self, start: datetime, end: datetime) -> Iterator[MarketEvent]:
        """Stored events received in [start, end), in the order they were stored."""
        if start.utcoffset() is None or end.utcoffset() is None:
            raise ValueError("start and end must be timezone-aware")
        cursor = self._connection.execute(
            """SELECT event_id, event_timestamp, instrument, payload_json FROM market_events
            WHERE event_timestamp >= ? AND event_timestamp < ? ORDER BY rowid""",
            (start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat()),
        )
        for event_id, timestamp, instrument, payload in cursor:
            yield MarketEvent(event_id, datetime.fromisoformat(timestamp), instrument,
                              json.loads(payload))

    def prune_market_events(self, older_than: datetime) -> int:
        """Permanently delete raw ticks and chain snapshots received before ``older_than``.

        Candles, trades, signals, fills and the strategy audit log are never
        touched. Freed pages are reused by SQLite; the file does not shrink.
        """
        if older_than.tzinfo is None or older_than.utcoffset() is None:
            raise ValueError("older_than must be timezone-aware")
        cursor = self._connection.execute(
            "DELETE FROM market_events WHERE event_timestamp < ?",
            (older_than.astimezone(UTC).isoformat(),),
        )
        self._connection.commit()
        return cursor.rowcount

    def size_bytes(self) -> int:
        page_count = self._connection.execute("PRAGMA page_count").fetchone()[0]
        page_size = self._connection.execute("PRAGMA page_size").fetchone()[0]
        return int(page_count) * int(page_size)

    def save_paper_trade(
        self, strategy_id: str, trade_id: str, entry_time: datetime, is_open: bool,
        payload: dict[str, Any],
    ) -> None:
        """Insert or update one simulated trade so a restart can pick it up."""
        if entry_time.tzinfo is None or entry_time.utcoffset() is None:
            raise ValueError("trade entry_time must be timezone-aware")
        self._connection.execute(
            """INSERT INTO paper_trades (trade_id, strategy_id, entry_time, is_open, payload_json)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(trade_id) DO UPDATE SET
                is_open = excluded.is_open, payload_json = excluded.payload_json""",
            (
                trade_id, strategy_id, entry_time.astimezone(UTC).isoformat(), int(is_open),
                json.dumps(payload, sort_keys=True, default=str),
            ),
        )
        self._connection.commit()

    def load_paper_trades(self, strategy_id: str) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            "SELECT payload_json FROM paper_trades WHERE strategy_id = ? ORDER BY entry_time",
            (strategy_id,),
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def close(self) -> None:
        self._connection.close()
