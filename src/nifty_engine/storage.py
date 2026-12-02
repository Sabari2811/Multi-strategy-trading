"""Local SQLite audit store for signals, raw snapshots and simulated fills."""

import json
import sqlite3
from pathlib import Path
from typing import Any

from nifty_engine.models import PaperFill, StrategySignal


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
            """
        )
        self._connection.commit()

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

    def close(self) -> None:
        self._connection.close()
