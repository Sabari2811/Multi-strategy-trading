# Strategy 01 — VWAP + EMA + MACD

**Status:** Specification captured; shared prerequisites (candle delivery, indicators) in progress.  
**Instrument universe:** NIFTY options only.  
**Execution:** Paper simulator only.

## Confirmed specification
- Signal timeframe: 5-minute candles.
- NIFTY spot 5-minute indicators: session VWAP, EMA(9), EMA(21), MACD(12, 26, 9).
- Selected option premium 5-minute indicator: ATR(14) for stop-distance research.
- Confirmed bullish sequence: EMA(9) crosses above EMA(21) first; MACD line then crosses above its signal line within the next 3 completed NIFTY spot 5-minute candles.
- Confirmed bearish sequence: EMA(9) crosses below EMA(21) first; MACD line then crosses below its signal line within the next 3 completed NIFTY spot 5-minute candles.
- If MACD does not confirm within that three-candle window, expire the pending setup.
- Evaluate only after the confirmation candle has closed. Paper entry uses the next eligible quote, never the signal candle close.
- Stop: ATR(14) calculated on the option premium.
- Target: 1:3 reward-to-risk measured from entry to initial stop.
- Exit: initial stop or target only, unless a later approved change is recorded.
- Initial position limit: one open position for this strategy.

## User decisions (2026-12-10)
- Contract filter for S01: ITM only with CE Delta > +0.62 and PE absolute Delta > 0.62. This S01-specific threshold replaces the 0.65 global value for S01 only.
- Quantity: 2 lots per trade.
- Maximum 3 trades per day.
- One position at a time: no new S01 entry until the open S01 position has closed.
- An opposite EMA cross while a setup is pending cancels it and starts a new setup in the new direction; the three-candle window restarts.
- A MACD cross on the same candle as the EMA cross does not confirm. Only the first same-direction MACD cross within the window confirms; a MACD cross against the setup is ignored.
- VWAP is not part of the v1 signal, because the NIFTY index has no traded volume.
- Expiry: the nearest weekly expiry on or after the session date (on an expiry day, that day's expiry).
- Contract: ITM only with Delta > 0.62. Among eligible strikes, the one whose |Delta| is closest to 0.62 (least deep ITM) is chosen; ties go to the strike nearer spot. This tie-breaking default was chosen by Claude and can be changed.

## Implemented conservative handling (setup detection, `nifty_engine.strategies.s01`)
- No setup or confirmation until EMA(21) and MACD(12,26,9) are warm (34 completed 5m candles). Indicators carry across sessions.
- A pending setup is cancelled at a new IST session.
- A missing 5m interval inside a session cancels a pending setup, and crosses on the candle after the gap are not acted on.
- Duplicate or older spot candles are rejected.

## Contract selection and unresolved decisions
- Global intended contract filter for Strategies 01–04 is ITM with Delta > 0.65; S01 uses 0.62 per the user decision above.
- VWAP is calculated on NIFTY spot, but its exact role as a filter/gate (e.g. required price relationship) is still unresolved; do not invent a VWAP entry condition.
- Maximum option-chain snapshot age after the confirmation candle closes (`max_snapshot_age`) has no approved value yet; tests use 30 seconds.
- The option-chain Greeks schema and timestamp meaning must be confirmed from a sanitized live sample.
- Select ATR stop multiplier only through documented out-of-sample testing; no multiplier is approved yet. ATR(14) is computed on selected option premium 5-minute candles.
- Define time-of-day restrictions, cooldown, and end-of-day forced exit.
- VWAP data gap: the NIFTY index has no traded volume and LTP candles store volume as NULL, so spot session VWAP cannot be computed. The VWAP source (for example NIFTY futures volume) must be decided and verified from a real sample; until then the VWAP indicator reports not-ready.
- Verify data fields and candle construction before coding.

## Implementation and validation plan
1. Implement and independently test NIFTY spot VWAP/EMA/MACD and option-premium ATR calculations; VWAP's entry role remains disabled until specified.
2. Implement the approved EMA-first/MACD-within-three-completed-candles state machine with explicit reset/repeated-cross tests.
3. Build completed 5-minute candles from validated feed/history with no look-ahead.
4. Unit-test indicator values against independently calculated fixtures.
5. Unit-test all cross-order permutations and the 3-candle confirmation boundary.
6. Backtest ATR multipliers and contract-selection choices on chronological train/test periods.
7. Add isolated paper position lifecycle, quote-based fills, fees/slippage, stop/target, and reason-coded exits.
8. Run replay and compare against baseline; only then enable in the paper runtime.

## Isolation and safety
- Dedicated state, queue, position ledger, risk budget, and logs.
- Shared market data is read-only; strategy cannot modify shared events.
- Missing or stale candles/Greeks/quotes => no entry.
- No broker order API; all fills are simulated.
- Record every candidate, rejection, entry, adjustment (if later allowed), and exit with input snapshot IDs.

## Decision log
- 5-minute signal timeframe and VWAP/EMA/MACD periods recorded from prior strategy review.
- Confirmation window fixed at 3 completed candles.
- ATR multiplier and indicator input source remain intentionally unresolved; do not silently fill them.
