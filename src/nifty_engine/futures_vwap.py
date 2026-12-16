"""Data check: can NIFTY futures volume serve as S01's VWAP source? (Read-only.)

The NIFTY index has no traded volume, so spot VWAP cannot exist. This check
finds the nearest-expiry NIFTY index future in the F&O master, pulls its
completed 5m history from the INDstocks historical API, and reports, per
session: how many candles came back, how many carry real volume, and the
closing session VWAP next to the futures close. It also measures how long the
provider takes to publish a just-closed 5m candle. Nothing is stored and no
strategy behaviour changes; a VWAP rule still needs the user's approval.

Futures trade at a premium (basis) to spot, so a futures VWAP is only
comparable with the futures price, never with spot.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime

from nifty_engine.indicators import IST, SessionVWAP
from nifty_engine.indstocks import _normalise_instrument_expiry
from nifty_engine.models import Candle


def nearest_nifty_future(rows: list[dict[str, str]], today: date) -> dict[str, str] | None:
    """Nearest-expiry NSE NIFTY index future expiring on or after ``today``."""
    best: tuple[str, dict[str, str]] | None = None
    for row in rows:
        underlying = (
            str(row.get("UNDERLYING_SCRIP_NAME") or "").strip()
            or str(row.get("SYMBOL_NAME") or "").strip()
        )
        if (
            str(row.get("EXCH") or "").strip().upper() != "NSE"
            or str(row.get("INSTRUMENT_NAME") or "").strip().upper() != "FUTIDX"
            or underlying.upper() != "NIFTY"
            or not str(row.get("SECURITY_ID") or "").strip()
        ):
            continue
        expiry = _normalise_instrument_expiry(row.get("EXPIRY_DATE"))
        if expiry is None or expiry < today.isoformat():
            continue
        if best is None or expiry < best[0]:
            best = (expiry, row)
    return None if best is None else best[1]


@dataclass(frozen=True, slots=True)
class SessionVolumeReport:
    day: date
    candles: int
    with_volume: int
    zero_volume: int
    last_close: float
    vwap: float | None


def session_reports(candles: list[Candle]) -> list[SessionVolumeReport]:
    """Per-session volume coverage and closing VWAP; VWAP is None if any volume is missing."""
    by_day: dict[date, list[Candle]] = defaultdict(list)
    for candle in sorted(candles, key=lambda c: c.timestamp):
        by_day[candle.timestamp.astimezone(IST).date()].append(candle)
    reports = []
    for day, day_candles in sorted(by_day.items()):
        vwap = SessionVWAP()
        for candle in day_candles:
            vwap.update(candle)
        reports.append(SessionVolumeReport(
            day=day,
            candles=len(day_candles),
            with_volume=sum(1 for c in day_candles if c.volume is not None and c.volume > 0),
            zero_volume=sum(1 for c in day_candles if c.volume == 0),
            last_close=day_candles[-1].close,
            vwap=vwap.value,
        ))
    return reports


def format_reports(symbol: str, reports: list[SessionVolumeReport]) -> list[str]:
    lines = [f"FUTURES VWAP CHECK | {symbol} | 5m history from INDstocks"]
    if not reports:
        lines.append("  No completed 5m candles came back: futures volume is not usable from this API.")
        return lines
    for r in reports:
        vwap = "n/a (volume missing)" if r.vwap is None else f"{r.vwap:.2f}"
        lines.append(
            f"  {r.day.isoformat()} | candles {r.candles} | with volume {r.with_volume} | "
            f"zero volume {r.zero_volume} | close {r.last_close:g} | session VWAP {vwap}"
        )
    usable = all(r.vwap is not None and r.with_volume == r.candles for r in reports)
    lines.append(
        "  Verdict: every candle has volume; futures VWAP is computable." if usable else
        "  Verdict: some candles lack volume; futures VWAP would fail closed on those sessions."
    )
    return lines


def publish_lag_seconds(candle_end: datetime, first_seen: datetime | None) -> float | None:
    return None if first_seen is None else (first_seen - candle_end).total_seconds()


# ------------------------------------------------------------ report-only S01 use
# User decision 2026-12-16: NIFTY futures volume is the VWAP source, and VWAP is
# REPORT ONLY. It is logged for every confirmed setup and never blocks a trade.


@dataclass(frozen=True, slots=True)
class FuturesVWAPReading:
    vwap: float | None
    close: float | None
    reason: str  # "OK" or why no reading exists

    def side(self) -> str | None:
        if self.vwap is None or self.close is None:
            return None
        if self.close > self.vwap:
            return "ABOVE"
        return "BELOW" if self.close < self.vwap else "AT"


def futures_vwap_at(rows: object, signal_start: datetime) -> FuturesVWAPReading:
    """Session VWAP of the future up to and including the signal candle.

    ``rows`` are ``{"start", "high", "low", "close", "volume"}`` dicts. Fails
    closed (no reading) when the signal candle is absent or any candle of the
    session so far has unknown volume.
    """
    if not isinstance(rows, list):
        return FuturesVWAPReading(None, None, "NO_DATA")
    session = signal_start.astimezone(IST).date()
    candles = []
    for row in rows:
        try:
            start = datetime.fromisoformat(row["start"])
            if start.astimezone(IST).date() != session or start > signal_start:
                continue
            candles.append((start, float(row["high"]), float(row["low"]),
                            float(row["close"]), row.get("volume")))
        except (KeyError, TypeError, ValueError):
            return FuturesVWAPReading(None, None, "MALFORMED")
    candles.sort()
    if not candles or candles[-1][0] != signal_start:
        return FuturesVWAPReading(None, None, "SIGNAL_CANDLE_MISSING")
    total_pv = total_v = 0.0
    for _, high, low, close, volume in candles:
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or volume < 0:
            return FuturesVWAPReading(None, candles[-1][3], "VOLUME_UNKNOWN")
        total_pv += (high + low + close) / 3 * volume
        total_v += volume
    if total_v <= 0:
        return FuturesVWAPReading(None, candles[-1][3], "ZERO_VOLUME")
    return FuturesVWAPReading(total_pv / total_v, candles[-1][3], "OK")
