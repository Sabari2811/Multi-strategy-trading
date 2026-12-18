"""Local terminal entry point for the paper-only NIFTY research engine."""

import argparse
import asyncio
import os

from dotenv import load_dotenv

from nifty_engine.indstocks import (
    IndstocksError,
    IndstocksMarketDataProvider,
    filter_nifty_option_contracts,
    select_nearest_nifty_option_pair,
)
from nifty_engine.indstocks_ws import (
    IndstocksPriceWebSocket,
    IndstocksWebSocketError,
    websocket_instrument_token,
)
from nifty_engine.market_data import MarketDataProvider


def make_provider() -> IndstocksMarketDataProvider:
    token = os.getenv("INDSTOCKS_ACCESS_TOKEN", "").strip()
    if not token:
        raise ValueError("INDSTOCKS_ACCESS_TOKEN is missing from your local .env file")
    return IndstocksMarketDataProvider(
        token,
        base_url=os.getenv("INDSTOCKS_BASE_URL", "https://api.indstocks.com"),
        underlying=os.getenv("NIFTY_UNDERLYING", "NIFTY"),
        underlying_scrip=os.getenv("NIFTY_UNDERLYING_SCRIP", "40000001"),
        poll_interval_seconds=float(os.getenv("INDSTOCKS_POLL_INTERVAL_SECONDS", "2")),
        strike_count=int(os.getenv("INDSTOCKS_STRIKE_COUNT", "20")),
    )


async def check_market_data() -> int:
    try:
        provider = make_provider()
        async with provider:
            expiry = await provider.get_next_expiry()
            chain = await provider.get_option_chain(expiry)
            print("INDSTOCKS MARKET-DATA CHECK | READ ONLY")
            print(f"Underlying  : {provider.underlying}")
            print(f"Expiry      : {expiry}")
            print(f"Spot LTP    : {chain.get('underlying_ltp', 'not supplied')}")
            print(f"Strike rows : {len(chain['strikes'])}")
            print("Execution   : PAPER ONLY; no broker order methods are present")
            print("Result      : market-data authentication and option-chain read succeeded")
        return 0
    except (IndstocksError, ValueError) as exc:
        print(f"MARKET-DATA CHECK FAILED: {exc}")
        print("No strategy was started and no order was sent.")
        return 1


async def check_fno_contracts() -> int:
    """Inspect the live NIFTY option-contract master; this sends no orders."""
    try:
        provider = make_provider()
        async with provider:
            expiry = await provider.get_next_expiry()
            chain = await provider.get_option_chain(expiry)
            spot = float(chain["underlying_ltp"])
            if spot <= 0:
                raise IndstocksError("option-chain underlying_ltp is not positive")
            rows = await provider.get_instruments("fno")
            contracts = filter_nifty_option_contracts(rows, expiry)
            lot_sizes = sorted({int(row["LOT_UNITS"]) for row in contracts})
            strikes = sorted({float(row["STRIKE_PRICE"]) for row in contracts})
            nearest_strikes = sorted(strikes, key=lambda strike: abs(strike - spot))[:3]
            selected = [row for row in contracts if float(row["STRIKE_PRICE"]) in nearest_strikes]
            print("INDSTOCKS NIFTY F&O MASTER CHECK | READ ONLY")
            print(f"Expiry          : {expiry}")
            print(f"Option contracts: {len(contracts)}")
            print(f"Underlying LTP  : {spot}")
            print(f"Lot size(s)     : {', '.join(map(str, lot_sizes))}")
            print("Nearest contracts (master mapping only; not a trade recommendation):")
            for row in selected:
                ws_token = websocket_instrument_token("fno", row["EXCH"], row["SECURITY_ID"])
                print(
                    f"  {row['TRADING_SYMBOL']} | {row['OPTION_TYPE']} "
                    f"| strike {row['STRIKE_PRICE']} | lot {row['LOT_UNITS']} "
                    f"| security {row['SECURITY_ID']} | WS {ws_token}"
                )
            print("Result          : NIFTY option IDs and contract metadata validated")
            print("Execution       : no strategy or broker order was started")
        return 0
    except (IndstocksError, ValueError, KeyError, TypeError) as exc:
        print(f"F&O MASTER CHECK FAILED: {exc}")
        print("No strategy was started and no order was sent.")
        return 1


