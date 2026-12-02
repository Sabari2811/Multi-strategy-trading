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
- Strategy 01: 5-minute VWAP, EMA(9), EMA(21), MACD(12,26,9); sequential cross confirmation within three completed candles; option-premium ATR(14) stop; target 1:3. ATR multiplier and indicator source are not finalized.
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
1. Run `python main.py --check-stream` locally during market hours to verify WebSocket authentication and one live NIFTY index LTP tick.
2. Verify live `source=fno` instrument master, NIFTY option scrip codes, expiry, strike, lot size and symbol mapping.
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
