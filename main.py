"""Local terminal entry point. Safe idle until a market-data adapter is configured."""

from nifty_engine.config import AppConfig, TradingMode


def main() -> int:
    config = AppConfig(mode=TradingMode.PAPER)
    print("=" * 68)
    print(" NIFTY MULTI-STRATEGY ENGINE | PAPER MODE")
    print("=" * 68)
    print(f"Environment : local")
    print(f"Mode        : {config.mode.value}")
    print(f"Timezone    : {config.timezone}")
    print("Execution   : simulated only; broker order APIs are not implemented")
    print("Strategies  : 5 specifications registered; implementation pending")
    print("Market data : not configured")
    print("")
    print("SAFE IDLE: configure and validate a market-data provider before replay.")
    print("No orders have been sent. No trades have been simulated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
