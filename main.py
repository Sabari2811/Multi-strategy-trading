"""Local terminal entry point for the paper-only NIFTY research engine."""

import argparse
import asyncio
import os

from dotenv import load_dotenv

from nifty_engine.indstocks import IndstocksError, IndstocksMarketDataProvider


async def check_market_data() -> int:
    token = os.getenv("INDSTOCKS_ACCESS_TOKEN", "").strip()
    if not token:
        print("ERROR: INDSTOCKS_ACCESS_TOKEN is missing from your local .env file.")
        return 2

    provider = IndstocksMarketDataProvider(
        token,
        base_url=os.getenv("INDSTOCKS_BASE_URL", "https://api.indstocks.com"),
        underlying=os.getenv("NIFTY_UNDERLYING", "NIFTY"),
        underlying_scrip=os.getenv("NIFTY_UNDERLYING_SCRIP", "40000001"),
        poll_interval_seconds=float(os.getenv("INDSTOCKS_POLL_INTERVAL_SECONDS", "2")),
        strike_count=int(os.getenv("INDSTOCKS_STRIKE_COUNT", "20")),
    )
    try:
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
    except IndstocksError as exc:
        print(f"MARKET-DATA CHECK FAILED: {exc}")
        print("No strategy was started and no order was sent.")
        return 1


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="NIFTY multi-strategy paper research engine")
    parser.add_argument(
        "--check-data",
        action="store_true",
        help="verify the INDstocks token and fetch one NIFTY option-chain snapshot",
    )
    args = parser.parse_args()

    print("=" * 68)
    print(" NIFTY MULTI-STRATEGY ENGINE | PAPER MODE")
    print("=" * 68)
    print("Execution : simulated only; broker order APIs are not implemented")
    print("Strategies: five isolated workers are planned; signal rules are still being built")
    if args.check_data:
        return asyncio.run(check_market_data())

    token_present = bool(os.getenv("INDSTOCKS_ACCESS_TOKEN", "").strip())
    print(f"Market data: {'token configured' if token_present else 'not configured'}")
    print()
    print("SAFE IDLE: run 'python main.py --check-data' to verify read-only market data.")
    print("No strategies are running. No orders have been sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
