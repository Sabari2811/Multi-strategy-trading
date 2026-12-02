# Multi-strategy NIFTY Paper Trading Engine

Local-first Python application for Windows + VS Code terminal. Five independent NIFTY-options strategy workers are planned, with isolated decisions, paper positions, risk budgets, and audit logs.

**Hard safety boundary:** paper trading only. This repository does not implement broker order placement, modification, or cancellation.

See [PROJECT_HANDOFF.md](PROJECT_HANDOFF.md) for strategy specifications, known unresolved rules, architecture principles, and development workflow.

## Requirements
- Windows 10/11
- Python 3.11+
- Git
- VS Code (Python extension recommended)

## Setup (PowerShell)
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

If PowerShell blocks activation, run this for the current terminal only:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## Run the safe startup check
```powershell
python main.py
```

The current entry point prints configuration and remains safely idle because a market-data provider and final strategy rules have not yet been configured. It does not submit or simulate an order.

## Tests
```powershell
ruff check .
pytest -q
```

## Configuration and secrets
Copy `.env.example` to `.env` only when a supported market-data adapter is selected. Never commit `.env`, API secrets, or account credentials. No broker order-placement credentials are required or supported.

## Current implementation status
- Initial configuration, domain models, isolated worker fan-out, risk gate, paper-fill simulator, and SQLite audit store are scaffolded.
- Strategy logic, production market-data adapter, complete position lifecycle, and historical replay/backtesting are not implemented yet.
- Do not use this scaffold for live trading.
