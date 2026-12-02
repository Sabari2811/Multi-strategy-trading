# Strategy 02 — Pure Price Action

**Status:** Specification captured; implementation not started.  
**Instrument universe:** NIFTY options only.  
**Execution:** Paper simulator only.

## Confirmed specification
- NIFTY spot 15-minute chart is the market-structure context.
- Selected option premium 5-minute chart is the entry confirmation context.
- No indicator-generated entry signals.
- Enabled price-action families include:
  - Support and resistance.
  - Swing highs/lows and market structure.
  - Breakout and breakdown.
  - Retest / failed retest.
  - Chart patterns.
  - Candlestick patterns.
- Consider eligible setup families in the context of the broader NIFTY spot trend.
- Contract selection: ITM only, CE Delta > +0.65, PE absolute Delta > 0.65.
- Stop-loss is derived from option-premium swing structure.

## Unresolved decisions
- Define objective, machine-testable rules for each pattern family; avoid subjective visual labels.
- Define market-structure trend classification and conflict resolution when setups disagree.
- Define option-premium confirmation rules and whether a spot setup must be confirmed by a completed 5-minute candle.
- Define swing-point lookback/confirmation and stop buffer.
- Target, trailing stop, partial exits, maximum holding period, time-of-day filters, cooldown, and max trades/day are not finalized.
- Define expiry/strike selection among eligible ITM contracts.
- Define quantity sizing and per-trade risk allocation.
- Decide which pattern families are included in the first implementation version.

## Implementation and validation plan
1. Create a versioned price-action rule catalogue with explicit definitions and examples.
2. Implement confirmed swing points without look-ahead; a pivot is usable only after its right-side confirmation bars close.
3. Build 15-minute spot context and 5-minute option-premium confirmation from timestamp-aligned data.
4. Add setup-specific unit tests, including false breakout/retest and conflicting signals.
5. Backtest each setup family separately before combining; report sample size and out-of-sample performance.
6. Add the approved position lifecycle and quote-based paper fills.
7. Run isolated paper replay; preserve reason codes for all rejected setups.

## Isolation and safety
- Dedicated strategy state, queue, position ledger, risk budget, and logs.
- ITM/Delta filter is mandatory; missing or stale Greeks means skip.
- No entry from an unfinished candle and no look-ahead.
- No broker order APIs; paper-only simulated fills.

## Decision log
- 15-minute NIFTY spot context and 5-minute option premium confirmation recorded.
- Stop reference is option-premium swing structure.
- Target/exit rules and objective pattern definitions remain open; do not invent them.
