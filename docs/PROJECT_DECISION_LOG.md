# Project Decision and Progress Log

This log records user requirements, explicit decisions, implementation milestones, validation evidence and unresolved items. The master handoff and individual strategy handoffs are the continuation source of truth.

## Standing requirements
- Local Windows + VS Code terminal Python application; no frontend.
- Five independent NIFTY-options strategy modules in parallel.
- Strictly paper trading. No broker order placement, modification or cancellation APIs.
- No copying code from other user repositories.
- Each strategy owns its state, risk budget, positions, trade counters, logs and P&L.
- Shared market data is read-only; central risk may reject, never rewrite strategy decisions.
- INDstocks API token stays in local `.env`; never paste or commit it.
- Accumulate at least three months of paper logs before strategy performance review.

## User-level strategy decisions captured
- Strategy 01: NIFTY spot 5-minute VWAP, EMA(9), EMA(21), MACD(12,26,9); selected option premium 5-minute ATR(14); target 1:3. Approved sequence: EMA(9)/EMA(21) cross first, then MACD line/signal cross in the same direction within the next 3 completed candles; otherwise expire. VWAP entry/filter role, ATR multiplier, contract selection and sizing remain unresolved.
- Strategy 02: NIFTY spot 15-minute structure; option premium 5-minute confirmation; price action only; ITM and Delta filter; option-premium swing stop. Objective setup definitions and exits remain open.
- Strategy 03: previous-session CPR/Camarilla; NIFTY spot 15-minute context; narrow/wide CPR; Camarilla S3/S4 and R3/R4. 5-minute option confirmation is provisional; thresholds and exits remain open.
- Strategy 04: INR 300,000 paper capital; weekly expiry; defined-risk only; proposed INR 3,000 planned max loss/trade; option-selling/hedging families; second confirmation for proposed adjustments was previously preferred but requires reconfirmation.
- Strategy 05: INR 100,000 paper capital; proposed INR 1,000 planned max risk/trade; OTM Gamma Blast on expiry days and separate daily late-session module; one trade/day/module; expiry-day late-session forced simulated close by 15:30 IST. The module is not actual cash-market CAS trading. Combined daily risk cap remains open.

## Global contract filter
- Strategies 01–04: ITM only; CE Delta > +0.65; PE absolute Delta > 0.65.
- Strategy 04 protective hedge legs may be ATM/OTM if needed for defined-risk.
- Strategy 05 is OTM and exempt from the global filter.
- Missing/stale/unreliable Greeks => skip; never infer.

## Progress log

### 2026-12-02 — Local data connection milestone
- User pulled the timezone dependency update and installed editable package successfully; `tzdata 2026.6` installed.
- `ruff check .`: passed.
- `pytest -q`: 20 passed in 0.56s.
- `python main.py --check-data`: authenticated and retrieved a NIFTY option-chain snapshot.
- Observed expiry: 2026-12-08; spot LTP: 25568.75; 41 strike rows.
- This is one successful REST snapshot, not proof of continuous WebSocket feed or timestamp alignment.
- GitHub Actions for the timezone dependency commit passed.
- PR #1 backend foundation is merged. PR #2 market-data adapter remains draft/open; last inspected base was `feature/backend-foundation`, so review/retarget to `main` before merge.
- Five strategy handoff documents and expanded master handoff were added to the active branch.

## Current engineering focus
1. Index WebSocket milestone: one fresh NIFTY LTP tick was verified locally on 2026-12-02; repeat observation is still needed for reliability.
2. Run `python main.py --check-fno` locally to verify the live `source=fno` master, NIFTY option scrip codes, expiry, strike, CE/PE, lot size, tick size and trading symbol mapping.
3. Normalize option-chain, WebSocket quotes and historical candles.
4. Add timestamp alignment, stale/out-of-order checks, heartbeat, reconnect/backoff and rate-limit protection.
5. Persist raw snapshots and build complete position lifecycle/restart recovery.
6. Close strategy-specific open rules before implementing signal engines.

## Open decisions / do not assume
- Is WebSocket enabled for the user's INDstocks account and what is the documented schema/auth/subscription format?
- Is the configured underlying scrip `40000001` correct according to live instrument master?
- What exact fields and timestamp semantics are present in live option-chain response?
- Strategy 01 indicator source and ATR multiplier.
- Strategy 02 objective pattern definitions, swing buffer, target and exits.
- Strategy 03 CPR width threshold, level confirmation and exits.
- Strategy 04 v1 strategy family list, entry thresholds, aggregate risk cap, adjustment triggers and approval.
- Strategy 05 Gamma/Delta/OTM thresholds, module B timing/signals, forced exits and shared daily cap.
- Official exchange calendar and schedule changes, including any CAS references.