async def check_fno_market_stream(timeout_seconds: float = 30.0) -> int:
    """Require fresh read-only LTP ticks for a verified NIFTY CE/PE pair."""
    stream = None
    received = {}
    token_to_contract = {}
    try:
        provider = make_provider()
        async with provider:
            expiry = await provider.get_next_expiry()
            chain = await provider.get_option_chain(expiry)
            spot = float(chain["underlying_ltp"])
            rows = await provider.get_instruments("fno")
            contracts = filter_nifty_option_contracts(rows, expiry)
            call, put = select_nearest_nifty_option_pair(contracts, spot)
            selected = (call, put)
            tokens = [
                websocket_instrument_token("fno", row["EXCH"], row["SECURITY_ID"])
                for row in selected
            ]
            token_to_contract = {token: row for token, row in zip(tokens, selected, strict=True)}
            stream_client = IndstocksPriceWebSocket(
                os.getenv("INDSTOCKS_ACCESS_TOKEN", ""),
                tokens,
                url=os.getenv(
                    "INDSTOCKS_WS_URL",
                    "wss://ws-prices.indstocks.com/api/v1/ws/prices",
                ),
                max_age_seconds=float(os.getenv("INDSTOCKS_WS_MAX_AGE_SECONDS", "5")),
            )
            stream = stream_client.stream()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_seconds
            while len(received) < len(tokens):
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError
                event = await asyncio.wait_for(anext(stream), timeout=remaining)
                if event.instrument in token_to_contract:
                    received[event.instrument] = event

            print("INDSTOCKS NIFTY F&O WEBSOCKET CHECK | READ ONLY")
            print(f"Expiry       : {expiry}")
            print(f"Underlying   : {spot}")
            print(f"Strike       : {call['STRIKE_PRICE']}")
            for token in tokens:
                event = received[token]
                contract = token_to_contract[token]
                print(
                    f"{contract['OPTION_TYPE']} {contract['TRADING_SYMBOL']} | "
                    f"{token} | LTP {event.payload['ltp']} | "
                    f"timestamp {event.payload['provider_timestamp_ms']}"
                )
            print("Result       : fresh LTP received for both CE and PE contracts")
            print("Execution    : no strategy or broker order was started")
        return 0
    except TimeoutError:
        missing = [token for token in token_to_contract if token not in received]
        print(f"F&O WEBSOCKET CHECK TIMED OUT after {timeout_seconds:.0f}s")
        print(f"Ticks received: {len(received)}/{len(token_to_contract)}")
        print(f"Missing tokens: {', '.join(missing) if missing else 'selection/connection not completed'}")
        print("No strategy was started and no order was sent.")
        return 1
    except (IndstocksError, IndstocksWebSocketError, ValueError, KeyError, TypeError) as exc:
        print(f"F&O WEBSOCKET CHECK FAILED: {exc}")
        print("No strategy was started and no order was sent.")
        return 1
    finally:
        if stream is not None:
            await stream.aclose()


async def check_market_stream(timeout_seconds: float = 20.0) -> int:
    """Verify one read-only NIFTY index LTP tick; run during market hours."""
    stream = None
    try:
        provider = make_provider()
        async with provider:
            index_rows = await provider.get_instruments("index")
            nifty_row = next(
                (
                    row for row in index_rows
                    if row.get("EXCH", "").strip().upper() == "NSE"
                    and row.get("SEGMENT", "").strip().upper() == "NIFTY 50"
                ),
                None,
            )
            if nifty_row is None or not nifty_row.get("SECURITY_ID", "").strip():
                raise IndstocksError("NIFTY 50 index token was not found in source=index instrument master")

            ws_token = websocket_instrument_token(
                "index", nifty_row["EXCH"], nifty_row["SECURITY_ID"]
            )
            stream_client = IndstocksPriceWebSocket(
                os.getenv("INDSTOCKS_ACCESS_TOKEN", ""),
                [ws_token],
                url=os.getenv(
                    "INDSTOCKS_WS_URL",
                    "wss://ws-prices.indstocks.com/api/v1/ws/prices",
                ),
                max_age_seconds=float(os.getenv("INDSTOCKS_WS_MAX_AGE_SECONDS", "5")),
            )
            stream = stream_client.stream()
            event = await asyncio.wait_for(anext(stream), timeout=timeout_seconds)
            print("INDSTOCKS WEBSOCKET CHECK | READ ONLY")
            print(f"Instrument  : {ws_token}")
            print(f"NIFTY LTP   : {event.payload['ltp']}")
            print(f"Feed time   : {event.payload['provider_timestamp_ms']} (epoch ms)")
            print(f"Received at : {event.payload['received_at']} (UTC)")
            print("Result      : one fresh LTP tick received; no strategy or order was started")
            return 0
    except TimeoutError:
        print(f"WEBSOCKET CHECK TIMED OUT: no fresh NIFTY LTP tick within {timeout_seconds:.0f}s.")
        print("Run during NSE market hours and check network/token access.")
        return 1
    except (IndstocksError, IndstocksWebSocketError, ValueError) as exc:
        print(f"WEBSOCKET CHECK FAILED: {exc}")
        print("No strategy was started and no order was sent.")
        return 1
    finally:
        if stream is not None:
            await stream.aclose()


