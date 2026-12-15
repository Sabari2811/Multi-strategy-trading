"""S01 entry volume confirmation on the selected option contract.

Rule approved by the user (2026-12-12): the selected ITM option's own 5m
candle for the signal (confirmation) interval must have traded volume of at
least ``multiplier`` (1.5) times the average volume of its previous
``lookback`` (20) completed 5m candles. Otherwise the entry is skipped and the
reason is logged.

Data source: live candles are built from LTP ticks and carry no volume, so
volume comes only from the INDstocks historical 5m candles (field ``v``),
either backfilled at start-up or fetched for the selected contract right after
a setup confirms. Nothing is estimated or filled in.

Fail-closed rules:

* The signal candle not yet known -> WAITING (the caller fetches it and skips
  the entry when its deadline passes).
* The signal candle or any of the previous ``lookback`` candles has unknown
  volume -> UNKNOWN.
* Fewer than ``lookback`` completed candles before the signal candle ->
  HISTORY_SHORT.
* Average volume of zero -> HISTORY_SHORT (no baseline to compare with).

"Previous 20 completed candles" means the 20 candles the provider returned
before the signal candle, in time order. Intervals in which the option did not
trade have no candle and are not counted as zero volume; earlier sessions are
included when today has fewer than 20.
"""

from bisect import insort
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from math import isfinite

from nifty_engine.models import Candle


class VolumeStatus(StrEnum):
    PASSED = "PASSED"
    LOW = "LOW"
    WAITING = "WAITING"
    UNKNOWN = "UNKNOWN"
    HISTORY_SHORT = "HISTORY_SHORT"


@dataclass(frozen=True, slots=True)
class S01VolumeConfig:
    multiplier: float = 1.5
    lookback: int = 20

    def __post_init__(self) -> None:
        if not (isfinite(self.multiplier) and self.multiplier > 0):
            raise ValueError("volume multiplier must be a positive number")
        if self.lookback < 1:
            raise ValueError("volume lookback must be at least 1 candle")


@dataclass(frozen=True, slots=True)
class VolumeCheck:
    status: VolumeStatus
    signal_volume: float | None = None
    average_volume: float | None = None
    required_volume: float | None = None
    history: int = 0

    @property
    def passed(self) -> bool:
        return self.status is VolumeStatus.PASSED

    def detail(self) -> dict[str, float | int | None]:
        return {
            "signal_volume": self.signal_volume,
            "average_volume": self.average_volume,
            "required_volume": self.required_volume,
            "history_candles": self.history,
        }


class OptionVolumeBook:
    """Known 5m volume per option instrument, keyed by candle start (UTC)."""

    def __init__(self, config: S01VolumeConfig, timeframe: str = "5m") -> None:
        self.config = config
        self.timeframe = timeframe
        self._volume: dict[str, dict[datetime, float | None]] = {}
        self._starts: dict[str, list[datetime]] = {}

    def on_candle(self, candle: Candle) -> None:
        """Record a candle's volume if it is known; never overwrite a known value.

        Live LTP candles (volume ``None``) are ignored here so they cannot hide
        a volume that the historical source supplied for the same interval.
        """
        if candle.timeframe != self.timeframe or candle.volume is None:
            return
        if self._volume.get(candle.instrument, {}).get(candle.timestamp) is not None:
            return
        self._set(candle.instrument, candle.timestamp, candle.volume)

    def record_history(self, instrument: str, start: datetime, volume: float | None) -> None:
        """Record one candle from the historical source; it is authoritative,
        including an explicitly missing volume."""
        if volume is not None and not (isfinite(volume) and volume >= 0):
            volume = None
        self._set(instrument, start, volume)

    def _set(self, instrument: str, start: datetime, volume: float | None) -> None:
        volumes = self._volume.setdefault(instrument, {})
        if start not in volumes:
            insort(self._starts.setdefault(instrument, []), start)
        volumes[start] = volume

    def check(self, instrument: str, signal_start: datetime) -> VolumeCheck:
        volumes = self._volume.get(instrument, {})
        if signal_start not in volumes:
            return VolumeCheck(VolumeStatus.WAITING)
        signal_volume = volumes[signal_start]
        starts = self._starts[instrument]
        earlier = [s for s in starts if s < signal_start][-self.config.lookback:]
        history = [volumes[s] for s in earlier]
        if signal_volume is None or any(v is None for v in history):
            return VolumeCheck(
                VolumeStatus.UNKNOWN, signal_volume, history=len(history)
            )
        if len(history) < self.config.lookback:
            return VolumeCheck(VolumeStatus.HISTORY_SHORT, signal_volume, history=len(history))
        average = sum(v for v in history if v is not None) / len(history)
        if average <= 0:
            return VolumeCheck(
                VolumeStatus.HISTORY_SHORT, signal_volume, average, history=len(history)
            )
        required = self.config.multiplier * average
        status = VolumeStatus.PASSED if signal_volume >= required else VolumeStatus.LOW
        return VolumeCheck(status, signal_volume, average, required, len(history))