## Working agreement for future chats
- Inspect current branch, working tree, open PRs and CI before editing.
- Never overwrite user-local changes or assume local clone is up to date.
- Make small, reviewable changes with tests.
- After each milestone, update `PROJECT_HANDOFF.md`, this log and affected strategy handoff.
- Keep secrets out of logs, commits, chat and test fixtures.

### 2026-12-02 — Index WebSocket tick and F&O contract validation tooling
- Local user validation after pulling the double-encoded JSON parser fix: Ruff passed and 31 tests passed.
- python main.py --check-stream returned one fresh NIFTY LTP tick: 25574.45, instrument NIDX:40000001, provider timestamp 1796193819882 ms. This is one successful event only, not a continuous-feed reliability test.
- GitHub Actions for commit cc67f80 passed; PR #2 is still a draft and now targets main.
- Added a strict filter for NSE NIFTY OPTIDX contracts in source=fno, validating security ID, trading symbol, expiry, strike, CE/PE, lot units and tick size.
- Added python main.py --check-fno to inspect nearest contracts and derive NFO:<SECURITY_ID> WebSocket tokens without starting strategies or sending orders.
- Added three tests for valid selection, invalid metadata and empty selection.
- Next: user runs the new F&O diagnostic locally and shares its sanitized output. Do not assume current lot size, contract IDs or exact provider rows until observed.

- Follow-up hardening: F&O contract filter now safely handles missing CSV cells, rejects non-finite/non-positive numeric metadata, and requires both CE and PE sides. Commit `2f56e87`.

### 2026-12-02 — Actual F&O master schema observed
- Local diagnostic succeeded after loading the project .env and running the script as a module (python -m scripts.inspect_fno_master).
- Observed 89,671 total CSV rows, 23 headers, and 11,191 rows containing NIFTY-family text. The diagnostic counted 11,176 OPTIDX rows and 15 FUTIDX rows; the sample confirms NIFTY option rows have UNDERLYING_SCRIP_NAME=NIFTY, blank SYMBOL_NAME, SEGMENT=D, and CSV expiry 12/08/2026 14:00.
- Root cause of the previous empty selection: filtering on blank SYMBOL_NAME and direct comparison of CSV expiry to ISO API expiry.
- Parser correction and regression coverage added for the observed provider schema. Pull and run Ruff, pytest, and python main.py --check-fno locally before treating the fix as validated.
- No F&O WebSocket test or strategy execution has occurred. Paper-only/read-only boundary remains unchanged.

### 2026-12-02 — F&O LTP WebSocket diagnostic added
- Official INDstocks WebSocket docs confirm the NFO token prefix, LTP subscription request, Authorization handshake and LTP message envelope. The implementation continues to avoid quote mode because its response schema is not specified in the reviewed docs.
- Added nearest common-strike CE/PE selection from the validated next-expiry NIFTY master and a CLI diagnostic that requires one fresh tick for each selected option token.
- Timeout and missing-token outcomes are explicit; no strategy worker or broker order is started. Mocked tests cover pair selection, missing pair and invalid spot.
- Live option WebSocket behavior remains unverified until the local diagnostic is run during market hours.


### 2026-12-02 — NIFTY F&O option WebSocket ticks verified twice
- User pulled the F&O LTP WebSocket diagnostic and confirmed local validation: `ruff check .` passed; `pytest -q` reported **38 passed in 1.19s**; `python main.py --help` showed the new diagnostic options.
- First live run of `python main.py --check-fno-stream --fno-stream-timeout 45` succeeded for expiry 2026-12-08, underlying 25601.60, strike 25600: CE `NFO:42745` LTP 224.50 and PE `NFO:42746` LTP 174.80; both carried provider timestamp 1796201324280 ms.
- Second independent run also succeeded: underlying 25601.35, same verified CE/PE tokens and strike; CE LTP 226.40 and PE LTP 172.95; both carried provider timestamp 1796201341868 ms.
- This confirms two successful option-token subscriptions and one fresh LTP event for each side per diagnostic run. It is not yet a continuous-stream/reconnect soak test, nor does it validate quote depth, Greeks, option-chain/WebSocket timestamp alignment, or strategy readiness.
- Paper-only/read-only boundary unchanged: no strategy workers or broker orders were started.
- Next: implement a bounded multi-tick observation/reconnect diagnostic, then validate timestamp alignment and normalized market-data handling before strategy workers are considered.