async def run_paper_s01_live(max_events: int | None) -> int:
    """Run Strategy 01 in PAPER mode on live read-only data; no orders are sent."""
    from nifty_engine.paper_s01 import run_paper_s01
    from nifty_engine.storage import SQLiteAuditStore

    store = None
    strategy = None
    try:
        provider = make_provider()
        token = os.getenv("INDSTOCKS_ACCESS_TOKEN", "")

        feed = os.getenv("PRICE_FEED", "websocket").strip().lower()
        if feed not in ("websocket", "poll"):
            raise ValueError("PRICE_FEED must be websocket or poll")
        if feed == "poll":
            print("Price feed: REST LTP polling (WebSocket fallback); event time is local receive time")

        def price_stream(tokens: list[str]) -> MarketDataProvider:
            if feed == "poll":
                from nifty_engine.indstocks_poll import IndstocksPricePoller

                return IndstocksPricePoller(
                    provider.get_ltp_quotes,
                    tokens,
                    interval_seconds=float(os.getenv("INDSTOCKS_PRICE_POLL_SECONDS", "2")),
                )
            return IndstocksPriceWebSocket(
                token,
                tokens,
                url=os.getenv("INDSTOCKS_WS_URL", "wss://ws-prices.indstocks.com/api/v1/ws/prices"),
                max_age_seconds=float(os.getenv("INDSTOCKS_WS_MAX_AGE_SECONDS", "5")),
            )

        store = SQLiteAuditStore(os.getenv("DATABASE_PATH", "data/trading.sqlite3"))
        async with provider:
            strategy = await run_paper_s01(
                provider,
                price_stream,
                store,
                max_events=max_events,
                historical=provider,
                spot_history_code=os.getenv("NIFTY_HISTORICAL_SCRIP") or None,
                raw_retention_days=_retention_days(),
                sweep_filter=_sweep_filter_enabled(),
            )
        return 0
    except (IndstocksError, IndstocksWebSocketError, ValueError) as exc:
        print(f"S01 PAPER RUN STOPPED: {exc}")
        print("No order was sent; all S01 fills are simulated.")
        return 1
    finally:
        if strategy is not None:
            trades = strategy.position.closed_trades
            pnl = sum(trade.net_pnl_inr or 0.0 for trade in trades)
            print(f"S01 simulated trades closed: {len(trades)} | net P&L INR {pnl:.2f}")
        if store is not None:
            store.close()


async def compare_s01_stops(days: str, mode: str = "stops") -> int:
    """Replay recorded sessions with one rule off and on; prints a comparison.

    mode "stops": fixed 1.5x vs proposed volatility stop.
    mode "sweep": liquidity-sweep filter off vs on (fixed stop in both).
    """
    from datetime import date as date_type

    from nifty_engine.s01_compare import (
        RULES,
        SWEEP_RULES,
        format_results,
        replay_session,
        session_days,
    )
    from nifty_engine.storage import SQLiteAuditStore

    first, _, last = days.partition(":")
    try:
        start = date_type.fromisoformat(first)
        end = date_type.fromisoformat(last) if last else start
    except ValueError:
        print(f"--compare-s01-{mode} takes YYYY-MM-DD or YYYY-MM-DD:YYYY-MM-DD")
        return 2
    store = SQLiteAuditStore(os.getenv("DATABASE_PATH", "data/trading.sqlite3"))
    try:
        provider = make_provider()
        async with provider:
            master = await provider.get_instruments("fno")
        cache: dict[date_type, list[dict[str, str]]] = {}

        def contracts_for_expiry(value: date_type) -> list[dict[str, str]]:
            if value not in cache:
                try:
                    cache[value] = filter_nifty_option_contracts(master, value.isoformat())
                except (RuntimeError, ValueError):
                    cache[value] = []
            return cache[value]

        sweep_mode = mode == "sweep"
        labels = SWEEP_RULES if sweep_mode else RULES
        title = "S01 SWEEP FILTER COMPARISON" if sweep_mode else "S01 STOP COMPARISON"
        totals = [0.0, 0.0]
        for day in session_days(start, end):
            results = [
                replay_session(
                    store, day, contracts_for_expiry,
                    use_volatility_stop=False if sweep_mode else flag,
                    use_sweep_filter=flag if sweep_mode else _sweep_filter_enabled(),
                    label=labels[int(flag)],
                )
                for flag in (False, True)
            ]
            for line in format_results(day, results, title):
                print(line)
            totals = [totals[i] + results[i].net_pnl_inr for i in range(2)]
        print(f"TOTAL net P&L INR | {labels[0]} {totals[0]:.2f} | {labels[1]} {totals[1]:.2f}")
        return 0
    except (IndstocksError, ValueError) as exc:
        print(f"COMPARISON STOPPED: {exc}")
        return 1
    finally:
        store.close()


