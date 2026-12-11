"""Strategy 01 contract selection: nearest weekly expiry, ITM, |Delta| > 0.62.

Given a confirmed S01 setup and one option-chain snapshot taken after the
confirmation candle closed, pick at most one contract:

* Expiry: the nearest listed expiry on or after the session date (user
  decision, 2026-12-10). On an expiry day this is that day's expiry.
* Side: LONG buys a CE, SHORT buys a PE.
* Eligible: in the money against the snapshot's own underlying price
  (CE strike < spot, PE strike > spot) and Delta strictly beyond the
  threshold (CE Delta > 0.62, PE Delta < -0.62).
* Choice among eligible strikes: |Delta| closest to the threshold, i.e. the
  least deep eligible ITM strike. Ties go to the strike nearer the spot.

Fail closed: a missing, non-finite or out-of-range Delta or price excludes
that strike; a snapshot from before the candle closed, or older than the
configured limit, or without an underlying price, selects nothing. Nothing is
inferred. The parsed fields follow the INDstocks option-chain documentation;
confirm them once against a sanitized live sample.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from math import isfinite
from typing import Any

from nifty_engine.indicators import IST
from nifty_engine.models import OptionType
from nifty_engine.strategies.s01 import Direction


class SelectionReason(StrEnum):
    SELECTED = "SELECTED"
    NO_EXPIRY = "NO_EXPIRY"
    SNAPSHOT_BEFORE_SIGNAL = "SNAPSHOT_BEFORE_SIGNAL"
    SNAPSHOT_STALE = "SNAPSHOT_STALE"
    SNAPSHOT_EXPIRY_MISMATCH = "SNAPSHOT_EXPIRY_MISMATCH"
    NO_UNDERLYING_PRICE = "NO_UNDERLYING_PRICE"
    NO_ELIGIBLE_STRIKE = "NO_ELIGIBLE_STRIKE"


@dataclass(frozen=True, slots=True)
class OptionQuote:
    strike: float
    option_type: OptionType
    delta: float | None
    last_price: float | None
    oi: float | None = None
    security_id: str | None = None
    bid: float | None = None
    ask: float | None = None


@dataclass(frozen=True, slots=True)
class ChainSnapshot:
    expiry: date
    underlying_price: float | None
    received_at: datetime
    quotes: tuple[OptionQuote, ...]


@dataclass(frozen=True, slots=True)
class ContractChoice:
    expiry: date
    strike: float
    option_type: OptionType
    delta: float
    last_price: float
    security_id: str | None
    underlying_price: float
    snapshot_received_at: datetime


@dataclass(frozen=True, slots=True)
class SelectionResult:
    reason: SelectionReason
    choice: ContractChoice | None = None
    excluded_strikes: int = 0


@dataclass(frozen=True, slots=True)
class S01ContractConfig:
    delta_threshold: float
    max_snapshot_age: timedelta

    def __post_init__(self) -> None:
        if not isfinite(self.delta_threshold) or not 0 < self.delta_threshold < 1:
            raise ValueError("delta_threshold must be between 0 and 1")
        if self.max_snapshot_age <= timedelta(0):
            raise ValueError("max_snapshot_age must be positive")


def nearest_expiry(expiries: list[str], session_date: date) -> date | None:
    """Nearest listed expiry on or after ``session_date``; malformed entries fail."""
    parsed = []
    for raw in expiries:
        try:
            parsed.append(date.fromisoformat(str(raw)))
        except ValueError as exc:
            raise ValueError(f"expiry must use YYYY-MM-DD, got {raw!r}") from exc
    upcoming = [value for value in parsed if value >= session_date]
    return min(upcoming) if upcoming else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) else None


def parse_chain(data: dict[str, Any], received_at: datetime) -> ChainSnapshot:
    """Normalize an option-chain body (``expiry``, ``underlying_ltp``, ``strikes``).

    Leg fields follow the INDstocks option-chain documentation: ``security_id``,
    ``last_price``, ``oi``, ``top_bid_price``, ``top_ask_price`` and
    ``greeks.delta``. The response has no timestamp, so ``received_at`` (local
    receive time) is the snapshot time. Nothing missing is filled in.
    """
    if received_at.tzinfo is None or received_at.utcoffset() is None:
        raise ValueError("received_at must be timezone-aware")
    expiry = date.fromisoformat(str(data.get("expiry")))
    strikes = data.get("strikes")
    if not isinstance(strikes, dict):
        raise TypeError("option chain is missing strikes")
    quotes = []
    for raw_strike, sides in strikes.items():
        try:
            strike = _number(float(raw_strike))
        except (TypeError, ValueError):
            strike = None
        if strike is None or strike <= 0 or not isinstance(sides, dict):
            continue
        for key, option_type in (("ce", OptionType.CE), ("pe", OptionType.PE)):
            side = sides.get(key)
            if not isinstance(side, dict):
                continue
            greeks = side.get("greeks")
            delta = _number(greeks.get("delta")) if isinstance(greeks, dict) else None
            oi = _number(side.get("oi"))
            if oi is not None and oi < 0:
                oi = None
            security_id = str(side.get("security_id") or "").strip() or None
            if security_id is not None and (":" in security_id or "_" in security_id):
                security_id = None
            bid = _number(side.get("top_bid_price"))
            ask = _number(side.get("top_ask_price"))
            if bid is None or ask is None or bid <= 0 or ask < bid:
                bid = ask = None  # a missing, zero or crossed book is no quote
            quotes.append(
                OptionQuote(
                    strike, option_type, delta, _number(side.get("last_price")), oi,
                    security_id, bid, ask,
                )
            )
    return ChainSnapshot(
        expiry=expiry,
        underlying_price=_number(data.get("underlying_ltp")),
        received_at=received_at,
        quotes=tuple(quotes),
    )


def _eligible(quote: OptionQuote, option_type: OptionType, spot: float, threshold: float) -> bool:
    if quote.option_type is not option_type:
        return False
    if quote.delta is None or quote.last_price is None or quote.last_price <= 0:
        return False
    if option_type is OptionType.CE:
        return quote.strike < spot and threshold < quote.delta <= 1
    return quote.strike > spot and -1 <= quote.delta < -threshold


def select_contract(
    config: S01ContractConfig,
    direction: Direction,
    confirmation_closed_at: datetime,
    expiries: list[str],
    snapshot: ChainSnapshot,
) -> SelectionResult:
    session_date = confirmation_closed_at.astimezone(IST).date()
    expiry = nearest_expiry(expiries, session_date)
    if expiry is None:
        return SelectionResult(SelectionReason.NO_EXPIRY)
    if snapshot.received_at < confirmation_closed_at:
        return SelectionResult(SelectionReason.SNAPSHOT_BEFORE_SIGNAL)
    if snapshot.received_at - confirmation_closed_at > config.max_snapshot_age:
        return SelectionResult(SelectionReason.SNAPSHOT_STALE)
    if snapshot.expiry != expiry:
        return SelectionResult(SelectionReason.SNAPSHOT_EXPIRY_MISMATCH)
    spot = snapshot.underlying_price
    if spot is None or spot <= 0:
        return SelectionResult(SelectionReason.NO_UNDERLYING_PRICE)

    option_type = OptionType.CE if direction is Direction.LONG else OptionType.PE
    side_quotes = [q for q in snapshot.quotes if q.option_type is option_type]
    eligible = [q for q in side_quotes if _eligible(q, option_type, spot, config.delta_threshold)]
    excluded = len(side_quotes) - len(eligible)
    if not eligible:
        return SelectionResult(SelectionReason.NO_ELIGIBLE_STRIKE, excluded_strikes=excluded)

    best = min(
        eligible,
        key=lambda q: (abs(q.delta) - config.delta_threshold, abs(q.strike - spot), q.strike),
    )
    choice = ContractChoice(
        expiry=expiry,
        strike=best.strike,
        option_type=option_type,
        delta=best.delta,
        last_price=best.last_price,
        security_id=best.security_id,
        underlying_price=spot,
        snapshot_received_at=snapshot.received_at,
    )
    return SelectionResult(SelectionReason.SELECTED, choice, excluded)
