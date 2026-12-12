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

- Option-chain snapshot may be at most 30 seconds old after the confirmation candle closes.
- Stop: 1.5 x ATR(14) of the option premium below entry, fixed for v1. The user wants the multiplier to adapt to market conditions later; a regime rule must be proposed, backtested and approved before it replaces the fixed value.
- Target: 3 x the stop distance above entry.
- Forced end-of-day exit at 15:10 IST; no entries at or after 15:10.
- Fees: INR 20 per order (entry and exit each).
- Earliest entry: 09:30 IST.
- Cooldown: 5 minutes after an exit before a new entry.
- Paper capital: INR 2,00,000. Maximum planned loss per trade: INR 4,000 (2%), counting the stop distance on 2 lots plus entry and exit fees; a setup over the cap is skipped.
- Reward-to-risk must stay between 1:2 and 1:3; the regime filter picks it per trade.
- Entry filter (approved 2026-12-10), all three must agree:
  - Regime: ADX(14) on spot 15m. Below 20 no trade; 20 to 25 trade at 1:2; 25 or more trade at 1:3.
  - Direction: LONG needs spot 15m close above a rising EMA(21); SHORT needs close below a falling EMA(21).
  - OI: within ATM +/- 5 strikes, LONG needs put OI added since the session baseline to exceed call OI added and PCR (OI) >= 1.0; SHORT needs call OI added to exceed put OI added and PCR <= 1.0.
- Approved values live in `nifty_engine.strategies.s01_config`.

## Implemented conservative handling (setup detection, `nifty_engine.strategies.s01`)
- No setup or confirmation until EMA(21) and MACD(12,26,9) are warm (34 completed 5m candles). Indicators carry across sessions.
- A pending setup is cancelled at a new IST session.
- A missing 5m interval inside a session cancels a pending setup, and crosses on the candle after the gap are not acted on.
- Duplicate or older spot candles are rejected.
- Filter: uses the newest spot 15m candle ending at or before the confirmation close, no more than 15 minutes old. The OI baseline is the first chain snapshot of the session received by 09:20 IST; without it the OI gate fails all day. All 11 strikes need CE and PE OI in both snapshots.

## Contract selection and unresolved decisions
- Global intended contract filter for Strategies 01–04 is ITM with Delta > 0.65; S01 uses 0.62 per the user decision above.
- VWAP is calculated on NIFTY spot, but its exact role as a filter/gate (e.g. required price relationship) is still unresolved; do not invent a VWAP entry condition.
- The option-chain Greeks schema and timestamp meaning must be confirmed from a sanitized live sample.
- Select ATR stop multiplier only through documented out-of-sample testing; no multiplier is approved yet. ATR(14) is computed on selected option premium 5-minute candles.
- Chain fields follow the INDstocks option-chain documentation (`security_id`, `oi`, `top_bid_price`, `top_ask_price`, `greeks.delta`); confirm once against a sanitized live run.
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

## Paper position conventions (`nifty_engine.strategies.s01_position`)
- Entry buys at the ask of the first quote after the confirmation candle closed, plus configured slippage. No ask means no entry.
- Live exits use the executable (bid) price: a stop fills at the observed price, so a gap fills worse than the stop; a target fills at the target level, never better.
- Replay: if one candle touches both stop and target, the stop wins; a gap below the stop fills at the candle open; the candle holding the entry can trigger the stop but not the target.
- A trade counts toward the 3-per-day limit once its entry fills. Restart recovery of an open position is not implemented yet.

## Worker and replay (`strategies.s01_strategy`, `strategies.replay`)
- `S01Strategy` runs inside the existing isolated `StrategyWorker`: spot 5m candles drive setups; option 5m candles feed ATR; an `option_chain` event selects the contract; a `quote` event fills the entry and, in quote mode, drives exits.
- The chain snapshot and entry quote must both arrive within 30 seconds of the confirmation close, or the entry is skipped and logged.
- Every setup, skip (with reason), contract choice, fill and exit is written to an in-memory audit list; persisting it to SQLite is still to do.
- `replay` delivers candles at their interval end and events at their timestamp, rejects out-of-order input, and uses the live worker path. Same input gives the same audit log.
- Historical backtests are limited to the signal level until historical Greeks and quotes are available.