### 2026-12-02 — Strategy 01 crossover sequence approved
- User confirmed the sequential entry event order: bullish EMA(9) cross above EMA(21) first, followed by MACD line cross above signal within the next three completed NIFTY spot 5-minute candles; bearish sequence is the inverse.
- No MACD confirmation within the three completed-candle window expires the pending setup.
- Evaluate only after the confirmation candle closes. A future paper entry must use the next eligible validated option quote, never the signal candle close.
- Confirmed indicator source split: NIFTY spot 5-minute candles for session VWAP, EMA(9), EMA(21), MACD(12,26,9); selected option premium 5-minute candles for ATR(14).
- VWAP's exact entry/filter role remains unspecified and must not be guessed. ATR multiplier, reset/repeated-cross semantics, contract selection, sizing and session controls remain open.
- Shared market-data ingestion, normalized storage and reusable derived features are still engineering work; existing worker fan-out and SQLite audit tables do not constitute a complete common data engine.
- PR #2 is currently open/draft and targets `main`; its description and older handoff text need to be reconciled with the latest two successful CE/PE LTP diagnostic runs.


### 2026-12-02 — Shared market persistence foundation added (locally validated)
- Extended SQLite with an idempotent normalized market-event table retaining provider/feed/instrument, event timestamp, nullable source timestamp, source timestamp semantics, local receive timestamp and payload.
- Added idempotent candle persistence and chronological candle retrieval keyed by instrument/timeframe/timestamp.
- Added a persist-before-publish provider wrapper. It stores each event once before exposing it to downstream consumers and suppresses duplicate event IDs.
- The wrapper is not yet wired into the five-worker runtime. It does not build candles from LTP ticks; candle normalization/completion remains a separate task.
- Added tests for idempotency, timestamp provenance, null source timestamps, candle ordering and provider persistence behavior.
- No GitHub Actions workflow run was observed for the latest test commit. Local validation on 2026-12-02: Ruff passed after fixing one import-order issue; `pytest -q` reported **44 passed in 1.64s**. Runtime integration and end-to-end feed validation remain pending.


### 2026-12-02 — Local validation follow-up
- User ran `ruff check tests/test_market_data.py --fix`; one import-order issue was fixed.
- Subsequent `ruff check .` passed and `pytest -q` reported **44 passed in 1.64s**.
- Local status showed `.gitignore` (pre-existing user change) and `tests/test_market_data.py` (Ruff import-order fix). The documentation update does not include either local change.
- The persistence layer's current unit-test scope is validated; runtime integration, continuous feed soak, candle pipeline and quote/Greeks alignment are not yet validated.


### 2026-12-02 — Persisted market runtime integration increment
- PR #2 was merged into `main` at `2bd93c8`; the user's local main was fast-forwarded and a new `feature/persisted-market-runtime` branch was created. The user's local unstaged `.gitignore` change was preserved.
- Added `run_paper_market_data`, which composes the read-only provider, persist-before-publish wrapper, SQLite store and existing parallel strategy engine.
- `IndstocksPriceWebSocket` now implements `MarketDataProvider` directly; a contract test confirms it can be supplied to the persisted runtime.
- Unique events are persisted before fan-out; duplicate event IDs are suppressed; storage exceptions propagate before downstream publication.
- Added runtime tests for duplicate suppression, fan-out, fail-closed persistence and a bounded unique-event count.
- This function does not instantiate or activate strategy workers. No live broker APIs or strategy rules were introduced.
- Pending: run local Ruff/pytest; define continuous-run shutdown and queue/backpressure handling; build validated completed candles; validate quote/Greeks source and timestamp alignment. The provider interface is wired, but continuous live runtime operation is not yet validated.


