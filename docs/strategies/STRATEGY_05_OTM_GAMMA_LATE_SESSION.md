# Strategy 05 — OTM Gamma Blast + Late-Session Module

**Status:** Two modules identified; exact signal and exit rules not finalized.  
**Instrument universe:** NIFTY OTM options.  
**Execution:** Paper simulator only.

## Confirmed capital and risk envelope
- Dedicated paper capital allocation: INR 100,000.
- Proposed maximum planned risk: INR 1,000 per trade.
- OTM options; exempt from the global ITM/Delta filter used by Strategies 01–04.
- 1-minute option-premium timeframe recorded for this strategy.
- One trade per day per module is the proposed operating limit.
- On expiry days, the late-session module must stop opening new positions and simulate closing any open position by 15:30 IST.
- Combined daily risk can reach INR 2,000 if both modules take one INR 1,000-risk trade; an explicit shared Strategy 05 daily cap is still required.

## Module A — Expiry-day Gamma Blast
- Runs on NIFTY expiry days.
- OTM CE/PE candidates.
- Monitor Gamma, Delta, premium momentum, IV, volume, OI and NIFTY spot direction.
- Maximum one trade per expiry day.
- Do not infer unavailable Greeks; missing/stale Greeks or quote data => skip.

## Module B — Daily late-session NIFTY options
- Separate daily late-session module.
- Use official exchange trading calendar and verified schedule.
- Maximum one trade per day.
- This is NOT an actual cash-market Closing Auction Session (CAS) strategy. NIFTY options are in the equity derivatives segment; do not describe this module as trading the cash-market auction.
- Any user-provided schedule change must be checked against the official exchange circular before coding.

## Unresolved decisions
- Exact expiry-day definition and holiday-shifted expiry calendar.
- Gamma/Delta thresholds, OTM distance, premium momentum and volume/OI conditions.
- Module A entry/stop/target/trailing rules and expiry-day cutoff for new entries.
- Module B exact start/end time, signal logic, entry/stop/target, and forced-exit time.
- Confirm whether the one-trade/day rule counts rejected entries or only simulated fills.
- Shared daily risk cap when both modules are eligible.
- Lot sizing, spread/slippage limits, fees, and handling of partial/illiquid quotes.
- Official source and process for maintaining the exchange calendar.

## Implementation and validation plan
1. Verify expiry schedule and special-session rules from official exchange sources.
2. Approve each module's parameter table and shared risk cap.
3. Implement OTM contract selector with explicit distance/liquidity rules.
4. Implement separate state machines for Module A and Module B with independent counters and positions.
5. Test expiry/non-expiry days, shifted holidays, 15:30 forced close, duplicate events and restarts.
6. Backtest modules separately and jointly; report correlated losses and combined daily drawdown.
7. Start paper-only observation with no live order path.

## Isolation and safety
- Separate sub-ledgers for Module A and Module B, plus a shared daily risk ceiling.
- OTM exemption is explicit; do not accidentally apply the ITM filter.
- Stale data, missing Greeks, or missing exchange-calendar certainty => no entry.
- Paper-only; no broker order APIs.

## Decision log
- Capital allocation INR 100,000; proposed INR 1,000 max planned risk per trade.
- Expiry Gamma Blast plus daily late-session module.
- Expiry-day late-session forced simulated exit by 15:30 IST.
- CAS is only a timing reference from prior discussion, not an actual index-options auction strategy.
- Combined risk cap and exact entry/exit rules remain open.
