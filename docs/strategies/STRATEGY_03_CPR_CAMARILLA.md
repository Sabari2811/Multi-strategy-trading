# Strategy 03 — CPR + Camarilla

**Status:** Specification captured; implementation not started.  
**Instrument universe:** NIFTY options only.  
**Execution:** Paper simulator only.

## Confirmed specification
- CPR and Camarilla levels are derived from the previous trading session.
- NIFTY spot 15-minute analysis.
- Option premium 5-minute confirmation is provisional and requires final confirmation.
- CPR width classifies the session context as narrow or wide.
- Camarilla S3/S4 and R3/R4 are the primary support/resistance trading zones.
- Include broader support/resistance context.
- Intended contract filter: ITM only; CE Delta > +0.65, PE absolute Delta > 0.65.
- Previous trading session is the selected pivot calculation period.

## Unresolved decisions
- Define CPR width formula and narrow/wide threshold. Percentile-based classification was proposed but is not approved.
- Define treatment of holidays, shortened sessions, special sessions, and missing prior-session data.
- Define exact touch/rejection/breakout confirmation and whether a level is invalidated after a close through it.
- Confirm whether the 5-minute option-premium confirmation is mandatory.
- Define entry timing, stop placement, target, trailing/partial exit, max holding period, time filters, and max trades/day.
- Define expiry/strike selection and quantity sizing.
- Define how conflicting CPR regime and Camarilla signals are resolved.

## Implementation and validation plan
1. Finalize formulas and trading-session calendar rules.
2. Unit-test pivot calculations against hand-calculated known OHLC fixtures.
3. Add boundary tests for narrow/wide CPR threshold and holiday gaps.
4. Implement level interaction state machine using completed candles only.
5. Backtest alternative CPR width thresholds and rejection definitions out of sample.
6. Implement the approved paper position lifecycle and quote-based fills.
7. Review performance by CPR regime, setup type, weekday, and expiry proximity.

## Isolation and safety
- Dedicated strategy state, queue, position ledger, risk budget, and logs.
- Missing prior-session data or stale Greeks/quotes => no entry.
- Never infer missing Delta; mandatory ITM/Delta filter.
- No broker order APIs; paper-only simulated fills.

## Decision log
- Previous trading session is the pivot period.
- CPR regime: narrow/wide; Camarilla S3/S4 and R3/R4 are primary zones.
- Percentile threshold and exact entry/exit rules remain unresolved.
