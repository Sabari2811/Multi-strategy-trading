# Multi-Strategy NIFTY Paper Trading Engine — Master Handoff

**Last updated:** 2026-12-03  
**Repository:** https://github.com/Sabari2811/Multi-strategy-trading  
**Active development branch:** `feature/shared-candle-engine`  
**Runtime:** Windows + VS Code + PowerShell, Python local virtual environment  
**Mode:** PAPER ONLY — permanently no live broker execution

> This is the source of truth for continuation chats. Read this file first, then the five strategy handoffs under `docs/strategies/`, then the decision log. Update these documents whenever a decision, implementation, test, issue, or milestone changes.

## 1. Project goal and user requirements

Build a local-first Python application that runs five independent NIFTY-options strategies in parallel from one terminal. There is no frontend requirement.

Non-negotiable requirements:
- Paper trading only. Do not implement broker order placement, modification, cancellation, or live execution.
- Do not copy code from the user's other repositories (QuantNifty, TechGeek, or any other project). This repository is standalone.
- Five strategies/modules must have independent state, queues, risk budgets, positions, trade counters, logs and P&L. One strategy must not mutate or influence another strategy's signals/positions.
- Strategies may consume a shared read-only market-data feed. A central risk guard may reject a proposed action but must not rewrite a strategy's signal.
- Keep the implementation simple, direct, readable, fail-safe and testable. Avoid unnecessary layers and abstraction.
- Run locally on the user's Windows laptop using VS Code terminal; no frontend.
- Use INDstocks/INDmoney read-only market data. API token remains in the user's local `.env`; never ask for it in chat or commit it.
- Accumulate at least three months of paper-trading evidence before evaluating any next step. Compare strategies individually and jointly.
- Never claim a paper fill is a broker fill. Never claim the system is fail-proof; it must fail closed when data or risk checks are uncertain.

## 2. Current repository and Git state

Repository: `Sabari2811/Multi-strategy-trading`

- PR #1 — backend foundation: **merged** into `main`.
- PR #2 — INDstocks read-only adapter and data diagnostics: **merged** into `main`; merge commit `2bd93c8`.
- PR #3 — persisted market runtime integration: **merged** into `main`; merge commit `9d41d9c`.
- PR #4 — bounded runtime lifecycle and atomic fan-out: **merged** into `main`; merge commit `33721ac8a9138223ee06500be814b6b6fbc98039`.
- Current active development branch: `feature/shared-candle-engine`, created from the merged `main` head.
- The shared candle engine is being implemented on this branch. A PR will be opened for user review after code, tests and documentation are complete; do not merge automatically.
- The user's local clone is `D:\Projects\Multi-strategy-trading`.
- The user has a repository-local `.venv`. Their active PowerShell prompt is `(.venv) PS D:\Projects\Multi-strategy-trading>`.
- The user's local `.gitignore` modification adding `*.egg-info/` is intentionally uncommitted and must remain untouched. It is not part of the GitHub feature branch.
- Never stage, reset, stash, discard, or overwrite the user's local `.gitignore` modification or local `.env`.

## 3. Verified progress and validation

