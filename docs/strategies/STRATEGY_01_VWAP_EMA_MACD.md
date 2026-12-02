# Strategy 01 — VWAP + EMA + MACD

**Status:** Specification captured; implementation not started.  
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

## Contract selection and unresolved decisions
- Global intended contract filter for Strategies 01–04: ITM only; CE Delta > +0.65, PE absolute Delta > 0.65.
- VWAP is calculated on NIFTY spot, but its exact role as a filter/gate (e.g. required price relationship) is still unresolved; do not invent a VWAP entry condition.
- Confirm expiry selection and strike selection within the eligible ITM/Delta set.
- Select ATR stop multiplier only through documented out-of-sample testing; no multiplier is approved yet. ATR(14) is computed on selected option premium 5-minute candles.
- Define crossover reset semantics for an opposite EMA cross during a pending setup, repeated MACD crosses, and duplicate candle delivery.
- Define quantity sizing, max trades/day, time-of-day restrictions, cooldown, and end-of-day forced exit.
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
