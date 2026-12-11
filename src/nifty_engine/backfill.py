"""Backfill completed historical candles from INDstocks into SQLite (read-only).

Response format, per the INDstocks historical-data docs: ``data[<scrip code>]
["candles"]`` is a list of ``{"ts", "o", "h", "l", "c", "v"}`` objects; ``ts``
is the candle's open time in Unix epoch seconds, buckets are aligned to
09:15 IST, and each call covers at most 7 days for intraday intervals with
at most 5 scrip codes.

Fail-closed rules:

* Only candles whose interval has fully ended (``ts + interval <= now``) are
  stored; a possibly still-forming candle is never written.
* Candles outside the 09:15-15:30 IST session, off the 09:15 bucket grid, or
  with inconsistent OHLC are skipped and counted, never repaired.
* Stored candles are never overwritten (``INSERT OR IGNORE``), so a candle the
  live builder already completed wins over the backfilled one.
* A scrip code missing from the response, or a failed request, is reported
  and skipped; it does not stop the run.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import Any, Protocol

from nifty_engine.candles import IST, SESSION_CLOSE, SESSION_OPEN
from nifty_engine.models import Candle
from nifty_engine.storage import SQLiteAuditStore

INTERVALS = {"5m": ("5minute", 5), "15m": ("15minute", 15)}
MAX_CODES_PER_CALL = 5


class HistoricalSource(Protocol):
    async def get_historical_candles(
        self, scrip_codes: list[str], interval: str, start_time_ms: int, end_time_ms: int
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class BackfillTarget:
    scrip_code: str  # REST code, e.g. NFO_42745
    instrument: str  # engine token, e.g. NFO:42745
    timeframe: str  # "5m" or "15m"


@dataclass(slots=True)
class BackfillReport:
    stored: dict[tuple[str, str], int] = field(default_factory=dict)
    skipped: int = 0
    missing: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)


def parse_candles(
    rows: Any, instrument: str, timeframe: str, now: datetime
) -> tuple[list[Candle], int]:
    """Validate provider candle objects; return completed candles and a skip count."""
    minutes = INTERVALS[timeframe][1]
    candles: list[Candle] = []
    skipped = 0
    if not isinstance(rows, list):
        return [], 0
    for row in rows:
        try:
            ts = row["ts"]
            if isinstance(ts, bool) or not isinstance(ts, (int, float)):
                raise TypeError("ts")
            start = datetime.fromtimestamp(int(ts), tz=UTC)
            local = start.astimezone(IST)
            session_open = datetime.combine(local.date(), SESSION_OPEN, tzinfo=IST)
            offset = (local - session_open).total_seconds()
            if offset < 0 or offset % (minutes * 60) or local.time() >= SESSION_CLOSE:
                raise ValueError("off-session or off-grid")
            if start + timedelta(minutes=minutes) > now:
                raise ValueError("not complete")
            prices = [row[key] for key in ("o", "h", "l", "c")]
            if any(isinstance(p, bool) or not isinstance(p, (int, float)) for p in prices):
                raise TypeError("price")
            volume = row.get("v")
            if not _non_negative_number(volume):
                volume = None
            candles.append(
                Candle(
                    instrument=instrument, timeframe=timeframe, timestamp=start,
                    open=float(prices[0]), high=float(prices[1]),
                    low=float(prices[2]), close=float(prices[3]),
                    volume=None if volume is None else float(volume),
                )
            )
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            skipped += 1
    return candles, skipped


async def backfill_candles(
    source: HistoricalSource,
    store: SQLiteAuditStore,
    targets: Sequence[BackfillTarget],
    *,
    now: datetime,
    lookback: timedelta = timedelta(days=7),
    pause_seconds: float = 0.25,
) -> BackfillReport:
    """Fetch and store completed candles for every target; never raises on data gaps."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if lookback > timedelta(days=7) or lookback <= timedelta(0):
        raise ValueError("lookback must be within the provider's 7-day intraday window")
    report = BackfillReport()
    end_ms = int(now.timestamp() * 1000)
    start_ms = int((now - lookback).timestamp() * 1000)

    by_timeframe: dict[str, list[BackfillTarget]] = {}
    for target in targets:
        if target.timeframe not in INTERVALS:
            raise ValueError(f"unsupported backfill timeframe {target.timeframe}")
        by_timeframe.setdefault(target.timeframe, []).append(target)

    first = True
    for timeframe, group in by_timeframe.items():
        interval = INTERVALS[timeframe][0]
        for i in range(0, len(group), MAX_CODES_PER_CALL):
            batch = group[i:i + MAX_CODES_PER_CALL]
            codes = [t.scrip_code for t in batch]
            if not first:
                await asyncio.sleep(pause_seconds)  # stay well under 5 requests/second
            first = False
            try:
                data = await source.get_historical_candles(codes, interval, start_ms, end_ms)
            except (RuntimeError, ValueError) as exc:
                report.failed_requests.append(f"{interval} {','.join(codes)}: {exc}")
                continue
            for target in batch:
                entry = data.get(target.scrip_code) if isinstance(data, dict) else None
                if not isinstance(entry, dict):
                    report.missing.append(f"{target.scrip_code} {interval}")
                    continue
                candles, skipped = parse_candles(
                    entry.get("candles"), target.instrument, timeframe, now
                )
                report.skipped += skipped
                written = sum(store.record_candle(candle) for candle in candles)
                report.stored[(target.instrument, timeframe)] = written
    return report


