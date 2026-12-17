"""Selected strike's own 5m EMA(9)/EMA(21) and MACD must agree at entry (2026-12-17)."""

from datetime import timedelta

from nifty_engine.indicators import IST
from nifty_engine.models import Candle
from nifty_engine.strategies.replay import replay
from nifty_engine.strategies.s01_option_trend import OptionTrendBook, TrendResult
from tests.test_s01_strategy import (
    CE,
    CLOSED,
    CONFIRM_START,
    SPOT,
    chain_event,
    kinds,
    make_strategy,
    merge,
    quote_event,
    spot,
)


def premium_candles(closes, last_start=CONFIRM_START, instrument=CE):
    n = len(closes)
    return [
        Candle(instrument, "5m", last_start - timedelta(minutes=5 * (n - 1 - i)),
               c, c + 2, c - 2, c)
        for i, c in enumerate(closes)
    ]


RISING = [100 + i * i / 20 for i in range(60)]  # accelerating, so MACD > signal
FALLING = [200 - i for i in range(60)]
# Long rise then a sharp pullback: EMA9 still above EMA21, MACD below its signal.
PULLBACK = [100 + 2 * i for i in range(50)] + [198, 190, 182, 176]


def book_after(closes):
    book = OptionTrendBook()
    book.track(CE)
    for c in premium_candles(closes):
        book.on_candle(c)
    return book


def test_rising_premium_agrees():
    check = book_after(RISING).check(CE, CONFIRM_START)
    assert check.passed and check.ema_fast > check.ema_slow and check.macd > check.signal


def test_falling_premium_is_against_on_ema():
    assert book_after(FALLING).check(CE, CONFIRM_START).result is TrendResult.EMA_AGAINST


def test_pullback_is_against_on_macd():
    check = book_after(PULLBACK).check(CE, CONFIRM_START)
    assert check.result is TrendResult.MACD_AGAINST and check.ema_fast > check.ema_slow


def test_fail_closed_when_not_warm_untracked_or_no_confirmation_candle():
    assert book_after(RISING[:20]).check(CE, CONFIRM_START).result is TrendResult.NOT_WARM
    assert OptionTrendBook().check(CE, CONFIRM_START).result is TrendResult.NOT_TRACKED
    later = CONFIRM_START + timedelta(minutes=5)
    assert book_after(RISING).check(CE, later).result is TrendResult.NO_CANDLE


def test_duplicate_or_older_candles_are_ignored():
    book = book_after(RISING)
    before = book.check(CE, CONFIRM_START)
    book.on_candle(premium_candles([50.0])[0])  # same start, crashed price
    assert book.check(CE, CONFIRM_START) == before


def items_with(closes):
    spots = [spot(CONFIRM_START - timedelta(minutes=5)), spot(CONFIRM_START)]
    return merge(spots, premium_candles(closes)) + [
        chain_event(CLOSED + timedelta(seconds=5)),
        quote_event(CLOSED + timedelta(seconds=8), 199, 200),
    ]


def test_strategy_enters_only_when_the_strike_chart_agrees():
    agree = make_strategy()
    agree.option_trend = OptionTrendBook()
    replay(agree, items_with(RISING))
    assert ("ENTRY_FILLED", None) in kinds(agree)
    selected = next(r.detail for r in agree.audit if r.kind == "CONTRACT_SELECTED")
    assert selected["option_ema_fast"] > selected["option_ema_slow"]

    against = make_strategy()
    against.option_trend = OptionTrendBook()
    replay(against, items_with(FALLING))
    assert ("ENTRY_SKIPPED", "OPTION_TREND_EMA_AGAINST") in kinds(against)
    assert ("ENTRY_FILLED", None) not in kinds(against)
    skip = next(r.detail for r in against.audit if r.kind == "ENTRY_SKIPPED")
    assert skip["instrument"] == CE and skip["option_ema_fast"] < skip["option_ema_slow"]


def test_warm_up_primes_the_strike_trend():
    s = make_strategy()
    s.option_trend = OptionTrendBook()
    s.warm_up(premium_candles(RISING))
    assert s.readiness()["warm_option_trend"] == 1
    assert SPOT  # spot candles never feed the option trend book


def test_ema_only_strike_check_ignores_macd():
    from nifty_engine.strategies.s01_option_trend import OptionTrendConfig

    book = OptionTrendBook(OptionTrendConfig(require_macd=False))
    book.track(CE)
    for c in premium_candles(PULLBACK):  # EMA9 > EMA21 but MACD below signal
        book.on_candle(c)
    assert book.check(CE, CONFIRM_START).passed
    short = OptionTrendBook(OptionTrendConfig(require_macd=False))
    short.track(CE)
    for c in premium_candles(RISING[:25]):  # EMA warm, MACD not yet
        short.on_candle(c)
    assert short.check(CE, CONFIRM_START).passed and short.warm_instruments == 1


# ------------------------------------------------------------- MACD booster (2026-12-17)

def booster_run(strike_closes, spot_macd):
    from nifty_engine.strategies.s01_option_trend import OptionTrendConfig

    s = make_strategy()
    s.signals.macd_state = spot_macd  # (macd line, signal) at confirmation
    s.option_trend = OptionTrendBook(OptionTrendConfig(require_macd=False))
    replay(s, items_with(strike_closes) + [
        quote_event(CLOSED + timedelta(minutes=20), 260, 261),  # target hit
    ])
    return s


def test_booster_when_spot_and_strike_macd_both_agree_and_it_never_blocks():
    from nifty_engine.strategies.s01_summary import format_summary, session_summary

    boosted = booster_run(RISING, (5.0, 1.0))
    fill = next(r.detail for r in boosted.audit if r.kind == "ENTRY_FILLED")
    assert (fill["macd_spot_agrees"], fill["macd_strike_agrees"], fill["macd_booster"]) == (
        True, True, True)
    day = CONFIRM_START.astimezone(IST).date()
    split = session_summary(boosted, day)["macd_booster"]
    assert split["boosted"] == 1 and split["boosted_wins"] == 1 and split["plain"] == 0
    assert any("MACD booster: boosted trades 1" in line
               for line in format_summary(session_summary(boosted, day)))

    against = booster_run(PULLBACK, (1.0, 5.0))  # both MACDs against: still trades
    fill = next(r.detail for r in against.audit if r.kind == "ENTRY_FILLED")
    assert (fill["macd_spot_agrees"], fill["macd_strike_agrees"], fill["macd_booster"]) == (
        False, False, False)
    assert session_summary(against, day)["macd_booster"]["plain"] == 1
