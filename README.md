# Multi-Strategy NIFTY Paper Trading Engine

Local-first Python application for Windows + VS Code terminal. Five independent NIFTY-options strategy workers are planned, with isolated decisions, paper positions, risk budgets, and audit logs.

**Hard safety boundary:** paper trading only. This repository contains no broker order placement, modification, or cancellation implementation.

## Project continuation and handoff

The master continuation document is **[PROJECT_HANDOFF.md](PROJECT_HANDOFF.md)**. Read it first when continuing in a new chat.

Detailed strategy specifications and unresolved decisions:
1. [Strategy 01 — VWAP + EMA + MACD](docs/strategies/STRATEGY_01_VWAP_EMA_MACD.md)
2. [Strategy 02 — Pure Price Action](docs/strategies/STRATEGY_02_PURE_PRICE_ACTION.md)
3. [Strategy 03 — CPR + Camarilla](docs/strategies/STRATEGY_03_CPR_CAMARILLA.md)
4. [Strategy 04 — Option Selling + Hedging](docs/strategies/STRATEGY_04_OPTION_SELLING_HEDGING.md)
5. [Strategy 05 — OTM Gamma Blast + Late-Session](docs/strategies/STRATEGY_05_OTM_GAMMA_LATE_SESSION.md)

The [Project Decision and Progress Log](docs/PROJECT_DECISION_LOG.md) records user requirements, decisions, progress, validation and open questions.

## Requirements
- Windows 10/11
- Python 3.11+
- Git
- VS Code (Python extension recommended)

## Setup (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

If PowerShell blocks activation, run this for the current terminal only:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## INDmoney / INDstocks market data

The application uses documented INDstocks read-only market-data endpoints. It reads option-chain snapshots, expiries, instrument master and historical candles. The adapter uses GET requests only.

1. Copy the sample environment file:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Generate an API access token from the INDstocks dashboard and put it in the local `.env` as `INDSTOCKS_ACCESS_TOKEN`.
3. Verify token and NIFTY option-chain access:
   ```powershell
   python main.py --check-data
   ```

Access tokens expire at 07:00 IST the following day. Refresh the local token from the dashboard when needed. Never paste tokens into chat, commit `.env`, or add broker order credentials.

**Validation note (2026-12-02):** user's Windows machine successfully installed dependencies, passed Ruff, passed all 20 tests, and retrieved one NIFTY REST option-chain snapshot (expiry 2026-12-08, spot LTP 25568.75, 41 strike rows). This verifies a REST snapshot connection only. It does not yet verify continuous WebSocket streaming, source timestamps, instrument mapping or stale-feed safeguards.

The option-chain response does not document a source timestamp. The adapter records local receive time separately and must not treat it as an exchange timestamp. A read-only LTP WebSocket client is now implemented, but its live connection still needs local validation. The official guide documents the LTP envelope timestamp in epoch milliseconds; it does not establish that this is the exchange trade time. Quote-mode payload structure remains undocumented in the page reviewed, so the client deliberately uses LTP mode only.

## Run the safe startup check
```powershell
python main.py
```

The default command remains safely idle. It does not start strategies or simulate a trade.

## S01 dashboard (read-only)
While `python main.py --paper-s01` runs, open a second terminal and run:
```powershell
python main.py --dashboard
```
Then open http://127.0.0.1:8050/ . It reads `data/trading.sqlite3` read-only and refreshes every 5 seconds: net and open P&L, trades, skip reasons, the strategy log and NIFTY 5-minute candles with entry/exit markers. It never calls INDstocks and has no order path. Use `--dashboard-port` to change the port and the session picker to view past days.

## Tests
```powershell
ruff check .
pytest -q
```

## Current implementation status
- Backend foundation: configuration, independent worker queues, risk gate, paper-fill simulator, SQLite audit store.
- INDstocks read-only adapter: expiry discovery, option-chain snapshots, instrument master CSV, historical candle retrieval, bounded polling and credential-error handling.
- Five individual strategy handoffs are documented; strategy signal engines are not implemented yet.
- Still pending: WebSocket feed, source-time/freshness verification, instrument mapping, complete position lifecycle, portfolio risk aggregation, historical replay/backtesting and three-month reporting.
- Do not use this research scaffold for live trading or as a recommendation to trade.
