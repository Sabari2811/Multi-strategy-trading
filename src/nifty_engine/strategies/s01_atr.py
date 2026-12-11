"""Option-premium ATR(14) tracking for S01 candidate contracts (step 5).

S01 places its stop with ATR(14) on the selected option's own 5-minute premium
candles. The contract is only known when a setup confirms, so ATR must already
be warm for every contract S01 might pick. ``OptionATRBook`` keeps one ATR per
option instrument from the completed candles the worker receives, and answers
only when that ATR is warm and includes the confirmation candle's interval.

Which instruments the live feed subscribes to (the candidate strike band) is
runtime wiring for a later step. ``option_instrument`` maps a selected
contract to its feed token and lot size using the validated instrument master
rows from ``indstocks.filter_nifty_option_contracts``.
"""

from dataclasses import dataclass
from datetime import datetime

from nifty_engine.indicators import ATR
from nifty_engine.models import Candle, OptionType


class ATRUnavailable(LookupError):
    """ATR is missing, not warm, or does not cover the required interval."""


@dataclass(frozen=True, slots=True)
class OptionInstrument:
    token: str
    lot_size: int


def option_instrument(
    contracts: list[dict[str, str]], strike: float, option_type: OptionType
) -> OptionInstrument:
    """Find the feed token (``NFO:<SECURITY_ID>``) and lot size for one contract.

    ``contracts`` must already be filtered to one expiry. No match, or more
    than one, fails closed.
    """
    matches = [
        row for row in contracts
        if float(row["STRIKE_PRICE"]) == strike
        and row["OPTION_TYPE"].strip().upper() == option_type.value
    ]
    if len(matches) != 1:
        raise LookupError(
            f"expected exactly one {option_type.value} contract at strike {strike}, "
            f"found {len(matches)}"
        )
    row = matches[0]
    return OptionInstrument(
        token=f"NFO:{row['SECURITY_ID'].strip()}",
        lot_size=int(row["LOT_UNITS"]),
    )


class OptionATRBook:
    def __init__(self, period: int = 14, timeframe: str = "5m") -> None:
        self.period = period
        self.timeframe = timeframe
        self._atr: dict[str, ATR] = {}
        self._last_start: dict[str, datetime] = {}

    @property
    def warm_instruments(self) -> int:
        return sum(1 for atr in self._atr.values() if atr.ready)

    def track(self, instrument: str) -> None:
        if not instrument.startswith("NFO:"):
            raise ValueError("only NFO option instruments are tracked")
        self._atr.setdefault(instrument, ATR(self.period))

    def on_candle(self, candle: Candle) -> None:
        if candle.timeframe != self.timeframe:
            return
        atr = self._atr.get(candle.instrument)
        if atr is None:
            return
        atr.update(candle)
        self._last_start[candle.instrument] = candle.timestamp

    def atr_for(self, instrument: str, confirmation_start: datetime) -> float:
        """ATR including the confirmation candle's interval, or fail closed.

        The option must have its own completed candle for the same 5-minute
        interval as the spot confirmation candle; an option with no trade in
        that interval is treated as unavailable rather than carried forward.
        """
        atr = self._atr.get(instrument)
        if atr is None:
            raise ATRUnavailable(f"{instrument} is not tracked")
        if atr.value is None:
            raise ATRUnavailable(f"{instrument} ATR({self.period}) is not warm")
        if self._last_start.get(instrument) != confirmation_start:
            raise ATRUnavailable(f"{instrument} has no candle for the confirmation interval")
        return atr.value