def _non_negative_number(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(value)
        and value >= 0
    )


# INDstocks does not document which REST scrip code serves NIFTY 50 index
# candles. These are tried in order, one request each (an unknown prefix could
# fail a whole batch). A code is only accepted when its latest completed 15m
# close is close to the option chain's own underlying price, so a code that
# returns some other instrument's candles is never used.
SPOT_HISTORY_CANDIDATES = ("NIDX_40000001", "NIDX_26000", "NSE_40000001", "NSE_26000")
SPOT_MATCH_TOLERANCE = 0.01


@dataclass(slots=True)
class SpotCodeResolution:
    code: str | None
    attempts: list[str] = field(default_factory=list)  # "<code>: <outcome>" per try


async def resolve_spot_history_code(
    source: HistoricalSource,
    candidates: Sequence[str],
    spot_price: float,
    *,
    now: datetime,
    lookback: timedelta = timedelta(days=7),
    tolerance: float = SPOT_MATCH_TOLERANCE,
    pause_seconds: float = 0.25,
) -> SpotCodeResolution:
    """Pick the first candidate whose latest completed 15m close matches ``spot_price``."""
    if not (isfinite(spot_price) and spot_price > 0):
        return SpotCodeResolution(None, ["no valid underlying price to check against"])
    resolution = SpotCodeResolution(None)
    end_ms = int(now.timestamp() * 1000)
    start_ms = int((now - lookback).timestamp() * 1000)
    for index, code in enumerate(dict.fromkeys(c.strip() for c in candidates if c.strip())):
        if index:
            await asyncio.sleep(pause_seconds)
        try:
            data = await source.get_historical_candles([code], "15minute", start_ms, end_ms)
        except (RuntimeError, ValueError) as exc:
            resolution.attempts.append(f"{code}: request failed ({exc})")
            continue
        entry = data.get(code) if isinstance(data, dict) else None
        candles, _ = parse_candles(
            entry.get("candles") if isinstance(entry, dict) else None, code, "15m", now
        )
        if not candles:
            resolution.attempts.append(f"{code}: no candles")
            continue
        last = max(candles, key=lambda c: c.timestamp).close
        gap = abs(last - spot_price) / spot_price
        if gap > tolerance:
            resolution.attempts.append(
                f"{code}: last close {last:g} does not match spot {spot_price:g}"
            )
            continue
        resolution.attempts.append(f"{code}: last close {last:g} matches spot {spot_price:g}")
        resolution.code = code
        return resolution
    return resolution