### 2026-12-03 — Shared runtime lifecycle and bounded fan-out implementation
- User approved the no-drop backpressure policy: if any worker queue is full, upstream ingestion waits; no worker is allowed to silently miss an event because another queue is saturated.
- Work is on `feature/runtime-lifecycle-backpressure`, created from `main` after PR #3 was merged. This milestone is common infrastructure for all five strategies. No Strategy 01–05 signal logic was added or enabled.
- `ParallelStrategyEngine.publish` now checks all bounded worker queues before enqueueing and performs the actual fan-out without an await between capacity check and queue puts. A publisher lock serializes publishers and shutdown. Each worker still receives an independent deep copy.
- Worker exceptions are normalized to `StrategyWorkerError`, wake publishers waiting for queue capacity, and cause fan-out to stop. `wait_until_idle` also monitors worker failure instead of potentially waiting forever on unfinished queue items.
- `stop()` prevents new events and queues stop sentinels only after all worker queues have capacity, allowing previously accepted events to drain.
- Added `run_paper_runtime` to own ingestion and worker tasks. Finite providers are drained and stopped automatically. Cancelling the task running this helper closes the provider stream, waits for an in-flight event fan-out to finish, then drains the worker queues. The lower-level `run_paper_market_data` API remains for callers that explicitly manage workers.
- WebSocket reconnect backoff is retained across brief connections and reset only after a stable connection interval (default 30 seconds). Authentication failures still stop rather than retry indefinitely; cancellation still propagates.
- Added tests for saturated-queue atomic fan-out, backpressure, graceful drain, worker failure propagation, runtime-owned lifecycle, cancellation cleanup, and stable-session reconnect backoff.
- User asked to reduce repeated terminal work. The branch is being edited directly through GitHub and the existing GitHub Actions workflow is used for Ruff and pytest. User should only need a concise pull/validation step after CI is green, rather than repeated source dumps.
- Validation caveat: GitHub Actions run #158 on intermediate commit `c56ada8` failed at Ruff before pytest. The logged findings (S110/BLE001 broad exception suppression and PLR0402 import style) were corrected in subsequent commits. No success claim is made until a workflow run for the latest branch HEAD completes successfully.
- Still pending: validated candle construction from LTP events; historical candle backfill schema/consistency verification; completed-candle and missing-data policies; reusable indicator/market-context service; option quote/Greeks timestamp alignment; final strategy specifications and individual strategy implementations.
- Paper-only boundary unchanged. No broker order APIs, live execution, or strategy activation was introduced.


### 2026-12-03 — Runtime lifecycle CI verified
- GitHub Actions run #180 completed successfully for code head `3375b091928e4b830912aca91b80012752202217`.
- `ruff check .`: **All checks passed**.
- `pytest -q`: **58 passed in 0.32s**.
- CI uncovered and helped correct a provider-lifecycle issue: cancelling the ingestion task did not explicitly close the async iterator beneath the persist-before-publish wrapper. `PersistingMarketDataProvider.stream()` now explicitly closes its wrapped source iterator in `finally`; `run_paper_market_data()` explicitly closes the persistence wrapper iterator. This propagates cancellation to the underlying INDstocks WebSocket async generator/context and releases the connection.
- Added a regression test proving the wrapped provider generator is closed when its consumer shuts down. The engine shutdown test now verifies stop waits for capacity when a bounded queue is full.
- Draft PR #4 is open against `main`: https://github.com/Sabari2811/Multi-strategy-trading/pull/4. PR head code commit validated by run #180 is `3375b091928e4b830912aca91b80012752202217`. The PR is intentionally still a draft; user review and approval are required before merge.
- The user does not need to repeatedly paste terminal output for this milestone. CI has validated the code; once the documentation-only follow-up commits also complete their CI run, the user only needs to pull the branch locally.
- The common candle builder, historical backfill verification, indicator service, quote/Greeks alignment and individual strategy implementations remain future work. No strategy was activated and no live broker API was added.


### 2026-12-03 — Shared completed-candle engine implementation
- Added an in-memory candle builder for validated INDstocks LTP MarketEvents, producing independent 1m, 5m and 15m OHLC candles anchored to the regular NSE session open (09:15 Asia/Kolkata).
- Candle timestamps represent the UTC start of their interval. The provider WebSocket envelope timestamp is the bucketing clock; its semantics are preserved as provider time and are not asserted to be exchange trade time.
- A candle completes when a later event crosses its interval boundary or the caller explicitly confirms session close with `close_session(date)`. Disconnect/cancellation does not flush a forming candle.
- Empty intervals are omitted. No synthetic candles are generated for intervals without LTP events. Per-instrument timestamps must be strictly increasing; duplicate/equal or out-of-order ticks fail closed.
- The LTP feed has no validated traded-volume field, so Candle.volume is nullable and stored as SQL NULL rather than a fabricated zero.
- Added a backward-compatible SQLite table rebuild migration from the previous `volume REAL NOT NULL` schema, preserving existing candle rows and idempotent keys.
- Runtime integration persists completed candles before publishing the original raw market event to the existing worker fan-out. Workers still receive raw MarketEvents; conversion to completed-candle events and strategy activation are not part of this change.
- Added tests for candle OHLC/timeframe aggregation, session boundaries, no-empty-bars, out-of-order rejection, invalid LTP, explicit session finalization, deterministic ordered replay, legacy DB migration and runtime persistence.
- Limitations: no official holiday/special-session calendar, historical backfill, quote/Greeks alignment, indicator service, or active-candle restart recovery. Deterministic replay tests cover a fresh builder replaying the same ordered event sequence, not crash recovery.
- Implementation branch: `feature/shared-candle-engine`, created from main after PR #4 merge commit `33721ac8a9138223ee06500be814b6b6fbc98039`. Draft PR #5 is open against main. GitHub Actions run #200 passed Ruff and all **71 tests** in 0.46s on PR-head code commit `06512b853f47116e3b4f1a85fb4adead879bee88`.
- Paper-only/read-only boundary unchanged; no broker order APIs or strategy workers enabled by this milestone.