### Milestone 1 — paper-only backend foundation
**Status: merged to main (PR #1).**

Implemented:
- Python package metadata and development tooling.
- Paper-only validated configuration.
- Domain models and strategy interface.
- Separate bounded queue and worker per strategy.
- Deep-copy isolation of market events in concurrent delivery and deterministic replay.
- Central risk gate that can reject but not alter a strategy signal.
- Simulated fill engine using bid/ask and configurable slippage.
- SQLite audit persistence for signals, raw snapshots and simulated fills.
- Safe terminal startup and GitHub Actions workflow.

Not implemented yet: real strategy signal rules, full positions lifecycle, portfolio risk aggregation, replay/backtesting and reporting.

### Milestone 2 — INDstocks read-only REST adapter
**Status: implemented on feature branch; local account connectivity verified.**

Implemented:
- GET-only INDstocks REST adapter.
- NIFTY expiry discovery.
- NIFTY option-chain snapshot retrieval.
- Instrument-master CSV retrieval.
- Historical OHLCV endpoint wrapper with request validation.
- Controlled REST polling, expiry caching and bounded transient-error retry.
- Authentication failures (401/403) stop the stream.
- Local `.env` configuration and `python main.py --check-data`.
- Mocked provider tests.
- `tzdata>=2024.1` dependency for Windows IANA timezone support.

**User's local validation on 2026-12-02:**
- `python -m pip install -e ".[dev]"` — successful; installed `tzdata 2026.6`.
- `ruff check .` — passed.
- `pytest -q` — **20 passed in 0.56s**.
- `python main.py --check-data` — successful.
- Output confirmed NIFTY expiry `2026-12-08`, spot LTP `25568.75`, 41 strike rows, and successful authentication/option-chain read.
- No strategy was started and no broker order was sent.

**GitHub Actions:** latest known workflow run for adapter/timezone dependency commit succeeded; Ruff and pytest steps completed successfully. Re-check latest branch CI after documentation commits and before merging PR #2.

### Important scope of the live-data test
The successful command proves that the user's token authenticated and one REST option-chain snapshot was retrieved. It does **not** yet prove:
- Continuous live streaming is operational.
- The option-chain fields are all correctly normalized for strategy use.
- Source/exchange timestamps are present.
- WebSocket streaming is integrated.
- Quote/option-chain/candle timestamps are aligned.
- Instrument IDs, lot sizes and all contract mappings have been independently validated.
- The feed has stale/out-of-order protection.

Do not describe the current adapter as a fully validated real-time trading feed. It is a verified REST snapshot connection.

## 4. Current architecture and code map

- `main.py`: safe startup and one-shot `--check-data`, `--check-fno`, `--check-stream`, and `--check-fno-stream` diagnostics.
- `src/nifty_engine/config.py`: paper-only configuration.
- `src/nifty_engine/models.py`: market events, signals, fills and candle models.
- `src/nifty_engine/strategy.py`: strategy contract and worker.
- `src/nifty_engine/engine.py`: independent bounded queues, atomic all-worker fan-out, backpressure, worker-failure propagation and graceful drain.
- `src/nifty_engine/runtime.py`: persisted ingestion, completed-candle persistence and coordinated worker lifecycle; `run_paper_runtime()` owns startup, cancellation cleanup and drain.
- `src/nifty_engine/candles.py`: session-anchored 1m/5m/15m completed-candle builder from validated LTP events.
- `src/nifty_engine/risk.py`: central entry risk gate.
- `src/nifty_engine/execution.py`: paper-only fill simulation.
- `src/nifty_engine/storage.py`: SQLite audit persistence.
- `src/nifty_engine/market_data.py`: provider contract, persist-before-publish wrapper and explicit underlying-stream closure.
- `src/nifty_engine/indstocks.py`: read-only INDstocks REST client.
- `tests/`: unit and mocked API tests.
- `.env.example`: sample settings; real `.env` is local-only and ignored by Git.
- `docs/strategies/`: one independent handoff per strategy.

The REST adapter currently polls the option chain; configured minimum polling interval is 1 second (default 2 seconds). Expiry discovery is cached for five minutes. Provider documentation indicates rate limits; do not increase request frequency without checking current limits.

The option-chain response does not document a source/exchange timestamp. The adapter records client receive time separately and sets `source_timestamp` to null. Never relabel local receive time as an exchange timestamp.

The configured underlying scrip code currently defaults to `40000001`; this must be verified against the live instrument master before relying on it for strategy selection. Do not assume it is correct solely because the option-chain request returned data.

## 5. Five strategy handoffs

Read the full specifications and open questions in:
1. [Strategy 01 — VWAP + EMA + MACD](docs/strategies/STRATEGY_01_VWAP_EMA_MACD.md)
2. [Strategy 02 — Pure Price Action](docs/strategies/STRATEGY_02_PURE_PRICE_ACTION.md)
3. [Strategy 03 — CPR + Camarilla](docs/strategies/STRATEGY_03_CPR_CAMARILLA.md)
4. [Strategy 04 — Option Selling + Hedging](docs/strategies/STRATEGY_04_OPTION_SELLING_HEDGING.md)
5. [Strategy 05 — OTM Gamma Blast + Late-Session](docs/strategies/STRATEGY_05_OTM_GAMMA_LATE_SESSION.md)

### Cross-strategy contract filter
- Strategies 01–03 and Strategy 04 directional short legs: ITM only; CE Delta > +0.65 and PE absolute Delta > 0.65.
- Strategy 04 protective legs may be ATM/OTM when necessary to keep the complete structure defined-risk.
- Strategy 05 is explicitly OTM and exempt from the global ITM/Delta filter.
- Never infer Greeks. If the required Greek is missing, stale, or not timestamp-aligned, skip the candidate.

### Strategy readiness
The five strategy families and many high-level rules have been captured. Several parameters remain intentionally unresolved (entry/exit details, thresholds, stop multipliers, position sizing, session rules). The fact that a strategy is listed or described does not authorize inventing missing parameters or coding a guessed strategy. Finalize each rule with the user and/or documented backtest evidence before enabling it.

## 6. Global market-data and paper-execution requirements

- One shared read-only feed; no strategy can mutate the original or another worker's event.
- Validate all required fields and normalize provider payloads before strategies consume them.
- Retain raw provider payloads alongside normalized snapshots.
- Use source timestamps where supplied; separately record local receive time.
- Reject stale, duplicate, out-of-order, incomplete, crossed, or malformed quotes.
- Align option-chain Greeks/OI snapshots with WebSocket quotes and candles. If alignment cannot be established, do not trade.
- Build candles only from validated events; signal only on completed candles.
- Simulated fills use bid/ask plus configurable slippage and fees. Candle close is not a fill.
- Model partial fills, rejected paper orders, spread widening and liquidity constraints conservatively.
- Persist signals including rejected candidates, snapshots, simulated orders/fills, position changes, adjustments, exits, reason codes and strategy version.
- SQLite is the local authoritative ledger; append-only raw/event archive and CSV exports are planned.
- Add crash/restart recovery and idempotent event handling before any extended paper run.
- IST is the display/session timezone; preserve source timezone/timestamp metadata.

## 7. Next execution plan — do this in order

### Phase A — complete and validate market-data foundation (current work)
1. Official INDstocks docs have confirmed the price WebSocket endpoint, Authorization header, LTP/quote subscription modes, SEGMENT:TOKEN format, and LTP envelope example. The implementation uses LTP mode only because the reviewed docs do not define the quote-mode response fields.
2. Read-only LTP WebSocket client and a one-tick CLI check have been added. User verified one fresh NIFTY LTP tick locally on 2026-12-02; this confirms one index LTP event only, not continuous feed reliability.
3. Verify live NIFTY index token using `source=index`; official instrument master lists NIFTY 50 with security ID 40000001. The WebSocket form uses the NIDX prefix; do not assume example token NIDX:26000 is NIFTY.
4. Use `python main.py --check-fno` to retrieve `source=fno`, validate NIFTY OPTIDX contracts for the next expiry, and display nearest CE/PE contract metadata and derived NFO WebSocket tokens. User must run this locally; do not infer or hard-code contract IDs.
5. Capture representative, sanitized option-chain, instrument-master, historical-candle and WebSocket messages. Never record access tokens or account secrets.
6. Normalize quotes/chain/candles into explicit typed models with provider/source, instrument identity, provider timestamp (nullable), receive timestamp, expiry and sequence/event identity.
7. Align option-chain Greeks/OI snapshots with WebSocket LTP and candles. Timestamp meaning is not assumed to be exchange trade time.
8. Add mocked tests for message parsing, missing fields, duplicate/out-of-order events, disconnect/reconnect, stale data, malformed messages and timestamp misalignment.
9. Run read-only index and F&O option observation sessions; confirm the feed recovers safely from interruptions. The `--check-fno-stream` diagnostic must receive one fresh tick for both a nearest common-strike CE/PE pair before reporting success. Do not start strategy workers yet.

### Phase B — reliable persistence and lifecycle
9. Persist raw snapshots and normalized market events to append-only storage.
10. Extend SQLite schema for strategy versions, signal decisions/rejections, paper orders, fills, positions, leg-level positions, adjustments, exits, costs and daily summaries.
11. Implement a complete position state machine (open, partially filled, open, adjustment pending, closed/rejected) and restart recovery.
12. Implement independent strategy ledgers and daily trade counters, plus central aggregate risk rejection without mutating strategy signals.
13. Add realistic spread, slippage, fees, partial fill and no-liquidity simulation tests.

### Phase C — strategy specification freeze
14. Review each of the five strategy handoff files with the user and close every required open decision.
15. Create versioned, deterministic strategy configuration. No hidden constants.
16. Separate Strategy 05 Module A and Module B state and counters; finalize their shared daily risk cap.
17. Confirm strategy-level risk budgets, sizing, trading windows, expiry-day schedule, forced exits and max trades/day.

### Phase D — strategy implementation and testing
18. Implement one strategy at a time behind disabled-by-default configuration.
19. Unit-test signal state machines and indicator/level calculations against fixed fixtures.
20. Run historical replay/backtests with no look-ahead and conservative quote-based fills.
21. Report in-sample and out-of-sample results, drawdown, expectancy, average win/loss, costs, trade count, missed/rejected signals and performance by regime.
22. Only after individual tests, run all five concurrently and verify queue isolation, risk isolation, CPU/network load and no cross-strategy interference.

### Phase E — three-month paper observation and review
23. Start all approved modules in PAPER mode only, with every strategy independently switchable.
24. Collect at least three months of market data and paper trade logs; never silently fill gaps in data.
25. Produce per-strategy and portfolio reports, including net P&L after costs, drawdown, expectancy, win rate, profit factor, risk-limit breaches, slippage, missed signals, and regime/expiry breakdown.
26. Review evidence and user approval before any project direction changes. This project remains paper-only unless the user explicitly changes the requirement; do not add live broker APIs.

## 8. Decisions, constraints and unresolved questions

- **WebSocket:** official INDstocks docs confirm price-feed endpoint `wss://ws-prices.indstocks.com/api/v1/ws/prices`, Authorization header, subscribe action, LTP/quote modes and LTP response envelope. Local live connection still requires validation. Quote-mode response shape was not specified in the reviewed page; do not guess it.
- **Underlying scrip:** default `40000001` must be checked against instrument master.
- **Source timestamps:** REST option-chain docs do not provide a source timestamp; local receive time is not equivalent. WebSocket LTP has a provider envelope timestamp in epoch milliseconds, but the reviewed documentation does not define it as exchange trade time.
- **Historical data:** API wrapper exists, but actual history retrieval and normalization need account-level verification.
- **Option-chain fields:** verify actual live response fields for CE/PE bid/ask/LTP, volume, OI, change in OI, IV, Delta, Gamma, Theta, Vega, and any timestamp/sequence. Missing values must remain missing.
- **Exchange calendar:** verify NIFTY expiry schedule, holiday shifts, special sessions and any CAS timing claims using official exchange circulars.
- **Strategy open items:** see each strategy handoff. Do not code assumptions as if approved.
- **Strategy 04 adjustment flow:** second confirmation was recorded as a preference; reconfirm before implementation.
- **Strategy 05 combined risk:** INR 2,000 possible if both modules each risk INR 1,000; shared daily cap is not approved yet.

## 9. Continuation instructions for a new chat

Paste this message in the new chat:

> Continue the project in GitHub repo `Sabari2811/Multi-strategy-trading`. Active branch: `feature/runtime-lifecycle-backpressure`. Read `PROJECT_HANDOFF.md`, all five strategy handoffs under `docs/strategies/`, and `docs/PROJECT_DECISION_LOG.md`. PR #1, PR #2 and PR #3 are merged into `main`; the current feature branch is based on merge commit `9d41d9c`. Draft PR #4 is open and GitHub Actions run #180 passed Ruff plus 58 tests on the current code head. The user's local Windows clone is `D:\Projects\Multi-strategy-trading` with a local `.venv`; preserve their uncommitted `.gitignore` modification and never request or expose `.env`. Current work is shared runtime infrastructure only: atomic bounded fan-out, no-drop backpressure, worker-failure propagation, coordinated runtime shutdown, and stable WebSocket reconnect backoff. Strategy 01–05 are not implemented or enabled. No broker execution APIs may be added. Use GitHub Actions for automated Ruff/pytest validation where possible to reduce manual terminal work; do not claim success until the latest feature-branch run is complete and green. The next common-data milestone after runtime lifecycle is validated candle construction and timestamp-aligned derived features; historical candle backfill requires separate schema and consistency verification. Update this handoff and the decision log after each milestone.

## 10. Change log

### 2026-12-02 — Verified NIFTY index WebSocket tick and F&O diagnostic
- User pulled through handoff commit cc67f80; editable install succeeded, Ruff passed and 31 tests passed in 0.87s.
- User first ran the older local parser before pulling and reproduced the old double-encoded-frame timeout. After pulling the fix, python main.py --check-stream succeeded: one fresh NIFTY LTP 25574.45 for NIDX:40000001, provider timestamp 1796193819882 ms, local receive time 2026-12-02T06:43:39.904165+00:00 UTC. This is a single-tick validation, not continuous-feed certification.
- GitHub Actions for handoff commit cc67f80 completed successfully. PR #2 is open as a draft and targets main.
- Added strict NIFTY F&O contract-master filtering/validation and the read-only CLI diagnostic python main.py --check-fno. It checks the next expiry, filters NSE OPTIDX NIFTY rows, validates contract ID/symbol/strike/CE-PE/lot/tick fields and displays up to three nearest strikes with their derived NFO WebSocket tokens. No order or strategy code is involved.
- Added three mocked tests for filtering, invalid metadata and empty selection.
- Implementation commits: 9df5791 (contract validation), 4a6cca7 (CLI diagnostic), a71f8f6 (tests).
- Next local validation: pull the branch, run Ruff and pytest, then python main.py --check-fno during market hours. Share the output, especially the lot size(s), expiry, sample CE/PE rows and NFO tokens. The output contains no API token; do not share your local .env file.
- Do not merge PR #2 or start strategies until the actual F&O master output and option-contract WebSocket behavior have been checked.

### 2026-12-02 — WebSocket double-encoded frame diagnosis and parser fix
- User pulled diagnostic commit `857dd2e`; local editable install succeeded.
- Local validation after the diagnostic patch: Ruff passed; **29 tests passed in 0.71s**.
- `python main.py --check-stream` received repeated frames whose text content is a JSON-encoded string containing the documented LTP object. The inner payload was `mode=ltp`, `instrument=40000001`, epoch-ms `timestamp`, and `data.ltp` (sample LTP 25552.7). This confirms the socket is delivering NIFTY LTP-shaped frames, but the parser rejected them before validating timestamps or emitting events.
- Updated `decode_ltp_message` to decode exactly one additional JSON layer when the outer JSON value is a string, then require the result to be an object. Arbitrary recursive unwrapping remains disallowed.
- Added tests for the observed double-encoded format and for rejecting a JSON string that does not contain a valid object.
- Parser fix commit: `a27b5ec1a9de7024d315a997045ce13f51c64342`; test commit: `b369e37a49c160d084c0cf22985349dd39aa7aad`.
- **Next local validation:** pull the branch, run Ruff and pytest, then run `python main.py --check-stream` during NSE market hours. A successful one-tick result will verify parsing/freshness for the index LTP path only; it does not validate F&O contracts, quote fields, Greeks, or the full strategy feed.
- Do not start strategies or merge PR #2 yet. Continue to verify F&O instrument mappings and payloads after the index stream succeeds.


### 2026-12-02
- User confirmed local Windows dependency install now succeeds after adding `tzdata`.
- Local lint passed and all 20 tests passed.
- Live INDstocks REST authentication and one NIFTY option-chain snapshot succeeded (expiry 2026-12-08, spot 25568.75, 41 strike rows).
- Latest known CI for the timezone dependency change passed.
- PR #1 confirmed merged; PR #2 remains a draft and needs base-branch review/retargeting.
- Created five separate strategy handoff documents under `docs/strategies/` and a project decision/progress log.
- Reviewed official INDstocks WebSocket and instrument-master docs. Added a read-only LTP WebSocket client, token-format helper and `--check-stream` one-tick command; local WebSocket validation remains pending.
- Next focus is local WebSocket handshake/tick validation, NIFTY F&O instrument mapping, normalized schema and feed freshness safeguards. No strategy code should be enabled before those are complete.

### 2026-12-02 — INDstocks F&O master schema verified; parser correction
- User successfully retrieved the live source=fno CSV locally: 89,671 rows and 23 documented columns.
- The user's NIFTY-containing diagnostic showed 11,191 rows across NIFTY-family underlyings: 11,176 OPTIDX rows and 15 FUTIDX rows. For these rows, EXCH=NSE, SEGMENT=D, SYMBOL_NAME is blank, and OPTION_TYPE is CE/PE for options.
- Actual NIFTY option rows populate UNDERLYING_SCRIP_NAME=NIFTY; the expiry master returns ISO YYYY-MM-DD, while CSV EXPIRY_DATE is MM/DD/YYYY HH:MM (e.g. 12/08/2026 14:00). This explains the previous false empty result: the filter depended on blank SYMBOL_NAME and compared incompatible expiry formats.
- Corrected the contract filter to use UNDERLYING_SCRIP_NAME with SYMBOL_NAME as a compatibility fallback, normalize supported expiry formats, and retain strict NSE + OPTIDX + exact underlying + exact expiry + required contract metadata checks. SEGMENT=D is accepted because it is the observed derivatives segment; no segment assumption is used.
- Added a regression fixture matching the actual INDstocks CSV shape, including exclusion of BANKNIFTY and NIFTY futures.
- Local verification still required after pulling this commit: Ruff, pytest, then python main.py --check-fno. The diagnostic script under local scripts/ is temporary and is not required by the application.
- This is an instrument-master mapping milestone only. It does not verify F&O WebSocket subscriptions or quote/Greeks freshness and does not start strategies or place orders.

### 2026-12-02 — F&O LTP WebSocket diagnostic added
- Official INDstocks documentation confirms price-feed subscriptions use `action=subscribe`, `mode=ltp`, `instruments=["NFO:SECURITY_ID"]`, the Authorization handshake header, and an LTP envelope with `instrument`, epoch-millisecond `timestamp`, and `data.ltp`. Quote-mode response fields remain intentionally unused.
- Added a deterministic selector for the nearest strike that has both CE and PE rows in the validated NIFTY expiry master. It does not select a trade or infer Greeks.
- Added `python main.py --check-fno-stream`, which subscribes to only that verified CE/PE pair and succeeds only after a fresh LTP event is received for both tokens within the configured timeout. Missing tokens are reported explicitly. This is a diagnostic only; it starts no strategy worker and sends no broker order.
- Added unit coverage for nearest common-strike selection and invalid/missing pairs. Live F&O WebSocket validation remains pending until the user runs the diagnostic during market hours.
- Local cleanup: the temporary `scripts/inspect_fno_master.py` helper was removed after its schema investigation; `*.egg-info/` was added to the user's local `.gitignore` and is not yet committed to the branch.


### 2026-12-02 — NIFTY F&O option WebSocket ticks verified twice
- User pulled the F&O LTP WebSocket diagnostic and confirmed local validation: `ruff check .` passed; `pytest -q` reported **38 passed in 1.19s**; `python main.py --help` showed the new diagnostic options.
- First live run of `python main.py --check-fno-stream --fno-stream-timeout 45` succeeded for expiry 2026-12-08, underlying 25601.60, strike 25600: CE `NFO:42745` LTP 224.50 and PE `NFO:42746` LTP 174.80; both carried provider timestamp 1796201324280 ms.
- Second independent run also succeeded: underlying 25601.35, same verified CE/PE tokens and strike; CE LTP 226.40 and PE LTP 172.95; both carried provider timestamp 1796201341868 ms.
- This confirms two successful option-token subscriptions and one fresh LTP event for each side per diagnostic run. It is not yet a continuous-stream/reconnect soak test, nor does it validate quote depth, Greeks, option-chain/WebSocket timestamp alignment, or strategy readiness.
- Paper-only/read-only boundary unchanged: no strategy workers or broker orders were started.
- Next: implement a bounded multi-tick observation/reconnect diagnostic, then validate timestamp alignment and normalized market-data handling before strategy workers are considered.


## 10. Latest continuation update — 2026-12-02 (Strategy 01 + shared persistence)

### Strategy 01 decisions now approved
- NIFTY spot 5-minute candles: session VWAP, EMA(9), EMA(21), MACD(12,26,9).
- Selected option premium 5-minute candles: ATR(14).
- Bullish: EMA(9) crosses above EMA(21), then MACD line crosses above its signal line within the next 3 completed spot candles.
- Bearish: EMA(9) crosses below EMA(21), then MACD line crosses below its signal line within the next 3 completed spot candles.
- No MACD confirmation by the third completed candle expires the setup.
- Evaluate after the confirmation candle closes; paper entry must use the next eligible validated option quote.
- Still unresolved: VWAP's actual entry/filter rule; EMA/MACD reset and repeated-cross semantics; ATR multiplier; strike/expiry selection; Greeks timestamp alignment; sizing; max trades/day; trading window; cooldown; EOD exit. Do not guess.

### Shared data persistence foundation added (locally validated)
- SQLite now includes `market_events` with event ID idempotency, instrument/provider/feed, event timestamp, optional source timestamp, source timestamp semantics, local receive timestamp and serialized normalized payload.
- Missing source timestamp remains NULL. INDstocks provider envelope timestamp is stored with its stated limited semantics; it is not relabelled as exchange trade time.
- SQLite now includes idempotent completed-candle storage keyed by instrument/timeframe/timestamp and a chronological candle read method.
- `PersistingMarketDataProvider` wraps one underlying provider, persists each event before publishing it, and suppresses duplicate event IDs. This is a reusable persist-before-fan-out layer, not yet wired into the terminal runtime or the five strategy workers.
- It does not construct candles from LTP ticks. Historical candle normalization and validated candle completion are separate pending tasks.
- New tests cover event idempotency, timestamp provenance, NULL source timestamps, candle persistence/order, and persist-before-publish behavior.
- Local validation on 2026-12-02: `ruff check tests/test_market_data.py --fix` corrected one import-order issue; subsequent `ruff check .` passed and `pytest -q` reported **44 passed in 1.64s**. No GitHub Actions run was observed for the latest test commit; do not report CI success.

### Latest repository status
- PR #2 remains open and draft, targeting `main`; no merge performed.
- Two independent local F&O WebSocket diagnostics previously succeeded for one fresh CE and one fresh PE LTP event per run. This is not a continuous-feed soak test or quote/Greeks validation.
- User-local uncommitted `.gitignore` change adding `*.egg-info/` is outside GitHub and must be preserved. Do not reset, stash, or overwrite it.
- Do not start Strategy 01 or any other strategy worker until the common ingestion, timestamp alignment, quote validation and paper execution prerequisites are complete.


### 2026-12-02 — Shared market persistence local validation
- User's final local checks: Ruff passed; pytest reported **44 passed in 1.64s**.
- Ruff changed only import ordering in `tests/test_market_data.py`.
- Local working tree contains the user's existing `.gitignore` change and the Ruff-fixed test file. The `.gitignore` change must remain untouched; neither local change is included in this documentation commit.
- Validation covers the persistence primitives and unit tests only. Runtime wiring, continuous-feed reliability, candle construction/normalization, quote validation and strategy readiness remain pending.


## 11. Latest continuation update — 2026-12-02 (persisted runtime integration)

- PR #2 was merged into main with merge commit `2bd93c8`.
- User fast-forwarded local main to `2bd93c8`, created local branch `feature/persisted-market-runtime`, and preserved the local unstaged `.gitignore` change.
- Added `src/nifty_engine/runtime.py` with `run_paper_market_data`: it wraps the provider in `PersistingMarketDataProvider`, persists each unique event before publishing to the existing parallel engine, propagates storage errors (fail closed), and supports a bounded count of successfully published unique events.
- `IndstocksPriceWebSocket` now implements the shared `MarketDataProvider` contract directly, allowing its validated LTP stream to be passed into the persisted runtime without another adapter layer. A contract test verifies this relationship.
- Added `tests/test_runtime.py` covering unique-event fan-out, duplicate suppression, persistence failure blocking worker delivery, and event-limit validation.
- This function does not create or activate workers. It requires an explicitly constructed engine and worker task from its caller. An empty engine can be used for persisted observation only.
- This is an integration primitive, not yet an operational live runtime. INDstocks WebSocket adaptation, continuous-run lifecycle/stop handling, queue backpressure policy, candle construction and quote/Greeks alignment remain pending.
- No strategy was activated, no broker API was added, and no live order capability exists.


## 12. Latest continuation update — 2026-12-03 (bounded runtime lifecycle)

### Scope and safety
- This milestone is shared infrastructure for all five strategies, not Strategy 01 implementation. No strategy signal rules or strategy workers are enabled by default.
- The project remains read-only market-data ingestion and PAPER ONLY. No broker order placement, modification, cancellation, or live execution API was added.
- The user's local `.gitignore` change remains outside the remote feature branch.

### Runtime and queue changes prepared on `feature/runtime-lifecycle-backpressure`
- Strategy fan-out now checks capacity across every worker queue before enqueueing. It waits when any queue is full and performs the fan-out without an await between the capacity check and queue puts, so a single event is not delivered to only a subset merely because another queue is full.
- Each worker continues to receive its own deep copy. Queues remain bounded. The chosen saturation policy is upstream backpressure; no event is intentionally dropped to make room.
- Worker exceptions are surfaced as `StrategyWorkerError`, wake publishers waiting for capacity, and stop further fan-out. `wait_until_idle` also fails promptly instead of hanging indefinitely after a worker failure.
- `stop()` stops new publications and places sentinels only after capacity is available, allowing already accepted queue entries to drain.
- Added `run_paper_runtime()` to own the worker and ingestion tasks. Finite providers drain and stop automatically. For a continuous provider, cancelling the task running this helper closes the provider stream, completes any in-flight persisted event fan-out, then drains and stops workers. The persistence wrapper explicitly calls `aclose()` on its source iterator, and the runtime explicitly closes the wrapper iterator, so cancellation propagates through to the WebSocket context.
- Existing `run_paper_market_data()` remains available for callers that explicitly manage worker lifecycle.
- INDstocks reconnect backoff no longer resets immediately after every successful handshake. It resets only after a connection has remained open for the configured stable interval (default 30 seconds), preventing rapid open-close loops from repeatedly restarting at the minimum delay.

### Tests added
- Atomic fan-out under an intentionally saturated worker queue.
- Backpressure waits for the slowest queue and resumes without skipping a worker.
- Graceful stop drains accepted events.
- Worker failure unblocks publishers and is surfaced to callers.
- Runtime-owned finite ingestion, cancellation cleanup, persisted-event draining, and worker-failure shutdown.
- Reconnect exponential backoff and reset only after a stable connection.

### Validation status and next steps
- GitHub Actions run #158 for an intermediate commit failed at Ruff before pytest ran. Reported findings were the broad shutdown exception suppression and an import-style issue; these were corrected in later commits.
- GitHub Actions run #180 passed on code head `3375b091928e4b830912aca91b80012752202217`: Ruff passed and pytest reported **58 passed in 0.32s**. The run completed successfully for the current code and stream-close tests.
- User has not yet pulled these changes locally. After CI passes, provide one concise pull/validation command; do not ask for repeated terminal file dumps.
- Still pending after this runtime milestone: common candle construction from validated market events, historical-data backfill contract, completed-candle storage/quality rules, indicator calculation service, quote/Greeks timestamp alignment, and individual strategy specifications.

### CI follow-up — 2026-12-03
- CI initially exposed two real issues beyond lint: the runtime failure test's expected message did not match the public error, and provider async-generator cleanup was not guaranteed when the consumer task was cancelled.
- Corrected the assertion and added explicit async-iterator closure in both `PersistingMarketDataProvider.stream()` and `run_paper_market_data()`. This ensures cancellation propagates to the underlying provider generator and its WebSocket context manager.
- Added a provider-stream closure regression test and strengthened the shutdown test so `stop()` must wait when the queue is full.
- Latest verified CI run #180: Ruff passed; **58 tests passed in 0.32s**. The code head validated by that run is `3375b091928e4b830912aca91b80012752202217`.
- Draft PR #4 is open for user review. Do not merge automatically.



## 13. Latest continuation update — 2026-12-03 (shared candle engine)

### Scope and behavior
- Implemented on `feature/shared-candle-engine`, based on main after PR #4 was merged.
- `CandleBuilder` consumes validated LTP `MarketEvent` objects and constructs independent 1m, 5m and 15m OHLC bars for the regular NSE session (09:15–15:30 Asia/Kolkata).
- All timeframe buckets are anchored to 09:15 IST. `Candle.timestamp` is the UTC start of the candle interval.
- A bar is emitted only after its interval has ended, when a later event crosses the boundary, or when the caller explicitly invokes `close_session(date)`. A temporary disconnect/process shutdown does not automatically finalize a forming bar.
- No bar is created for an interval with no LTP events. A gap closes the last observed bar but does not create synthetic intermediate bars.
- Per instrument, event timestamps must be strictly increasing. Duplicate/equal and out-of-order LTP timestamps raise `CandleBuildError`; they are not silently used to rewrite completed candles.
- The INDstocks event timestamp is the provider WebSocket envelope timestamp. It is used for bucketing but is **not** asserted to be exchange trade time.
- LTP-only frames do not contain validated traded volume. Candle volume is therefore `NULL`/Python `None`, never fabricated as zero.
- SQLite migrates the existing `candles.volume NOT NULL` table to nullable volume while preserving existing rows and the existing candle key/index. Completed candles remain idempotent by (instrument, timeframe, timestamp).
- `run_paper_market_data` now builds and persists completed candles before publishing the original raw `MarketEvent` to the existing worker fan-out. The worker contract is not changed to candle events in this milestone; strategy activation remains disabled.

### Explicit limitations
- This is regular-session time bucketing, not an official exchange-calendar implementation. Holidays, special sessions and schedule changes are not inferred.
- No historical backfill, quote/depth normalization, Greeks alignment, indicator calculations, candle-to-worker event conversion or strategy signal logic is included.
- The builder is in-memory. Deterministic replay of the same ordered event sequence into a fresh builder is covered, but active-candle reconstruction after process restart is not implemented.
- The current WebSocket timestamp is a provider-envelope timestamp, not independently verified exchange trade time. Candle correctness is therefore conditional on the provider timestamp's ordering and meaning.
- Explicitly call `close_session(date)` only after confirming the session has ended. Do not call it during a transient feed interruption.

### Validation
- New tests cover session anchoring, 1m/5m/15m OHLC, empty-interval handling, late/duplicate timestamps, invalid LTP, session close, deterministic replay, nullable volume migration and runtime persistence.
- GitHub Actions run #200 completed successfully for PR-head commit `06512b853f47116e3b4f1a85fb4adead879bee88`: Ruff passed and pytest reported **71 passed in 0.46s**. Re-check CI if any further code commit is added.
- Paper-only/read-only boundary unchanged. No broker order APIs or strategy activation were introduced.


### 2026-12-04 — Candle replay and persistence restart audit
- Added `tests/test_candle_replay_audit.py` to cover exact 1m/5m/15m session-boundary replay, OHLC aggregation, pre-open/post-close events, and SQLite completed-candle persistence after close/reopen.
- The boundary fixture confirms that a tick at a new interval boundary belongs to the new interval, not the interval that just ended. Sparse intervals remain absent; no synthetic bars are created.
- Explicitly tested current restart behavior: a fresh `CandleBuilder` does not restore an unfinished in-memory candle. Completed candles already written to SQLite survive store close/reopen. Active-candle crash recovery remains unimplemented and must not be described as supported.
- GitHub Actions run #210 completed successfully on commit `551e649f3f95cea73e2e3dc35df9ce664e37d183`: Ruff passed and **75 tests passed in 0.43s**.
- Run #208 exposed an incorrect expected OHLC value in the new test fixture; the fixture was corrected to match the implementation's boundary semantics, then run #210 passed. No production candle/runtime code changed in this audit.
- Draft PR #5 remains open and unmerged. The user must review/approve before merging.
- Paper-only/read-only boundary unchanged. No strategy worker activation, broker order API, or live execution was added.
