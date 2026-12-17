"""S01 restart recovery: trades persist and today's state is rebuilt."""

from datetime import date, timedelta

import pytest

from nifty_engine.storage import SQLiteAuditStore
from nifty_engine.strategies.s01_position import (
    EntryRejection,
    ExitReason,
    PositionState,
    trade_from_dict,
    trade_to_dict,
)
from tests.test_s01_position import CLOSED, enter, position, quote

TODAY = date(2026, 12, 3)


def test_trade_round_trips_through_storage(tmp_path):
    pos = position()
    open_trade = enter(pos)
    store = SQLiteAuditStore(tmp_path / "t.sqlite3")
    store.save_paper_trade("S01", open_trade.trade_id, open_trade.entry_time, True,
                           trade_to_dict(open_trade))
    closed = pos.on_exit_price(CLOSED + timedelta(minutes=5), 180.0)
    store.save_paper_trade("S01", closed.trade_id, closed.entry_time, False, trade_to_dict(closed))
    rows = store.load_paper_trades("S01")
    assert len(rows) == 1  # updated in place, not duplicated
    assert trade_from_dict(rows[0]) == closed
    assert store.load_paper_trades("S02") == []
    store.close()


@pytest.mark.parametrize(
    "bad",
    [{"entry_time": "2026-12-03T10:00:00"},  # naive time
     {"entry_price": -1},
     {"exit_price": 100.0}],  # exit price without exit time
)
def test_unreadable_stored_trades_are_rejected(bad):
    data = trade_to_dict(enter(position()))
    data.update(bad)
    with pytest.raises(ValueError):
        trade_from_dict(data)


def test_restore_rebuilds_open_trade_counts_and_cooldown():
    old = position(cooldown=timedelta(minutes=5))
    first = enter(old)
    first_closed = old.on_exit_price(CLOSED + timedelta(minutes=1), 180.0)
    second = enter(old, closed=CLOSED + timedelta(minutes=10))
    assert first.trade_id != second.trade_id

    fresh = position(cooldown=timedelta(minutes=5), max_trades_per_day=2)
    report = fresh.restore([first_closed, second], TODAY)
    assert report.open_trade == second and report.closed_today == 1 and not report.unresolved
    assert fresh.state is PositionState.OPEN
    # Exits continue against the restored levels.
    closed = fresh.on_exit_price(CLOSED + timedelta(minutes=20), second.target + 1)
    assert closed.exit_reason is ExitReason.TARGET
    # Daily limit (2) counts the restored trades.
    later = CLOSED + timedelta(minutes=40)
    assert enter(fresh, closed=later, q=quote(base=later)) is EntryRejection.DAILY_LIMIT


def test_restore_keeps_cooldown_from_a_restored_exit():
    old = position()
    enter(old)
    closed = old.on_exit_price(CLOSED + timedelta(minutes=1), 180.0)
    fresh = position(cooldown=timedelta(minutes=5))
    fresh.restore([closed], TODAY)
    soon = CLOSED + timedelta(minutes=3)
    assert enter(fresh, closed=soon, q=quote(base=soon)) is EntryRejection.COOLDOWN


def test_open_trade_from_an_earlier_day_is_unresolved_not_restored():
    old = position()
    stale = enter(old)
    report = position().restore([stale], TODAY + timedelta(days=1))
    assert report.open_trade is None and report.unresolved == [stale]


def test_restore_refuses_two_open_trades_or_a_used_position():
    a = enter(position())
    b = enter(position(), closed=CLOSED + timedelta(minutes=10))
    with pytest.raises(ValueError):
        position().restore([a, b], TODAY)
    used = position()
    enter(used)
    with pytest.raises(ValueError):
        used.restore([], TODAY)


def test_paper_runner_restores_saved_trade_and_saves_new_ones(tmp_path):
    from nifty_engine.paper_s01 import build_s01, restore_position

    store = SQLiteAuditStore(tmp_path / "r.sqlite3")
    saved = enter(position())
    store.save_paper_trade("S01", saved.trade_id, saved.entry_time, True, trade_to_dict(saved))
    strategy = build_s01(lambda _d: [], lambda _r: None, 0.0)
    lines = []
    restore_position(strategy, store, TODAY, ["NFO:1"], lines.append)
    assert lines[0].startswith(f"RESTORED | open {saved.trade_id}")
    assert "not in the current chain" in lines[1]
    closed = strategy.position.on_exit_price(CLOSED + timedelta(minutes=5), 150.0)
    strategy._record_exit(closed)
    assert trade_from_dict(store.load_paper_trades("S01")[0]).exit_reason is ExitReason.STOP
    store.close()


