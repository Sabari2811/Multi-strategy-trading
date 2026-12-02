# Strategy 04 — NIFTY Option Selling + Hedging

**Status:** Strategy family and risk envelope captured; selection/adjustment rules need finalization.  
**Instrument universe:** NIFTY options, weekly expiry.  
**Execution:** Paper simulator only.

## Confirmed capital and risk envelope
- Dedicated paper capital allocation: INR 300,000.
- Defined-risk positions only. Naked short exposure is prohibited.
- Proposed maximum planned loss per trade: INR 3,000, including all legs and estimated costs.
- Risk must be recalculated for the complete multi-leg structure after every proposed adjustment.
- Weekly expiry focus.

## Strategy families under consideration
- Bull Put Spread.
- Bear Call Spread.
- Iron Condor.
- Iron Butterfly.
- Hedged Short Strangle / Short Straddle.
- Butterfly and Broken-Wing Butterfly.
- Calendar and Diagonal spreads.
- Other ratio structures only if a verified, bounded maximum loss exists.

## Inputs and filters
- Max Pain and NIFTY support/resistance.
- Option-chain OI and change in OI.
- IV, India VIX, Greeks, volume, bid/ask spread and liquidity.
- Global ITM/Delta rule does not apply mechanically to every leg. Protective hedge legs may be ATM/OTM where required to keep the structure defined-risk.
- Missing/stale Greeks or incomplete legs => reject candidate.

## Position management
- Dynamic risk-based adjustments are intended.
- Every adjustment must be proposed with current legs, proposed legs, before/after max loss, Greeks, margin/risk estimate, and reason.
- Prior recorded preference: generate an adjustment proposal and require a second confirmation before applying the simulated adjustment. Confirm this approval workflow before implementation.
- Never perform an adjustment that creates naked/unbounded exposure or exceeds the approved risk ceiling.

## Unresolved decisions
- Which strategy families are active in v1 and the exact selection thresholds for each.
- Per-structure entry criteria, delta bands, IV/VIX thresholds, OI interpretation, liquidity/spread limits, and time windows.
- Aggregate open-risk ceiling across simultaneous positions.
- Position sizing / lot count and treatment of transaction costs/slippage.
- Adjustment triggers, permitted adjustment types, max adjustment count, and confirmation interaction.
- Stop/target/profit-taking rules, expiry-day cutoffs, and overnight holding rules.
- Whether INR 3,000 is a hard maximum loss including estimated fees under worst-case slippage; currently recorded as proposed max planned loss.
- Data source and timestamp requirements for Max Pain and Greeks.

## Implementation and validation plan
1. Approve v1 strategy families and decision table.
2. Implement payoff/max-loss calculator with exhaustive leg-sign/expiry-payoff tests.
3. Implement margin/risk estimate as conservative paper risk metadata; do not represent it as broker margin.
4. Add scenario tests for gaps, spread widening, missing legs, stale quotes, partial fills, and adjustment failure.
5. Add position manager with approval-gated adjustments and immutable before/after audit records.
6. Backtest each structure independently; include realistic bid/ask, slippage, fees and expiry payoff.
7. Validate per-trade and aggregate risk invariants before paper runtime.

## Isolation and safety
- Dedicated capital ledger, strategy state, positions, risk accounting, and logs.
- Defined-risk validation at entry and after every adjustment.
- No naked short; no unbounded-loss structure.
- No broker order APIs; multi-leg fills and adjustments are simulated only.

## Decision log
- Capital allocation INR 300,000 and proposed INR 3,000 per-trade planned-loss cap.
- Weekly expiry and defined-risk only.
- Adjustment approval preference recorded as second confirmation, pending reconfirmation.