### 2026-12-04 — Candle replay and persistence restart audit
- Added replay tests for exact 1m/5m/15m boundaries, OHLC aggregation, sparse intervals, and pre-open/post-close handling.
- Added persistence restart test: completed candles survive SQLite close/reopen.
- Added an explicit regression/limitation test: a new in-memory CandleBuilder does not recover an unfinished candle from a prior process. This is expected under the current design; active-candle checkpoint/recovery remains future work. Do not silently synthesize or restore a partial bar.
- CI run #210 passed Ruff and **75 tests in 0.43s** at code commit `551e649f3f95cea73e2e3dc35df9ce664e37d183`.
- The initial audit fixture's expected 5m OHLC was corrected after CI demonstrated that a tick arriving after a bucket boundary cannot be included in the already-completed candle. The corrected boundary assertions pass.
- No production code, strategy logic, or broker execution capability changed. PR #5 remains open/unmerged for user review.


### 2026-12-10 — S01 plan, user decisions, candle delivery and indicators
- User priority: complete Strategy 01 build and testing first, then S02–S05 one at a time. S01 plan (8 steps, data blockers, open decisions) is kept in the project's S01 plan document.
- User decisions for S01: ITM only with Delta > 0.62 (CE > +0.62, PE |Delta| > 0.62; S01-specific, replaces 0.65 for S01); 2 lots per trade; max 3 trades/day; no new trade until the open position closes. Still open: VWAP volume source and role, ATR multiplier, expiry and strike choice, reset/repeated-cross semantics, entry window, cooldown, EOD exit.
- Data finding: NIFTY index LTP candles have no volume, so spot session VWAP is not computable. `SessionVWAP` returns not-ready whenever volume is unknown; nothing is fabricated.
- Implemented completed-candle delivery: the runtime persists each completed candle, then publishes it to every worker before the tick that closed it. Forming candles are never published. `Strategy.on_candle` is an optional hook; `StrategyWorker` ignores and counts repeated or older (instrument, timeframe, start) candle keys.
- Implemented `nifty_engine.indicators`: SMA-seeded EMA, MACD(12,26,9), Wilder ATR(14), session VWAP (IST session reset, fail closed on unknown volume) and a sign-change cross detector. All return None until warm; MACD(12,26,9) is ready on the 34th completed candle.
- Tests: hand-computed fixtures plus an independent whole-series MACD reference; candle delivery ordering, persistence-before-delivery, isolation and duplicate handling. Local run: Ruff passed, 113 tests passed.
- No strategy is enabled. Paper-only boundary unchanged.


### 2026-12-10 — PR #5 and PR #6 merged; S01 setup detection
- User approved both PRs. PR #5 (shared candle engine) merged to main, then PR #6 (completed-candle delivery and indicators) was retargeted to main and merged. PR #6's CI run applied unchanged: main after PR #5 had the identical tree PR #6 was tested against.
- User accepted the step-3 suggestions: an opposite EMA cross cancels a pending setup and starts a new one in the new direction; a same-candle MACD cross does not confirm. VWAP is out of the v1 signal.
- Implemented `nifty_engine.strategies.s01`: a pure `S01SetupTracker` state machine and an `S01SignalEngine` that feeds completed NIFTY spot 5m candles through EMA(9/21) and MACD(12,26,9). Conservative choices: pending setups cancel at session change and on a missing 5m interval; crosses on the candle after a gap are ignored; duplicate or older candles are rejected.
- Tests cover every cross-order permutation, confirmation on candles 1–3, expiry at candle 3, same-candle MACD, opposite cross restart, repeated MACD crosses, gap and session cancels, and an independent whole-series cross reference on multi-session random walks. Local run: Ruff passed, 145 tests passed.
- Setup detection only: no contract selection, sizing, fills or runtime activation. Paper-only boundary unchanged.


