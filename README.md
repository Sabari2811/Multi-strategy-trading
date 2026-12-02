# Multi-Strategy NIFTY Paper Trading Engine

Local-first Python application for Windows + VS Code terminal. Five independent NIFTY-options strategy workers are planned, with isolated decisions, paper positions, risk budgets, and audit logs.

**Hard safety boundary:** paper trading only. This repository contains no broker order placement, modification, or cancellation implementation.

See [PROJECT_HANDOFF.md](PROJECT_HANDOFF.md) for strategy specifications, known unresolved rules, architecture principles, and development workflow.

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
The application uses the documented INDstocks read-only market-data API. It reads the option chain, expiries, instrument master, and historical candles. The data adapter contains GET-only requests.

1. Copy the sample environment file:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Generate an API access token from your INDstocks dashboard and put it in the local `.env` as `INDSTOCKS_ACCESS_TOKEN`.
3. Verify the token and NIFTY option-chain access:
   ```powershell
   python main.py --check-data
   ```

Access tokens expire at 07:00 IST the following day. Refresh the local token from the dashboard when needed. Never paste tokens into chat, commit `.env`, or add broker order credentials.

The data adapter currently uses the REST option-chain endpoint for a controlled polling snapshot. The API option-chain response does not document a source timestamp; the application records the local receive time separately and must not treat it as an exchange timestamp. WebSocket price streaming and full live-feed freshness validation are a later integration step.

## Run the safe startup check
```powershell
python main.py
```
The default command remains safely idle. It does not start strategies or simulate a trade.

## Tests
```powershell
ruff check .
pytest -q
```

## Current implementation status
- Backend foundation: configuration, independent worker queues, risk gate, paper-fill simulator, and SQLite audit store.
- INDstocks read-only adapter: expiry discovery, NIFTY option-chain snapshots, instrument master CSV, historical candle retrieval, bounded polling, and credential-error handling.
- Still pending: WebSocket price feed, source-time/freshness verification, five strategy signal engines, position lifecycle, portfolio risk aggregation, historical replay/backtesting, and three-month reporting.
- Do not use this research scaffold for live trading or financial decisions.
