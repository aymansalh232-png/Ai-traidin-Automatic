import yfinance as yf
import pandas as pd


class BTCDataFeed:

    def __init__(self, symbol="BTC-USD"):
        self.symbol = symbol

    def get_data(self, interval, period):

        try:
            data = yf.download(
                tickers=self.symbol,
                interval=interval,
                period=period,
                progress=False,
                auto_adjust=True
            )

            if data.empty:
                raise ValueError(
                    f"No data available for {interval}"
                )

            # Handle multi-index columns
            if isinstance(data.columns, pd.MultiIndex):
                data.columns = data.columns.get_level_values(0)

            data.columns = [
                str(col).lower()
                for col in data.columns
            ]

            required = [
                "open",
                "high",
                "low",
                "close"
            ]

            data = data.dropna(
                subset=required
            )

            return data

        except Exception as error:

            print(
                f"Data error ({interval}): {error}"
            )

            return None

    def get_all_timeframes(self):

        print("Downloading BTC historical data...")

        data = {

            "1H": self.get_data(
                "1h",
                "730d"
            ),

            "15M": self.get_data(
                "15m",
                "60d"
            ),

            "5M": self.get_data(
                "5m",
                "60d"
            ),

            "1M": self.get_data(
                "1m",
                "7d"
            )

        }

        for timeframe, df in data.items():

            if df is None:
                print(f"{timeframe}: FAILED")
            else:
                print(
                    f"{timeframe}: {len(df)} candles"
                )

        return data


if __name__ == "__main__":

    feed = BTCDataFeed()

    candles = feed.get_all_timeframes()

    for timeframe, df in candles.items():

        if df is not None:

            df.to_csv(
                f"BTCUSD_{timeframe}.csv"
            )

    print("Download completed.")