### 2026-12-10 — S01 contract selection
- User decision: S01 trades the nearest weekly expiry, ITM only with Delta > 0.62.
- Implemented `nifty_engine.strategies.s01_contract`: nearest expiry on or after the session date; LONG buys CE, SHORT buys PE; ITM is judged against the snapshot's own underlying price; Delta must be strictly beyond 0.62. Among eligible strikes the one with |Delta| closest to 0.62 is chosen (Claude's default, flagged to the user), ties to the strike nearer spot.
- Fail closed: snapshots taken before the confirmation candle closed, older than the configured maximum age, for another expiry, or without an underlying price select nothing. Missing, non-finite or out-of-range Delta or price excludes the strike. `max_snapshot_age` has no approved value.
- The chain parser matches the adapter's existing fixture shape; the live Greeks schema still needs confirmation from a sanitized sample. Local run: Ruff passed, 174 tests passed.


### 2026-12-10 — S01 option ATR tracking and paper position lifecycle
- User decisions: option-chain snapshot max age 30 seconds; ATR stop multiplier 1.5 (user would like it to follow market conditions later; a regime rule will be proposed and approved before use); forced exit 15:10 IST.
- Implemented `strategies.s01_atr`: `OptionATRBook` keeps ATR(14) per tracked option from completed 5m candles and only answers when warm and covering the confirmation interval; `option_instrument` maps a strike/side to its `NFO:` token and lot size from the validated master.
- Implemented `strategies.s01_position`: single S01 position, 2 lots per trade, 3 filled trades per IST day, no entry while open or at/after 15:10, stop = entry - 1.5 x ATR, target = entry + 3 x stop distance, end-of-day exit at 15:10. Conservative fills: entry at ask plus slippage, stop at observed price, target at target, stop wins same-candle ties in replay.
- Not yet decided: per-order fees (required config, no default), entry start time, cooldown after exit, S01 capital and per-trade risk cap. Not implemented: open-position restart recovery, persistence of trades, LTP-only fill fallback.
- Local run: Ruff passed, 207 tests passed. Paper-only; no broker APIs.


### 2026-12-10 — S01 worker, replay harness, entry start and fees
- User decisions: INR 20 per order; earliest entry 09:30 IST. Cooldown after exit and S01 capital/max loss per trade remain open (`cooldown` is a required config value; `None` means no cooldown).
- Implemented `strategies.s01_strategy.S01Strategy`, which joins setup detection, contract selection, option ATR, and the paper position inside the existing `StrategyWorker`. Chain snapshot and entry quote must arrive within 30 seconds of the confirmation close. All outcomes go to an audit list with reason codes. Trade ids are now deterministic.
- Implemented `strategies.replay`: candles are delivered at interval end, events at their timestamp; out-of-order input is rejected; the live worker path is reused.
- Limits: S01 is not registered or started anywhere. The `option_chain` and `quote` event producers do not exist (live feed is LTP-only), the audit log is not persisted, and open positions are not recovered after restart. Historical backtests cannot select contracts until historical Greeks and quotes exist.
- Local run: Ruff passed, 224 tests passed.


### 2026-12-10 — S01 risk values and filter request
- User decisions: S01 paper capital INR 2,00,000; 2 lots per trade; 3 trades per day; cooldown 5 minutes; maximum loss INR 4,000 per trade; reward-to-risk between 1:2 and 1:3; entry, stop and target from option premium.
- Implemented the per-trade loss cap (stop distance x quantity + entry and exit fees > INR 4,000 => skip) and `strategies.s01_config` holding every approved value, with a test that pins them.
- User asked for an OI, market regime and direction filter. A concrete proposal (ADX(14) on spot 15m with 20/25 bands mapping to no trade / 1:2 / 1:3; spot above a rising 15m EMA(21); put vs call OI change within ATM +/- 5 strikes plus PCR >= 1.0) is in the S01 plan document, awaiting approval. Not coded.
- Local run: Ruff passed, 227 tests passed.


### 2026-12-10 — S01 regime, direction and OI filter
- User approved the proposed filter: ADX(14) on spot 15m with bands 20/25 (no trade / 1:2 / 1:3); direction from spot 15m close vs a rising or falling EMA(21); OI change since the session baseline within ATM +/- 5 strikes plus PCR (OI) 1.0, mirrored for shorts.
- Implemented Wilder `ADX` in `indicators` (ready on the 28th candle; checked against an independent whole-series reference) and `strategies.s01_filter.S01EntryFilter`, wired into `S01Strategy`. The filter result sets each trade's reward-to-risk.
- Conservative choices: 15m candle must end at or before the confirmation close and within 15 minutes of it; OI baseline only from a snapshot received by 09:20 IST, otherwise no trades that day; missing OI on any window strike fails the gate. The chain `oi` field name is assumed until a live sample confirms it.
- Local run: Ruff passed, 252 tests passed.


