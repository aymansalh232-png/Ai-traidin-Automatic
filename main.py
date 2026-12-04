from strategy import AymanTraderBTC


def main():

    print("=" * 40)
    print("       AYMAN TRADER BTC")
    print("=" * 40)

    bot = AymanTraderBTC(
        risk_percent=0.5,
        max_daily_trades=3,
        min_score=7,
        contract_size=1
    )

    print("[OK] Strategy loaded")
    print("[OK] Risk engine loaded")
    print("[OK] Market analysis engines loaded")

    print("-" * 40)
    print("Symbol: BTCUSD")
    print("Timeframes: 1H / 15M / 5M / 1M")
    print("Maximum trades per day: 3")
    print("Risk per trade: 0.5%")
    print("-" * 40)

    print("System ready.")
    print("Waiting for market data...")


if __name__ == "__main__":
    main()
