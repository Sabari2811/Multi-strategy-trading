"""Read-only INDstocks market-data client for NIFTY options.

This module deliberately exposes GET-only data methods. It contains no order API.
"""

import asyncio
import csv
import io
import logging
import math
import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any, Self
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from nifty_engine.market_data import MarketDataProvider
from nifty_engine.models import MarketEvent

LOGGER = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


class IndstocksError(RuntimeError):
    """A market-data request failed or returned an invalid response."""


class IndstocksAuthenticationError(IndstocksError):
    """The INDstocks access token is missing, expired, replaced, or revoked."""


def _normalise_instrument_expiry(value: str | None) -> str | None:
    """Convert supported INDstocks instrument-master expiry formats to ISO dates."""
    raw = str(value or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y %H:%M", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def filter_nifty_option_contracts(
    rows: list[dict[str, str]],
    expiry: str,
) -> list[dict[str, str]]:
    """Return validated NSE NIFTY index-option rows for one exact expiry.

    INDstocks' current F&O master leaves SYMBOL_NAME empty and supplies the
    underlying in UNDERLYING_SCRIP_NAME. Its EXPIRY_DATE is formatted as
    MM/DD/YYYY HH:MM, unlike the ISO expiry returned by the expiries endpoint.
    """
    try:
        target_expiry = datetime.strptime(expiry, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError("expiry must use YYYY-MM-DD") from exc

    selected = []
    for row in rows:
        underlying = (
            str(row.get("UNDERLYING_SCRIP_NAME") or "").strip()
            or str(row.get("SYMBOL_NAME") or "").strip()
        )
        if (
            str(row.get("EXCH") or "").strip().upper() != "NSE"
            or str(row.get("INSTRUMENT_NAME") or "").strip().upper() != "OPTIDX"
            or underlying.upper() != "NIFTY"
            or _normalise_instrument_expiry(row.get("EXPIRY_DATE")) != target_expiry
        ):
            continue
        selected.append(row)
    if not selected:
        raise IndstocksError(
            f"no NSE NIFTY OPTIDX contracts found in source=fno for expiry {expiry}"
        )
    required = ("SECURITY_ID", "TRADING_SYMBOL", "STRIKE_PRICE", "OPTION_TYPE", "LOT_UNITS", "TICK_SIZE")
    for row in selected:
        missing = [field for field in required if not str(row.get(field) or "").strip()]
        if missing:
            raise IndstocksError(
                f"NIFTY option contract row is missing required fields: {', '.join(missing)}"
            )
        if row["OPTION_TYPE"].strip().upper() not in {"CE", "PE"}:
            raise IndstocksError("NIFTY option contract has an unsupported OPTION_TYPE")
        try:
            strike = float(row["STRIKE_PRICE"])
            lot_size = int(row["LOT_UNITS"])
            tick_size = float(row["TICK_SIZE"])
        except ValueError as exc:
            raise IndstocksError("NIFTY option contract has invalid strike/lot/tick values") from exc
        if (
            not math.isfinite(strike)
            or not math.isfinite(tick_size)
            or strike <= 0
            or lot_size <= 0
            or tick_size <= 0
        ):
            raise IndstocksError("NIFTY option contract has non-positive or non-finite values")
    option_types = {row["OPTION_TYPE"].strip().upper() for row in selected}
    if option_types != {"CE", "PE"}:
        raise IndstocksError("NIFTY option master must contain both CE and PE contracts")
    return sorted(
        selected,
        key=lambda row: (float(row["STRIKE_PRICE"]), row["OPTION_TYPE"].strip().upper()),
    )


def select_nearest_nifty_option_pair(
    contracts: list[dict[str, str]],
    spot: float,
) -> tuple[dict[str, str], dict[str, str]]:
    """Select the closest strike with both CE and PE contracts from the validated master."""
    if not math.isfinite(spot) or spot <= 0:
        raise ValueError("spot must be a positive finite number")

    by_strike: dict[float, dict[str, dict[str, str]]] = {}
    for row in contracts:
        strike = float(row["STRIKE_PRICE"])
        option_type = row["OPTION_TYPE"].strip().upper()
        by_strike.setdefault(strike, {})[option_type] = row

    paired = [
        (strike, sides["CE"], sides["PE"])
        for strike, sides in by_strike.items()
        if "CE" in sides and "PE" in sides
    ]
    if not paired:
        raise IndstocksError("no common NIFTY strike has both CE and PE contracts")

    _, call, put = min(paired, key=lambda item: (abs(item[0] - spot), item[0]))
    return call, put


def nearest_listed_expiry(expiries: list[str], session_date: date) -> str:
    """Nearest listed expiry on or after ``session_date`` (ISO dates only)."""
    upcoming = []
    for raw in expiries:
        try:
            value = date.fromisoformat(str(raw))
        except ValueError as exc:
            raise IndstocksError(f"INDstocks returned a malformed expiry: {raw!r}") from exc
        if value >= session_date:
            upcoming.append(value)
    if not upcoming:
        raise IndstocksError("INDstocks returned no expiry on or after today")
    return min(upcoming).isoformat()


class IndstocksMarketDataProvider(MarketDataProvider):
    """Small read-only client for INDstocks REST market-data endpoints."""

    def __init__(
        self,
        access_token: str,
        *,
        base_url: str = "https://api.indstocks.com",
        underlying: str = "NIFTY",
        underlying_scrip: str = "40000001",
        poll_interval_seconds: float = 2.0,
        strike_count: int = 20,
        timeout_seconds: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not access_token.strip():
            raise ValueError("INDSTOCKS_ACCESS_TOKEN is required")
        if not underlying_scrip.strip():
            raise ValueError("underlying_scrip cannot be empty")
        if poll_interval_seconds < 1.0:
            raise ValueError("poll_interval_seconds must be at least 1 second")
        if not 1 <= strike_count <= 50:
            raise ValueError("strike_count must be between 1 and 50")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")

        self._token = access_token.strip()
        self._base_url = base_url.rstrip("/")
        self.underlying = underlying
        self.underlying_scrip = underlying_scrip
        self.poll_interval_seconds = poll_interval_seconds
        self.strike_count = strike_count
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            headers={"Authorization": self._token, "Accept": "application/json"},
            timeout=timeout_seconds,
        )
        self._owns_client = client is None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = await self._client.get(path, params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            detail = exc.response.text[:500]
            error_type = IndstocksAuthenticationError if status in {401, 403} else IndstocksError
            raise error_type(
                f"INDstocks GET {path} failed (HTTP {status}): {detail}"
            ) from exc
        except httpx.HTTPError as exc:
            raise IndstocksError(f"INDstocks GET {path} failed: {exc}") from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise IndstocksError(f"INDstocks GET {path} returned invalid JSON") from exc
        if not isinstance(body, dict):
            raise IndstocksError(f"INDstocks GET {path} returned an unexpected response")
        if body.get("status") == "error" or body.get("success") is False:
            detail = body.get("debug_info") or body.get("message") or body.get("error")
            raise IndstocksError(f"INDstocks GET {path} rejected the request: {detail}")
        return body

    async def get_expiries(self) -> list[str]:
        body = await self._get_json(
            "/market/instruments/expiries",
            {"underlying": self.underlying, "segment": "DERIVATIVE"},
        )
        expiries = body.get("data")
        if not isinstance(expiries, list) or not expiries:
            raise IndstocksError("INDstocks returned no upcoming NIFTY expiries")
        return [str(item) for item in expiries]

    async def get_ltp_quotes(self, scrip_codes: list[str]) -> dict[str, float]:
        """Read last traded prices via GET /market/quotes/ltp (max 1000 codes per call).

        Codes use the REST form SEGMENT_TOKEN (e.g. NIDX_40000001). Codes the
        provider could not quote are left out of the result rather than guessed.
        """
        if not scrip_codes or len(scrip_codes) > 1000:
            raise ValueError("request between 1 and 1000 scrip codes")
        body = await self._get_json("/market/quotes/ltp", {"scrip-codes": ",".join(scrip_codes)})
        data = body.get("data")
        if not isinstance(data, dict):
            raise IndstocksError("INDstocks LTP quote response has no data object")
        prices: dict[str, float] = {}
        for code, quote in data.items():
            price = quote.get("live_price") if isinstance(quote, dict) else None
            if isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
                prices[str(code)] = float(price)
        return prices

    async def get_next_expiry(self) -> str:
        return (await self.get_expiries())[0]

    async def get_option_chain(self, expiry: str) -> dict[str, Any]:
        try:
            datetime.strptime(expiry, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("expiry must use YYYY-MM-DD") from exc

        body = await self._get_json(
            "/market/option-chain",
            {
                "exchange": "NSE",
                "segment": "INDEX",
                "underlying-scrip": self.underlying_scrip,
                "expiry": expiry,
                "strike_count": self.strike_count,
            },
        )
        data = body.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("strikes"), dict):
            raise IndstocksError("INDstocks option-chain response is missing data.strikes")
        if not data["strikes"]:
            raise IndstocksError("INDstocks returned an empty option chain")
        return data

    async def get_instruments(self, source: str = "fno") -> list[dict[str, str]]:
        if source not in {"equity", "fno", "index", "mcx"}:
            raise ValueError("source must be equity, fno, index, or mcx")
        try:
            response = await self._client.get("/market/instruments", params={"source": source})
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise IndstocksError(
                f"INDstocks instrument master failed (HTTP {exc.response.status_code})"
            ) from exc
        except httpx.HTTPError as exc:
            raise IndstocksError(f"INDstocks instrument master request failed: {exc}") from exc
        try:
            return list(csv.DictReader(io.StringIO(response.text)))
        except csv.Error as exc:
            raise IndstocksError("INDstocks instrument master returned invalid CSV") from exc

    async def get_historical_candles(
        self,
        scrip_codes: list[str],
        interval: str,
        start_time_ms: int,
        end_time_ms: int,
    ) -> dict[str, Any]:
        max_ranges_ms = {
            "1minute": 7, "2minute": 7, "3minute": 7, "4minute": 7,
            "5minute": 7, "10minute": 7, "15minute": 7, "30minute": 7,
            "60minute": 15, "120minute": 15, "180minute": 15, "240minute": 15,
            "1day": 365, "1week": 365, "1month": 365,
        }
        if interval not in max_ranges_ms:
            raise ValueError(f"unsupported historical interval: {interval}")
        if end_time_ms - start_time_ms > max_ranges_ms[interval] * 86_400_000:
            raise ValueError("historical time range exceeds the provider per-call limit")
        if not 1 <= len(scrip_codes) <= 5 or len(set(scrip_codes)) != len(scrip_codes):
            raise ValueError("provide 1 to 5 unique scrip codes per historical request")
        if start_time_ms < 0 or end_time_ms <= start_time_ms:
            raise ValueError("historical time range is invalid")

        body = await self._get_json(
            f"/market/historical/{interval}",
            {
                "scrip-codes": ",".join(scrip_codes),
                "start_time": start_time_ms,
                "end_time": end_time_ms,
            },
        )
        if body.get("success") is not True or not isinstance(body.get("data"), dict):
            raise IndstocksError("INDstocks historical response is missing success/data")
        return body["data"]

    async def stream(self) -> AsyncIterator[MarketEvent]:
        """Poll the full NIFTY option chain; every worker receives the same snapshot."""
        delay = 1.0
        expiry: str | None = None
        expiries: list[str] = []
        refresh_expiry_at = 0.0
        while True:
            try:
                if expiry is None or time.monotonic() >= refresh_expiry_at:
                    expiries = await self.get_expiries()
                    expiry = nearest_listed_expiry(expiries, datetime.now(IST).date())
                    refresh_expiry_at = time.monotonic() + 300.0
                chain = await self.get_option_chain(expiry)
                received_at = datetime.now(IST)
                yield MarketEvent(
                    event_id=str(uuid4()),
                    timestamp=received_at.astimezone(UTC),
                    instrument="NIFTY",
                    payload={
                        "kind": "option_chain",
                        "provider": "INDstocks",
                        "expiries": list(expiries),
                        "received_at": received_at.isoformat(),
                        "source_timestamp": None,
                        "expiry": expiry,
                        "underlying_ltp": chain["underlying_ltp"],
                        "strikes": chain["strikes"],
                    },
                )
                delay = self.poll_interval_seconds
                await asyncio.sleep(self.poll_interval_seconds)
            except asyncio.CancelledError:
                raise
            except IndstocksAuthenticationError:
                LOGGER.exception("INDstocks authentication failed; stopping the data stream")
                raise
            except (IndstocksError, KeyError, TypeError, ValueError):
                LOGGER.exception("Market-data poll failed; no strategy event was published")
                expiry = None
                await asyncio.sleep(min(delay, 30.0))
                delay = min(max(delay * 2, 2.0), 30.0)