def _sweep_filter_enabled() -> bool:
    """S01_SWEEP_FILTER: "on" (default, user decision 2026-12-12) or "off"."""
    value = os.getenv("S01_SWEEP_FILTER", "on").strip().lower()
    if value not in ("on", "off"):
        raise ValueError("S01_SWEEP_FILTER must be on or off")
    return value == "on"


async def check_futures_vwap(measure_lag: bool = True) -> int:
    """Read-only: is NIFTY futures 5m volume usable for VWAP, and how fast is it published?"""
    from datetime import UTC, datetime, timedelta

    from nifty_engine.backfill import parse_candles
    from nifty_engine.futures_vwap import (
        format_reports,
        nearest_nifty_future,
        publish_lag_seconds,
        session_reports,
    )
    from nifty_engine.indicators import IST

    try:
        provider = make_provider()
        async with provider:
            now = datetime.now(UTC)
            future = nearest_nifty_future(await provider.get_instruments("fno"), now.astimezone(IST).date())
            if future is None:
                print("FUTURES VWAP CHECK: no NSE NIFTY FUTIDX contract found in the F&O master")
                return 1
            code = f"NFO_{future['SECURITY_ID'].strip()}"
            symbol = f"{future.get('TRADING_SYMBOL', '').strip()} ({code})"
            start_ms = int((now - timedelta(days=7)).timestamp() * 1000)
            data = await provider.get_historical_candles(
                [code], "5minute", start_ms, int(now.timestamp() * 1000)
            )
            entry = data.get(code) if isinstance(data, dict) else None
            candles, skipped = parse_candles(
                entry.get("candles") if isinstance(entry, dict) else None, code, "5m", now
            )
            for line in format_reports(symbol, session_reports(candles)):
                print(line)
            if skipped:
                print(f"  {skipped} rows skipped (off-session, unfinished or malformed)")

            local = now.astimezone(IST)
            open_, close_ = local.replace(hour=9, minute=15, second=0, microsecond=0), \
                local.replace(hour=15, minute=25, second=0, microsecond=0)
            if not measure_lag or not open_ <= local < close_:
                print("  Publish lag: not measured (run during market hours, 09:15-15:25 IST)")
                return 0
            minutes = (local - open_).total_seconds() // 60
            boundary = open_ + timedelta(minutes=(minutes // 5 + 1) * 5)
            print(f"  Measuring publish lag for the candle closing at {boundary:%H:%M} IST "
                  "(polls every 2 s for up to 90 s)...")
            await asyncio.sleep(max(0.0, (boundary - datetime.now(IST)).total_seconds()))
            target = int((boundary - timedelta(minutes=5)).timestamp())
            seen = None
            deadline = boundary + timedelta(seconds=90)
            while datetime.now(IST) < deadline:
                window = int((boundary - timedelta(minutes=30)).timestamp() * 1000)
                data = await provider.get_historical_candles(
                    [code], "5minute", window, int(datetime.now(UTC).timestamp() * 1000)
                )
                rows = (data.get(code) or {}).get("candles") if isinstance(data, dict) else None
                if any(isinstance(r, dict) and r.get("ts") == target for r in rows or []):
                    seen = datetime.now(IST)
                    break
                await asyncio.sleep(2.0)
            lag = publish_lag_seconds(boundary, seen)
            print("  Publish lag: candle not published within 90 s" if lag is None
                  else f"  Publish lag: {lag:.1f} s after the candle closed")
        return 0
    except (IndstocksError, ValueError) as exc:
        print(f"FUTURES VWAP CHECK FAILED: {exc}")
        return 1


def _retention_days() -> int | None:
    """RAW_EVENT_RETENTION_DAYS: default 7 (user decision 2026-12-11); "all" keeps everything."""
    value = os.getenv("RAW_EVENT_RETENTION_DAYS", "7").strip().lower()
    if value == "all":
        return None
    return int(value)


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="NIFTY multi-strategy paper research engine")
    parser.add_argument(
        "--check-data",
        action="store_true",
        help="verify the INDstocks token and fetch one NIFTY option-chain snapshot",
    )
    parser.add_argument(
        "--check-fno",
        action="store_true",
        help="validate NIFTY option contract IDs and metadata from the read-only F&O master",
    )
    parser.add_argument(
        "--check-stream",
        action="store_true",
        help="subscribe to the read-only NIFTY index LTP WebSocket and wait for one tick",
    )
    parser.add_argument(
        "--check-fno-stream",
        action="store_true",
        help="require fresh read-only LTP ticks for a verified NIFTY CE/PE pair",
    )
    parser.add_argument(
        "--paper-s01",
        action="store_true",
        help="run Strategy 01 in PAPER mode on live read-only data (simulated fills only)",
    )
    parser.add_argument(
        "--compare-s01-stops",
        metavar="DATE[:DATE]",
        default=None,
        help="replay recorded sessions with the fixed 1.5x and the proposed volatility stop",
    )
    parser.add_argument(
        "--compare-s01-sweep",
        metavar="DATE[:DATE]",
        default=None,
        help="replay recorded sessions with the S01 liquidity-sweep filter off and on",
    )
    parser.add_argument(
        "--check-futures-vwap",
        action="store_true",
        help="read-only: check NIFTY futures 5m volume for VWAP and its publish lag",
    )
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="serve a read-only local S01 dashboard from the paper run's database",
    )
    parser.add_argument(
        "--dashboard-port",
        type=int,
        default=8050,
        help="port for --dashboard on 127.0.0.1 (default: 8050)",
    )
    parser.add_argument(
        "--max-events",
        type=int,
        default=None,
        help="stop --paper-s01 after this many market events (default: run until Ctrl+C)",
    )
    parser.add_argument(
        "--fno-stream-timeout",
        type=float,
        default=30.0,
        help="seconds to wait for both NIFTY option ticks (default: 30)",
    )
    parser.add_argument(
        "--stream-timeout",
        type=float,
        default=20.0,
        help="seconds to wait for the first WebSocket tick (default: 20)",
    )
    args = parser.parse_args()

    print("=" * 68)
    print(" NIFTY MULTI-STRATEGY ENGINE | PAPER MODE")
    print("=" * 68)
    print("Execution : simulated only; broker order APIs are not implemented")
    print("Strategies: S01 runs in paper mode via --paper-s01; S02-S05 are not built yet")
    selected_checks = sum(
        (args.check_data, args.check_fno, args.check_stream, args.check_fno_stream,
         args.paper_s01, args.compare_s01_stops is not None,
         args.compare_s01_sweep is not None, args.check_futures_vwap, args.dashboard)
    )
    if selected_checks > 1:
        parser.error("choose only one diagnostic check at a time")
    if args.dashboard:
        from nifty_engine.dashboard import serve_dashboard

        try:
            serve_dashboard(os.getenv("DATABASE_PATH", "data/trading.sqlite3"),
                            port=args.dashboard_port)
        except FileNotFoundError as exc:
            print(f"DASHBOARD: {exc}")
            return 1
        except KeyboardInterrupt:
            print("Dashboard stopped.")
        return 0
    if args.check_futures_vwap:
        return asyncio.run(check_futures_vwap())
    if args.compare_s01_stops is not None:
        return asyncio.run(compare_s01_stops(args.compare_s01_stops))
    if args.compare_s01_sweep is not None:
        return asyncio.run(compare_s01_stops(args.compare_s01_sweep, mode="sweep"))
    if args.paper_s01:
        if args.max_events is not None and args.max_events < 1:
            parser.error("--max-events must be positive")
        try:
            return asyncio.run(run_paper_s01_live(args.max_events))
        except KeyboardInterrupt:
            print("S01 paper run stopped by user. No orders were sent.")
            return 0
    if args.check_data:
        return asyncio.run(check_market_data())
    if args.check_fno:
        return asyncio.run(check_fno_contracts())
    if args.check_fno_stream:
        if args.fno_stream_timeout <= 0:
            parser.error("--fno-stream-timeout must be positive")
        return asyncio.run(check_fno_market_stream(args.fno_stream_timeout))
    if args.check_stream:
        if args.stream_timeout <= 0:
            parser.error("--stream-timeout must be positive")
        return asyncio.run(check_market_stream(args.stream_timeout))

    token_present = bool(os.getenv("INDSTOCKS_ACCESS_TOKEN", "").strip())
    print(f"Market data: {'token configured' if token_present else 'not configured'}")
    print()
    print("SAFE IDLE: use --check-data, --check-fno, --check-stream, or --check-fno-stream for read-only diagnostics.")
    print("Use --paper-s01 to run Strategy 01 in PAPER mode on live read-only data.")
    print("No strategies are running. No orders have been sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