def test_retention_prunes_only_old_raw_events(tmp_path):
    from datetime import UTC, datetime

    from nifty_engine.models import Candle, MarketEvent
    from nifty_engine.paper_s01 import apply_retention

    store = SQLiteAuditStore(tmp_path / "s.sqlite3")
    now = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)
    old, new = now - timedelta(days=31), now - timedelta(days=1)
    for i, when in enumerate((old, new)):
        store.record_market_event(MarketEvent(f"e{i}", when, "NIFTY", {"provider": "x"}))
    store.record_candle(Candle("NIDX:40000001", "5m", old, 1, 1, 1, 1, None))
    lines = []
    apply_retention(store, None, now, lines.append)
    assert lines[-1].startswith("STORAGE | keeping all raw events")
    apply_retention(store, 30, now, lines.append)
    assert lines[-1].startswith("STORAGE | removed 1 raw events older than 30 days")
    assert len(store.load_candles("NIDX:40000001", "5m")) == 1  # candles kept
    with pytest.raises(ValueError):
        apply_retention(store, 0, now, lines.append)
    store.close()


def test_session_summary_counts_trades_skips_and_prints_once_after_1515(tmp_path):
    import asyncio
    from datetime import UTC, datetime

    from nifty_engine.models import MarketEvent
    from nifty_engine.paper_s01 import StatusProvider, build_s01
    from nifty_engine.strategies.s01_strategy import AuditRecord
    from nifty_engine.strategies.s01_summary import format_summary, session_summary

    strategy = build_s01(lambda _d: [], lambda _r: None, 0.0)
    pos = strategy.position
    win = enter(pos)
    pos.on_exit_price(CLOSED + timedelta(minutes=5), win.target + 1)
    later = CLOSED + timedelta(minutes=30)
    enter(pos, closed=later, q=quote(base=later))
    pos.on_exit_price(later + timedelta(minutes=5), 150.0)
    strategy.audit.extend([
        AuditRecord(CLOSED, "CONFIRMED", {}),
        AuditRecord(CLOSED, "ENTRY_FILLED", {}),
        AuditRecord(later, "ENTRY_SKIPPED", {"reason": "FILTER_ADX_LOW"}),
        AuditRecord(later, "ENTRY_SKIPPED", {"reason": "FILTER_ADX_LOW"}),
    ])
    summary = session_summary(strategy, TODAY)
    assert (summary["trades_closed"], summary["wins"], summary["losses"]) == (2, 1, 1)
    assert summary["win_rate_pct"] == 50.0 and summary["skips"] == {"FILTER_ADX_LOW": 2}
    assert summary["exits"] == {"TARGET": 1, "STOP": 1}
    text = format_summary(summary)
    assert "win rate 50%" in text[0] and "FILTER_ADX_LOW 2" in text[2]
    assert session_summary(strategy, TODAY + timedelta(days=1))["win_rate_pct"] is None

    class Source:
        async def stream(self):
            for minute in (0, 1, 2):  # 15:15, 15:16, 15:17 IST
                yield MarketEvent(str(minute), datetime(2026, 12, 3, 9, 45 + minute, tzinfo=UTC),
                                  "NFO:1", {"mode": "ltp"})

    lines, saved = [], []
    provider = StatusProvider(Source(), strategy, lines.append, 1e9, on_summary=saved.append)

    async def drain():
        return [e async for e in provider.stream()]

    asyncio.run(drain())
    assert sum(line.startswith("S01 SESSION SUMMARY 2026-12-03") for line in lines) == 1
    assert len(saved) == 1 and saved[0]["partial"] is False


def test_restart_seeds_the_rolling_oi_lookback_from_recorded_chains(tmp_path):
    from datetime import UTC, datetime

    from nifty_engine.models import MarketEvent
    from nifty_engine.paper_s01 import build_s01, seed_oi_history

    def chain(i, when):
        strikes = {
            str(k): {"ce": {"last_price": 100, "oi": 1_000}, "pe": {"last_price": 100, "oi": 1_000}}
            for k in range(24_500, 25_550, 50)
        }
        return MarketEvent(f"c{i}", when, "NIFTY-CHAIN", {
            "kind": "option_chain", "expiries": ["2026-12-08"],
            "data": {"expiry": "2026-12-08", "underlying_ltp": 25_000, "strikes": strikes},
        })

    store = SQLiteAuditStore(tmp_path / "s.sqlite3")
    now = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)  # 11:30 IST
    times = [now - timedelta(minutes=m) for m in (50, 33, 31, 20, 1)]
    for i, when in enumerate(times):
        store.record_market_event(chain(i, when))
    store.record_market_event(MarketEvent("tick", now - timedelta(minutes=2), "NIDX:40000001",
                                          {"mode": "ltp", "ltp": 25_000}))
    strategy = build_s01(lambda _d: [], lambda _r: None, 0.0)
    assert seed_oi_history(strategy, store, now) == 4  # the 50-minute-old one is out of range
    assert strategy.entry_filter._oi_baseline(now) is not None  # 31 minutes ago
    store.close()
