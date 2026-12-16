"""NIFTY futures volume check for a possible S01 VWAP source (read-only)."""

from datetime import UTC, date, datetime, timedelta

from nifty_engine.futures_vwap import (
    format_reports,
    nearest_nifty_future,
    publish_lag_seconds,
    session_reports,
)
from nifty_engine.models import Candle


def row(kind="FUTIDX", expiry="12/29/2026 14:30", sid="1", under="NIFTY", exch="NSE"):
    return {"EXCH": exch, "INSTRUMENT_NAME": kind, "UNDERLYING_SCRIP_NAME": under,
            "EXPIRY_DATE": expiry, "SECURITY_ID": sid}


def test_picks_nearest_unexpired_nifty_index_future():
    rows = [
        row(expiry="11/24/2026 14:30", sid="old"),
        row(expiry="01/26/2027 14:30", sid="far"),
        row(sid="near"),
        row(kind="OPTIDX", sid="opt"),
        row(under="BANKNIFTY", sid="bank"),
        row(exch="BSE", sid="bse"),
    ]
    assert nearest_nifty_future(rows, date(2026, 12, 16))["SECURITY_ID"] == "near"
    assert nearest_nifty_future(rows, date(2027, 2, 1)) is None


def candle(minutes, volume, price=26000.0, day=datetime(2026, 12, 15, 3, 45, tzinfo=UTC)):
    return Candle("NFO_1", "5m", day + timedelta(minutes=minutes),
                  price, price + 10, price - 10, price, volume)


def test_reports_volume_coverage_and_session_vwap():
    reports = session_reports([candle(0, 100), candle(5, 300, price=26100)])
    assert len(reports) == 1
    r = reports[0]
    assert (r.candles, r.with_volume, r.zero_volume) == (2, 2, 0)
    assert r.vwap == 26075.0  # (26000*100 + 26100*300) / 400
    assert format_reports("NIFTY FUT", reports)[-1].endswith("futures VWAP is computable.")


def test_missing_volume_fails_closed_and_sessions_split():
    other_day = datetime(2026, 12, 16, 3, 45, tzinfo=UTC)
    reports = session_reports([candle(0, 100), candle(5, None), candle(0, 50, day=other_day)])
    assert [r.vwap for r in reports] == [None, 26000.0]
    assert "lack volume" in format_reports("X", reports)[-1]
    assert "not usable" in format_reports("X", [])[-1]


def test_publish_lag():
    end = datetime(2026, 12, 16, 4, 0, tzinfo=UTC)
    assert publish_lag_seconds(end, end + timedelta(seconds=7.5)) == 7.5
    assert publish_lag_seconds(end, None) is None