## Live paper run (`python main.py --paper-s01`)
- Merges the option-chain poller (every `INDSTOCKS_POLL_INTERVAL_SECONDS`, default 2 s) with the LTP WebSocket for NIFTY spot and every leg in the first chain snapshot (`INDSTOCKS_STRIKE_COUNT`, default 20 strikes each side).
- Entry fills at the selected leg's `top_ask_price` in the first chain snapshot after the confirmation close that has a valid book (within 30 s); exits use the held leg's `top_bid_price` from each later snapshot.
- At start, completed historical candles are backfilled into SQLite (spot 5m and 15m, plus 5m for every subscribed option leg, 7 days back) from the INDstocks historical API, then all stored completed candles warm up MACD, ADX/EMA and option ATR; setups seen during warm-up are discarded.
- The NIFTY index scrip code for historical candles is not documented. The first live run (2026-12-11) showed `NSE_40000001` returns nothing. The runner now tries `NIDX_40000001`, `NIDX_26000`, `NSE_40000001`, `NSE_26000` one at a time and accepts a code only if its latest completed 15m close is within 1% of the option chain's `underlying_ltp`. If none match, spot backfill is skipped (spot warms from live candles) and each attempt is printed. `NIFTY_HISTORICAL_SCRIP` replaces the candidate list with one code, still price-checked.
- A status line prints about once a minute: ticks, chain snapshots, whether setups and the filter are warm, warm option ATR count, position state.
- Every S01 decision is saved to the SQLite `strategy_audit` table and printed. Simulated fills only.
- Storage note: every chain snapshot is persisted as a raw market event; at a 2 s poll this is roughly 300 MB a day. A 5 s poll cuts it to about 120 MB.
- Slippage uses the existing paper default of 5 bps on top of the ask; no S01-specific value has been decided.

## Restart recovery and proposed market-based stop (2026-12-11)
- Simulated trades are saved in `paper_trades`. A restart restores today's open trade, the cooldown and the daily count. An open trade from an earlier day is printed as UNRESOLVED and is not restored.
- The approved stop is still a fixed 1.5x option ATR(14). The proposed volatility rule is in `strategies/s01_stop.py`: spot 15m ATR(14) is compared with its 125-candle median. A ratio below 0.8 gives 1.25x, 0.8 to 1.2 gives 1.5x and above 1.2 gives 2.0x, still within the Rs 4,000 cap. It is off unless adopted.
- Compare on recorded sessions: `python main.py --compare-s01-stops 2026-12-12` or a range `2026-12-12:2026-12-19`. Only days with a `--paper-s01` run have data.

## Volume confirmation and liquidity-sweep filter (2026-12-12)

- Volume (`strategies.s01_volume`): selected option's signal 5m candle volume >= 1.5x the average of its previous 20 completed 5m candles. Volume comes from the INDstocks historical candles only (live LTP candles have none), fetched for the selected contract right after selection. Skip reasons: `VOLUME_LOW`, `VOLUME_UNKNOWN`, `VOLUME_HISTORY_SHORT`, `NO_VOLUME_IN_TIME`.
- Liquidity sweep (`strategies.s01_sweep`): skip when the spot signal candle took out the previous session's or today's high (LONG) or low (SHORT) and closed back inside. Checked right after confirmation, before the chain. Skip reasons start with `SWEEP_`. Toggle: `S01_SWEEP_FILTER=on|off`. Compare: `python main.py --compare-s01-sweep DATE[:DATE]`.
- Entry order: EMA cross -> MACD confirm on a later candle -> sweep filter -> ADX/15m EMA21/OI+PCR filter -> contract (delta) -> ATR -> volume -> quote -> position guards.