### 2026-12-10 — S01 live paper data path
- User asked to plan and implement live data for S01. The INDstocks option-chain docs show each leg carries `security_id`, `oi`, `previous_oi`, `top_bid_price`, `top_ask_price`, `iv` and `greeks.delta` with no timestamp; chain and quote APIs allow 5 requests/second. No access to the user's separate local repo was needed.
- Chain poller events now carry `kind: option_chain` and the full expiry list, and use the nearest expiry on or after today (previously the first listed). `parse_chain` reads the documented fields; a missing, zero or crossed book is treated as no quote.
- S01 takes delta, OI and the selected leg's top bid/ask from the chain snapshot: entry at the top ask of the first valid snapshot after the close (within 30 s), exits on the held leg's top bid. The chain `security_id` must match the instrument master.
- Added `MergedMarketDataProvider` (bounded, propagates source failures, closes all sources), the `strategy_audit` SQLite table, S01 warm-up from stored candles with replay-safe duplicate handling, `nifty_engine.paper_s01.run_paper_s01`, and `python main.py --paper-s01 [--max-events N]`.
- Known limits: chain snapshots persist at roughly 300 MB/day at a 2 s poll; slippage uses the existing 5 bps paper default; feed clocks differ (WebSocket provider time vs chain receive time); open positions are not recovered after a restart; not yet run against live data.
- Local run: Ruff passed, 270 tests passed.


### 2026-12-11 — First live S01 paper run, historical backfill and status line
- PR #7 merged with user approval. First live run (`--paper-s01 --max-events 300`, 14:33 IST) connected, chose expiry 2026-12-15, subscribed 82 option legs plus spot and exited cleanly; 300 events was only seconds of data, so no candles or trades were expected.
- Without stored history the ADX(14) 15m filter needs 28 candles (more than one 25-candle session). User approved a historical backfill.
- Implemented `nifty_engine.backfill`: documented INDstocks format (`ts` open time in epoch seconds, `o/h/l/c/v`, 09:15 IST grid, 7-day intraday window, 5 codes per call). Stores only fully ended, on-grid, in-session, OHLC-consistent candles; never overwrites stored candles; reports missing codes and failed requests without stopping. Runs before warm-up in `--paper-s01`.
- The NIFTY index scrip code for historical candles is not documented. The first live run (2026-12-11) showed `NSE_40000001` returns nothing. The runner now tries `NIDX_40000001`, `NIDX_26000`, `NSE_40000001`, `NSE_26000` one at a time and accepts a code only if its latest completed 15m close is within 1% of the option chain's `underlying_ltp`. If none match, spot backfill is skipped (spot warms from live candles) and each attempt is printed. `NIFTY_HISTORICAL_SCRIP` replaces the candidate list with one code, still price-checked.
- Added a once-a-minute status line (ticks, chain snapshots, setup/filter readiness, warm option ATR, position). Updated the startup banner.
- Known limit: after a mid-session start, the first live candle for the current interval is built from ticks seen since start only (pre-existing active-candle restart limitation).
- Local run: Ruff passed, 287 tests passed.
- Live check after PR #9: `NIDX_40000001` matched the chain's spot (367 spot 5m and 121 spot 15m candles stored). Setups, the filter and all 82 option ATRs were ready at start.


### 2026-12-11 — Restart recovery, raw-data retention, proposed market-based stop
- User approved three follow-ups: restart recovery, a market-based ATR stop, and limiting storage growth.
- Restart recovery: every simulated entry and exit is saved to `paper_trades`. On start, today's open trade, closed trades (cooldown) and trade count are restored. An open trade from an earlier day has no recorded exit, so it is printed as UNRESOLVED and never closed at an invented price.
- Storage: raw ticks (about 9,000 per minute with 82 legs) and chain snapshots are the growth. `RAW_EVENT_RETENTION_DAYS` deletes them after N days at startup. Candles, trades and the audit log are never deleted. User chose 7 days (2026-12-11), so that is the default; `RAW_EVENT_RETENTION_DAYS=all` keeps everything. A STORAGE line prints the database size.
- Market-based stop: PROPOSED only, not adopted. The rule compares spot 15m ATR(14) with its median over the last 125 candles: below 0.8x gives 1.25x option ATR, 0.8 to 1.2x gives 1.5x, above 1.2x gives 2.0x. The Rs 4,000 cap still applies. The live run still uses the fixed 1.5x. `python main.py --compare-s01-stops DATE[:DATE]` replays recorded sessions (stored ticks and chain snapshots) with both rules and prints trades and net P&L. The rule is adopted only with user approval after comparing.


