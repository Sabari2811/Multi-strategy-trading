# Multi-Strategy NIFTY Paper Trading Engine

## Project intent
A Windows-laptop application launched from VS Code terminal. Python backend only; no frontend. Five independent NIFTY-options strategy engines run concurrently, with isolated decision state, simulated positions, and audit logs.

## Non-negotiable safety boundary
- PAPER TRADING ONLY.
- No broker order placement, modification, or cancellation APIs.
- Market-data access may be connected later, but execution remains an internal simulator.
- Strategy engines may share read-only market data; they must not share or mutate one another's signals, positions, stops, targets, or P&L.
- A central risk guard may reject simulated entries/adjustments; it must not rewrite strategy decisions.
- Never claim that a simulated fill is a real broker fill.

## Strategy registry

### Strategy 01 — VWAP + EMA + MACD
- NIFTY options.
- 5-minute signal timeframe.
- Session VWAP, EMA(9), EMA(21), MACD(12,26,9).
- Sequential EMA/MACD cross confirmation within 3 completed candles.
- Entry only after confirmation candle closes; simulate at next available quote.
- Option-premium ATR(14) stop; multiplier deliberately unresolved and must be selected by out-of-sample backtesting.
- Target 1:3 based on entry-to-stop distance.
- Exit only by stop or target.
- One open position per strategy (initial draft).
- Strike, expiry, and premium-vs-underlying indicator calculation details require specification confirmation.

### Strategy 02 — Pure price action
- NIFTY spot 15-minute analysis; selected option premium 5-minute confirmation.
- No indicator-generated entry signals.
- Price-action library includes support/resistance, swing structure, breakouts/breakdowns, retests, chart patterns and candlestick patterns.
- Consider all enabled setup families, aligned with broader spot market trend.
- ITM option only; CE delta > +0.65; PE absolute delta > 0.65.
- Stop-loss from option-premium swing structure.
- Target/exit rule remains unresolved.
- Do not invent the swing buffer, target, or maximum holding period.

### Strategy 03 — CPR + Camarilla
- NIFTY spot 15-minute analysis; option premium 5-minute confirmation (provisional from review).
- Previous-trading-session CPR and Camarilla levels.
- CPR classifies market regime (narrow/wide); Camarilla S3/S4 support and R3/R4 resistance levels are the primary trading zones.
- Support/resistance context.
- ITM option only; CE delta > +0.65; PE absolute delta > 0.65.
- Previous-day pivot period selected.
- Entry and rejection/breakout confirmation details and stop/target rules remain unresolved.
- Do not invent CPR width thresholds. Proposed percentile methodology needs approval/backtest.

### Strategy 04 — NIFTY option selling and hedging
- Dedicated paper capital allocation: INR 300,000.
- Weekly expiry.
- Defined-risk positions only; naked short exposure prohibited.
- Proposed max planned loss per trade: INR 3,000 including all legs and estimated costs.
- Strategy families under consideration: bull put spread, bear call spread, iron condor, iron butterfly, hedged short strangle/straddle, butterfly, broken-wing butterfly, calendar, diagonal, ratio structures only when defined-risk.
- Uses Max Pain and support/resistance plus options analytics (Greeks, IV, OI, volume, liquidity).
- Dynamic risk-based adjustments; each adjustment must be recorded and revalidated for defined maximum loss.
- Adjustment confirmation preference was B: generate proposal and require a second confirmation before simulated adjustment.
- Global ITM/delta filter does not apply to every leg; hedge legs may be ATM/OTM when risk-defined.
- Aggregate open-risk ceiling, module selection thresholds, exact sizing and adjustment triggers remain unresolved.

### Strategy 05 — OTM Gamma Blast + daily late-session module
- Dedicated paper capital allocation: INR 100,000.
- OTM options; exempt from global ITM/delta filter.
- 1-minute premium timeframe.
- Module A: expiry-day Gamma Blast, every NIFTY expiry day, one trade/day.
- Module B: daily late-session NIFTY-options module, exchange-calendar schedule, one trade/day.
- Proposed max planned risk: INR 1,000 per trade.
- On expiry days, late-session module stops new entries and simulates closing its open position by 15:30 IST.
- Daily module is NOT an actual cash-market Closing Auction Session strategy; NIFTY options remain in the equity derivatives segment.
- CAS/timing information supplied by user must be independently validated against official exchange circulars before coding schedule logic.
- Entry, target, stop and signal conditions for both modules remain unresolved.
- Combined daily risk could reach INR 2,000 if both modules trade; configure an explicit shared Strategy 05 daily cap.

## Global contract selection rule
For Strategies 01–04, intended global filter is ITM only, with CE delta > +0.65 and PE absolute delta > 0.65, except Strategy 04 hedging legs may be ATM/OTM where needed for defined-risk structures. Strategy 05 Gamma Blast and OTM module are exempt. Apply delta only when reliable option Greeks are available and timestamped; otherwise skip the trade rather than infer delta.

