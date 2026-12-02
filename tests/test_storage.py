from datetime import datetime, timezone

from nifty_engine.models import PaperFill, Side, SignalAction, StrategySignal
from nifty_engine.storage import SQLiteAuditStore


def test_audit_store_records_signal_and_simulated_fill(tmp_path):
    store = SQLiteAuditStore(tmp_path / "audit.sqlite3")
    now = datetime.now(timezone.utc)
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
        timestamp=datetime.now(timezone.utc), instrument="NIFTY_TEST_CE",
        side=Side.BUY, quantity=1, fill_price=101, simulated=False,
    )
    try:
        store.record_fill(fill)
    except ValueError as exc:
        assert "non-simulated" in str(exc)
    else:
        raise AssertionError("non-simulated fill should be rejected")
    finally:
        store.close()
