# Strategy 01 — VWAP + EMA + MACD

**Status:** Specification captured; implementation not started.  
**Instrument universe:** NIFTY options only.  
**Execution:** Paper simulator only.

## Confirmed specification
- Signal timeframe: 5-minute candles.
- Indicators: session VWAP, EMA(9), EMA(21), MACD(12, 26, 9).
- EMA and MACD cross events must confirm sequentially within a maximum window of 3 completed candles.
- Evaluate only after the confirmation candle has closed. Paper entry uses the next eligible quote, never the signal candle close.
- Stop: ATR(14) calculated on the option premium.
- Target: 1:3 reward-to-risk measured from entry to initial stop.
- Exit: initial stop or target only, unless a later approved change is recorded.
- Initial position limit: one open position for this strategy.

## Contract selection and unresolved decisions
- Global intended contract filter for Strategies 01–04: ITM only; CE Delta > +0.65, PE absolute Delta > 0.65.
- Confirm whether VWAP/EMA/MACD are calculated on NIFTY spot, option premium, or a split model. Do not assume.
- Confirm expiry selection and strike selection within the eligible ITM/Delta set.
- Select ATR stop multiplier only through documented out-of-sample testing; no multiplier is approved yet.
- Define signal direction, exact EMA/MACD event ordering, crossover reset/expiry semantics, and treatment of repeated crosses.
- Define quantity sizing, max trades/day, time-of-day restrictions, cooldown, and end-of-day forced exit.
- Verify data fields and candle construction before coding.

## Implementation and validation plan
1. Finalize the indicator source and exact crossover state machine.
2. Build completed 5-minute candles from validated feed/history with no look-ahead.
3. Unit-test indicator values against independently calculated fixtures.
4. Unit-test all cross-order permutations and the 3-candle confirmation boundary.
5. Backtest ATR multipliers and contract-selection choices on chronological train/test periods.
6. Add isolated paper position lifecycle, quote-based fills, fees/slippage, stop/target, and reason-coded exits.
7. Run replay and compare against baseline; only then enable in the paper runtime.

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