## Architecture principles
- One read-only market-data bus/cache with timestamped source data.
- One isolated worker/context per strategy module.
- Strategy-specific state, order simulator, position ledger and P&L.
- Deterministic event processing; no look-ahead in candles/patterns.
- Simulated fills must use quote/bid-ask and configurable slippage/fees; never assume candle close is fill price.
- Persist raw source snapshots, candles, indicator/level snapshots, signals (including rejected signals), simulated orders, fills, adjustments, exits, and reasons.
- SQLite as authoritative local store; append-only JSONL raw/event archive; CSV exports for analysis.
- IST display; retain source timestamps/timezone.
- Restart recovery and idempotent event handling.
- Secrets in local .env only; never commit credentials.
- Windows-compatible setup and one terminal command to start.

## Development workflow
inspect -> specify unresolved rules -> implement -> unit tests -> integration tests -> replay/backtest -> commit -> local setup -> paper validation.
Use feature branches and pull requests for substantial changes. Keep PROJECT_HANDOFF.md current.

## Current status
Repository scaffold initialized. No live trading capability is to be implemented. Strategy rules above are partial specifications, not authorization to guess missing parameters.


## Milestone 1 — backend foundation (in progress)
Branch: `feature/backend-foundation`

Implemented:
- Python package metadata and development tooling (pytest, pytest-asyncio, Ruff).
- Immutable market/domain models and validated paper-only configuration.
- Strategy interface and isolated per-strategy worker objects.
- Parallel event fan-out using a separate bounded queue per strategy.
- Central risk gate that can reject an entry but does not mutate the strategy signal.
- Paper fill simulator using bid/ask plus configurable slippage; no broker integration.
- SQLite audit tables for signals, raw snapshots, and simulated fills.
- Safe terminal entry point that idles when no market-data adapter is configured.
- Unit tests for configuration, risk checks, simulated fills, worker isolation, and SQLite persistence.
- GitHub Actions test workflow for pushes to feature branches and PRs to main.

Not yet implemented:
- Real market-data adapter (provider selection pending).
- Strategy 01–05 signal logic.
- Full positions/SL/target lifecycle and portfolio-level risk aggregation.
- Historical replay/backtesting and reporting.
- Local machine test execution and GitHub Actions result verification.

Safety note: this milestone is infrastructure only. It is not a complete trading system and must not be used to make trading decisions.


## Milestone 2 — INDstocks read-only data adapter (initial)

Branch: `feature/indstocks-readonly-data`

Implemented:
- Read-only INDstocks REST client using documented GET endpoints only.
- NIFTY upcoming-expiry discovery through `/market/instruments/expiries`.
- NIFTY option-chain retrieval through `/market/option-chain`, including underlying LTP, CE/PE bid/ask, IV, OI, volume and Greeks when supplied by the API.
- Instrument-master CSV retrieval for the documented market sources.
- Historical OHLCV retrieval with provider interval, batch-size, and per-call time-window validation.
- Controlled option-chain polling with expiry caching and bounded retry delay for transient failures.
- Authentication failures (401/403) stop the stream instead of retrying indefinitely.
- Local `.env` configuration and a `python main.py --check-data` connection check.
- Mocked API tests; no live account token is needed to run unit tests.

Important API/data limitations:
- INDstocks documents the option-chain response without a source/exchange timestamp. The adapter records client receive time separately; that is not represented as an exchange timestamp and is not sufficient on its own for production trade freshness checks.
- The initial stream uses REST option-chain polling at a configurable interval (minimum 1 second). API documentation lists 5 data requests/second and a 100,000 data requests/day limit. Expiry discovery is cached for five minutes to reduce calls.
- WebSocket price streaming is documented and will be integrated separately after the REST schema and local account access are verified. The option-chain Greeks/OI snapshot and the WebSocket LTP feed must be timestamp-aligned before strategies can rely on them.
- Access tokens expire at 07:00 IST the following day. This version expects the user to refresh the dashboard token in local `.env`; it does not store MPIN/TOTP secrets or auto-generate tokens.
- This milestone only proves that the read-only data endpoints can be called. It does not start any strategy or simulate any trade.

Still pending:
- WebSocket quote feed and explicit stale/out-of-order data guard.
- Robust timestamp alignment and validation between option-chain snapshots, quotes and candles.
- Confirm instrument identifiers/expiry/lot size against the live NIFTY instrument master.
- Five independent strategy implementations and final unresolved entry/exit parameters.
- Per-strategy position lifecycle, SL/target handling, portfolio risk limits, restart recovery.
- Persistent raw-data archive, complete trade/event ledger, exports and three-month comparison report.
- Local Windows validation with the user's own INDstocks access token.

Safety:
- No broker order endpoint is called or implemented by this adapter.
- Keep the existing backend-foundation PR unmerged until the user has validated it and this branch's CI is green.


### Strategy isolation hardening
- Each worker receives a deep copy of every market event on both the concurrent publish path and deterministic replay path. Nested payload mutation by one strategy therefore cannot alter another strategy's snapshot or the original feed event.
- Dedicated tests verify this property for parallel queue delivery and replay.