### 2026-12-12 — S01 option volume confirmation and liquidity-sweep filter
- User approved a volume confirmation: the selected ITM option's 5m signal (confirmation) candle must have volume of at least 1.5x the average of its previous 20 completed 5m candles, otherwise the entry is skipped and logged. Multiplier and lookback are config values (`approved_volume_config`).
- Data finding: live candles are built from LTP ticks and have no volume. The only volume source is the INDstocks historical 5m candles (`v`). When a setup reaches contract selection, the runner fetches the selected contract's 5m history (7 days, one request, retried every 3 s until the 30 s entry deadline) and stores the response as an `option_volume` event. The entry waits for the volume check; a quote before it never fills. Unverified: how quickly the provider publishes the just-closed candle. If it is slower than 30 s, entries are skipped with `NO_VOLUME_IN_TIME`.
- Fail closed: missing or unknown volume, fewer than 20 earlier candles, or a zero average skips the entry. Intervals with no trades have no candle and are not counted as zero; earlier sessions count when today has fewer than 20.
- User approved a liquidity-sweep filter (on by default, `S01_SWEEP_FILTER=off` turns it off): skip a LONG when the spot signal candle's high went above the previous session's high or today's high so far and it closed at or below that level; SHORT mirrors on the lows. A missing signal candle, no earlier candle today, or an incomplete previous session (fewer than 75 5m candles) skips the entry.
- `python main.py --compare-s01-sweep DATE[:DATE]` replays recorded sessions with the sweep filter off and on. Days recorded before this change have no `option_volume` events, so they replay with the volume rule off and the output says so.


### 2026-12-16 — S01 completion plan
- User asked to finish S01. Chose: test NIFTY futures volume as the VWAP source; keep ITM only with delta > 0.62 (pick among eligible strikes unchanged: closest to 0.62).
- Added `--check-futures-vwap` (read-only futures volume, session VWAP and publish-lag check).
- Added the end-of-day `S01 SESSION SUMMARY` (printed and saved as `SESSION_SUMMARY`), cleaned outdated lines in the S01 doc, and wrote the S01 done bar into the strategy doc.
- PR #12 merged with user approval. User decided: VWAP source = NIFTY futures volume; strike pick = ITM with delta closest to 0.62 (confirmed); VWAP is report only (logged per setup, never a gate) until the comparisons justify a rule.


### 2026-12-17 — Strike chart must agree with the setup
- User asked whether S01 checks EMA/MACD on the selected strike as well as spot. It did not (spot only; option candles fed only ATR and volume). User chose a state check: at entry the selected option's 5m EMA(9) > EMA(21) and MACD line > signal, otherwise skip and log. Applies to CE (LONG) and PE (SHORT) alike, since S01 buys the option.


### 2026-12-17 — MACD removed from S01
- A LONG setup at 10:55 IST expired at 11:10 because spot MACD never confirmed. The user said "forget the MACD". Built as: the spot EMA 9/21 cross confirms on its own candle, and the strike check needs only EMA9 > EMA21. Config flag `require_macd` (False in the approved config). The user then clarified that MACD is not mandatory but is a booster: a trade where MACD also agrees counts as a stronger trade. Both MACD gates are dropped, and every trade is tagged `macd_booster` (spot and strike MACD both agree) for the summary and compare tools.


### 2026-12-17 — Rolling 30-minute OI baseline
- On the 2026-12-17 run S01 started late, so the OI baseline (first chain snapshot by 09:20 IST) never existed and two confirmed setups were skipped with `FILTER_OI_NO_BASELINE`. The user asked why S01 needs the 09:20 snapshot when it could compare with OI from the last 30 minutes, and approved the change.
- Built: the OI change (ATM +/- 5 strikes, put added vs call added) is now measured against the newest chain snapshot of the same IST session received at least 30 minutes earlier (`oi_lookback`). PCR and the LONG/SHORT rules are unchanged.
- Fail closed: no snapshot 30 minutes old yet, a snapshot older than 35 minutes (`oi_lookback_tolerance`, 5 minutes, a conservative default chosen by Claude so a feed gap cannot pass hours-old OI off as the 30-minute change), or OI from a previous session -> `OI_NO_BASELINE`.
- Restart: on start the runner feeds back chain snapshots recorded in the last 35 minutes, so a restart only waits for whatever history is missing.
