import pandas as pd
import numpy as np
from dataclasses import dataclass


@dataclass
class StrategyConfig:
    risk_percent: float = 0.5
    max_daily_trades: int = 3
    min_score: int = 7
    max_spread_atr: float = 0.15
    atr_sl_multiplier: float = 1.5
    reward_ratio: float = 2.0


class AymanTraderBTC:
    """
    Initial BTCUSD multi-timeframe strategy.
    Input data must contain CLOSED candles only.
    Verify broker contract size, volume units, spread units, fees and slippage
    before any live trading. This code does not guarantee profitability.
    """

    def __init__(
        self,
        risk_percent=0.5,
        max_daily_trades=3,
        min_score=7,
        contract_size=1
    ):
        self.config = StrategyConfig(
            risk_percent=risk_percent,
            max_daily_trades=max_daily_trades,
            min_score=min_score
        )
        self.contract_size = contract_size

    # =====================================
    # 1. DATA VALIDATION
    # =====================================

    def prepare_data(self, df):
        if not isinstance(df, pd.DataFrame):
            raise TypeError("Input must be a pandas DataFrame")

        required = ["open", "high", "low", "close"]
        if not all(col in df.columns for col in required):
            raise ValueError("Missing OHLC columns")

        data = df.copy()
        for col in required:
            data[col] = pd.to_numeric(data[col], errors="coerce")

        data = data.dropna(subset=required).reset_index(drop=True)

        if len(data) < 210:
            raise ValueError("At least 210 candles are required")

        invalid = (
            (data["high"] < data["low"])
            | (data["high"] < data["open"])
            | (data["high"] < data["close"])
            | (data["low"] > data["open"])
            | (data["low"] > data["close"])
        )
        if invalid.any():
            raise ValueError("Invalid OHLC candle data")

        return data

    # =====================================
    # 2. TECHNICAL INDICATORS
    # =====================================

    def calculate_indicators(self, df):
        df = self.prepare_data(df)

        df["EMA_20"] = df["close"].ewm(span=20, adjust=False).mean()
        df["EMA_50"] = df["close"].ewm(span=50, adjust=False).mean()
        df["EMA_200"] = df["close"].ewm(span=200, adjust=False).mean()

        delta = df["close"].diff()
        gain = delta.clip(lower=0)
        loss = -delta.clip(upper=0)

        avg_gain = gain.ewm(
            alpha=1 / 14, adjust=False, min_periods=14
        ).mean()
        avg_loss = loss.ewm(
            alpha=1 / 14, adjust=False, min_periods=14
        ).mean()

        rs = avg_gain / avg_loss.replace(0, np.nan)
        df["RSI"] = 100 - (100 / (1 + rs))

        df.loc[(avg_loss == 0) & (avg_gain > 0), "RSI"] = 100
        df.loc[(avg_gain == 0) & (avg_loss > 0), "RSI"] = 0
        df.loc[(avg_gain == 0) & (avg_loss == 0), "RSI"] = 50

        previous_close = df["close"].shift(1)
        true_range = pd.concat(
            [
                df["high"] - df["low"],
                (df["high"] - previous_close).abs(),
                (df["low"] - previous_close).abs(),
            ],
            axis=1,
        ).max(axis=1)

        df["ATR"] = true_range.ewm(
            alpha=1 / 14, adjust=False, min_periods=14
        ).mean()

        if "volume" in df.columns:
            df["VOLUME_MA"] = pd.to_numeric(
                df["volume"], errors="coerce"
            ).rolling(20).mean()
        else:
            df["VOLUME_MA"] = np.nan

        return df

    # =====================================
    # 3. TREND DETECTION ENGINE
    # =====================================

    def detect_trend(self, df):
        row = df.iloc[-1]

        bullish = (
            row["close"] > row["EMA_50"]
            and row["EMA_50"] > row["EMA_200"]
            and row["RSI"] > 50
        )
        bearish = (
            row["close"] < row["EMA_50"]
            and row["EMA_50"] < row["EMA_200"]
            and row["RSI"] < 50
        )

        if bullish:
            return {"direction": "BULLISH", "strength": 1}
        if bearish:
            return {"direction": "BEARISH", "strength": 1}
        return {"direction": "NEUTRAL", "strength": 0}

    # =====================================
    # 4. MARKET STRUCTURE ENGINE
    # =====================================

    def detect_market_structure(self, df):
        data = df.copy()
        window = 3

        data["SWING_HIGH"] = data["high"].rolling(
            window * 2 + 1, center=True
        ).apply(
            lambda x: float(x[window] == np.max(x)), raw=True
        )
        data["SWING_LOW"] = data["low"].rolling(
            window * 2 + 1, center=True
        ).apply(
            lambda x: float(x[window] == np.min(x)), raw=True
        )

        confirmed = data.iloc[:-window]
        highs = confirmed.loc[
            confirmed["SWING_HIGH"] == 1, "high"
        ]
        lows = confirmed.loc[
            confirmed["SWING_LOW"] == 1, "low"
        ]

        if len(highs) < 2 or len(lows) < 2:
            return {
                "structure": "RANGE",
                "bos": None,
                "choch": None,
            }

        previous_high = float(highs.iloc[-2])
        latest_high = float(highs.iloc[-1])
        previous_low = float(lows.iloc[-2])
        latest_low = float(lows.iloc[-1])
        close = float(data["close"].iloc[-1])

        bullish_structure = (
            latest_high > previous_high and latest_low > previous_low
        )
        bearish_structure = (
            latest_high < previous_high and latest_low < previous_low
        )

        bos = None
        choch = None

        if bullish_structure:
            structure = "BULLISH"
            if close > latest_high:
                bos = "BULLISH"
        elif bearish_structure:
            structure = "BEARISH"
            if close < latest_low:
                bos = "BEARISH"
        else:
            structure = "RANGE"

        if structure == "BULLISH" and close < latest_low:
            choch = "BEARISH"
        elif structure == "BEARISH" and close > latest_high:
            choch = "BULLISH"

        return {
            "structure": structure,
            "bos": bos,
            "choch": choch,
            "last_high": latest_high,
            "last_low": latest_low,
        }

    # =====================================
    # 5. LIQUIDITY SWEEP ENGINE
    # =====================================

    def detect_liquidity_sweep(self, df):
        candle = df.iloc[-1]
        previous = df.iloc[-51:-1]

        liquidity_high = float(previous["high"].max())
        liquidity_low = float(previous["low"].min())

        bullish_sweep = (
            candle["low"] < liquidity_low
            and candle["close"] > liquidity_low
        )
        bearish_sweep = (
            candle["high"] > liquidity_high
            and candle["close"] < liquidity_high
        )

        if bullish_sweep:
            return {"signal": "BULLISH", "level": liquidity_low}
        if bearish_sweep:
            return {"signal": "BEARISH", "level": liquidity_high}
        return {"signal": None, "level": None}

    # =====================================
    # 6. FAIR VALUE GAP ENGINE
    # =====================================

    def detect_fvg(self, df):
        if len(df) < 3:
            return None

        a = df.iloc[-3]
        c = df.iloc[-1]

        if c["low"] > a["high"]:
            return {
                "direction": "BULLISH",
                "bottom": float(a["high"]),
                "top": float(c["low"]),
                "size": float(c["low"] - a["high"]),
            }

        if c["high"] < a["low"]:
            return {
                "direction": "BEARISH",
                "bottom": float(c["high"]),
                "top": float(a["low"]),
                "size": float(a["low"] - c["high"]),
            }

        return None

    # =====================================
    # 7. ORDER BLOCK ENGINE
    # =====================================

    def detect_order_block(self, df):
        if len(df) < 10:
            return None

        atr = float(df["ATR"].iloc[-1])
        if not np.isfinite(atr) or atr <= 0:
            return None

        start = max(len(df) - 12, 0)
        for i in range(len(df) - 2, start, -1):
            candle = df.iloc[i]
            following = df.iloc[i + 1]
            movement = abs(following["close"] - candle["close"])

            if movement < atr * 1.2:
                continue

            if (
                candle["close"] < candle["open"]
                and following["close"] > candle["high"]
            ):
                return {
                    "direction": "BULLISH",
                    "bottom": float(candle["low"]),
                    "top": float(candle["open"]),
                }

            if (
                candle["close"] > candle["open"]
                and following["close"] < candle["low"]
            ):
                return {
                    "direction": "BEARISH",
                    "bottom": float(candle["open"]),
                    "top": float(candle["high"]),
                }

        return None

    # =====================================
    # 8. ENTRY ENGINE
    # =====================================

    def detect_entry(
        self,
        trend_1h,
        structure_15m,
        sweep_15m,
        fvg_5m,
        order_block_5m,
        df_1m,
    ):
        score_buy = 0
        score_sell = 0
        reasons_buy = []
        reasons_sell = []

        if trend_1h["direction"] == "BULLISH":
            score_buy += 2
            reasons_buy.append("1H bullish trend")
        elif trend_1h["direction"] == "BEARISH":
            score_sell += 2
            reasons_sell.append("1H bearish trend")

        if structure_15m["structure"] == "BULLISH":
            score_buy += 2
            reasons_buy.append("15M bullish structure")
        elif structure_15m["structure"] == "BEARISH":
            score_sell += 2
            reasons_sell.append("15M bearish structure")

        if structure_15m.get("bos") == "BULLISH":
            score_buy += 2
            reasons_buy.append("Bullish BOS")
        elif structure_15m.get("bos") == "BEARISH":
            score_sell += 2
            reasons_sell.append("Bearish BOS")

        if structure_15m.get("choch") == "BULLISH":
            score_buy += 2
            reasons_buy.append("Bullish CHOCH")
        elif structure_15m.get("choch") == "BEARISH":
            score_sell += 2
            reasons_sell.append("Bearish CHOCH")

        if sweep_15m["signal"] == "BULLISH":
            score_buy += 2
            reasons_buy.append("Bullish liquidity sweep")
        elif sweep_15m["signal"] == "BEARISH":
            score_sell += 2
            reasons_sell.append("Bearish liquidity sweep")

        if fvg_5m:
            if fvg_5m["direction"] == "BULLISH":
                score_buy += 1
                reasons_buy.append("Bullish FVG")
            elif fvg_5m["direction"] == "BEARISH":
                score_sell += 1
                reasons_sell.append("Bearish FVG")

        if order_block_5m:
            if order_block_5m["direction"] == "BULLISH":
                score_buy += 1
                reasons_buy.append("Bullish Order Block")
            elif order_block_5m["direction"] == "BEARISH":
                score_sell += 1
                reasons_sell.append("Bearish Order Block")

        candle = df_1m.iloc[-1]
        previous = df_1m.iloc[-2]

        bullish_candle = (
            candle["close"] > candle["open"]
            and candle["close"] > previous["high"]
        )
        bearish_candle = (
            candle["close"] < candle["open"]
            and candle["close"] < previous["low"]
        )

        if bullish_candle:
            score_buy += 2
            reasons_buy.append("1M bullish confirmation")
        if bearish_candle:
            score_sell += 2
            reasons_sell.append("1M bearish confirmation")

        rsi = float(df_1m["RSI"].iloc[-1])
        if 50 < rsi < 75:
            score_buy += 1
            reasons_buy.append("1M RSI bullish")
        elif 25 < rsi < 50:
            score_sell += 1
            reasons_sell.append("1M RSI bearish")

        if score_buy >= self.config.min_score and score_buy > score_sell:
            return {
                "direction": "BUY",
                "score": score_buy,
                "reasons": reasons_buy,
            }

        if score_sell >= self.config.min_score and score_sell > score_buy:
            return {
                "direction": "SELL",
                "score": score_sell,
                "reasons": reasons_sell,
            }

        return {
            "direction": "WAIT",
            "score": max(score_buy, score_sell),
            "reasons": [],
        }

    # =====================================
    # 9. ADAPTIVE RISK ENGINE
    # =====================================

    def calculate_risk(
        self,
        direction,
        entry,
        atr,
        structure,
        account_balance,
        spread=0,
    ):
        if account_balance <= 0:
            raise ValueError("Invalid account balance")

        if entry <= 0 or atr <= 0:
            return None

        if not np.isfinite(entry) or not np.isfinite(atr):
            return None

        if not np.isfinite(spread) or spread < 0:
            return None

        risk_money = (
            account_balance * self.config.risk_percent / 100
        )
        atr_distance = atr * self.config.atr_sl_multiplier

        if direction == "BUY":
            swing_low = structure.get("last_low")
            if swing_low is not None and np.isfinite(swing_low):
                stop_loss = min(
                    entry - atr_distance,
                    float(swing_low) - spread,
                )
            else:
                stop_loss = entry - atr_distance

            stop_loss -= spread
            if stop_loss >= entry:
                return None

            take_profit = (
                entry
                + (entry - stop_loss) * self.config.reward_ratio
            )

        elif direction == "SELL":
            swing_high = structure.get("last_high")
            if swing_high is not None and np.isfinite(swing_high):
                stop_loss = max(
                    entry + atr_distance,
                    float(swing_high) + spread,
                )
            else:
                stop_loss = entry + atr_distance

            stop_loss += spread
            if stop_loss <= entry:
                return None

            take_profit = (
                entry
                - (stop_loss - entry) * self.config.reward_ratio
            )
        else:
            return None

        stop_distance = abs(entry - stop_loss)
        if stop_distance <= 0 or self.contract_size <= 0:
            return None

        volume = risk_money / (
            stop_distance * self.contract_size
        )
        if not np.isfinite(volume) or volume <= 0:
            return None

        return {
            "entry": float(entry),
            "stop_loss": float(stop_loss),
            "take_profit": float(take_profit),
            "risk_money": float(risk_money),
            "volume": float(volume),
            "risk_reward": self.config.reward_ratio,
        }

    # =====================================
    # 10. MASTER SIGNAL ENGINE
    # =====================================

    def generate_signal(
        self,
        df_1h,
        df_15m,
        df_5m,
        df_1m,
        account_balance,
        spread=0,
        trades_today=0,
        daily_loss_percent=0,
    ):
        if trades_today >= self.config.max_daily_trades:
            return {
                "signal": "WAIT",
                "reason": "Daily trade limit reached",
            }

        if daily_loss_percent >= 2:
            return {
                "signal": "WAIT",
                "reason": "Daily loss protection activated",
            }

        try:
            df_1h = self.calculate_indicators(df_1h)
            df_15m = self.calculate_indicators(df_15m)
            df_5m = self.calculate_indicators(df_5m)
            df_1m = self.calculate_indicators(df_1m)

            trend = self.detect_trend(df_1h)
            structure = self.detect_market_structure(df_15m)
            sweep = self.detect_liquidity_sweep(df_15m)
            fvg = self.detect_fvg(df_5m)
            order_block = self.detect_order_block(df_5m)

            entry_result = self.detect_entry(
                trend,
                structure,
                sweep,
                fvg,
                order_block,
                df_1m,
            )

            direction = entry_result["direction"]
            if direction == "WAIT":
                return {
                    "signal": "WAIT",
                    "score": entry_result["score"],
                    "reason": "No sufficiently strong setup",
                }

            entry = float(df_1m["close"].iloc[-1])
            atr = float(df_1m["ATR"].iloc[-1])

            if not np.isfinite(spread) or spread < 0:
                return {
                    "signal": "WAIT",
                    "reason": "Invalid spread",
                }

            if not np.isfinite(atr) or atr <= 0:
                return {
                    "signal": "WAIT",
                    "reason": "Invalid ATR",
                }

            if spread > atr * self.config.max_spread_atr:
                return {
                    "signal": "WAIT",
                    "reason": "Spread too high",
                }

            risk = self.calculate_risk(
                direction=direction,
                entry=entry,
                atr=atr,
                structure=structure,
                account_balance=account_balance,
                spread=spread,
            )

            if risk is None:
                return {
                    "signal": "WAIT",
                    "reason": "Risk calculation failed",
                }

            return {
                "signal": direction,
                "score": entry_result["score"],
                "confidence": min(10, entry_result["score"]),
                "entry": risk["entry"],
                "stop_loss": risk["stop_loss"],
                "take_profit": risk["take_profit"],
                "volume": risk["volume"],
                "risk_money": risk["risk_money"],
                "risk_reward": risk["risk_reward"],
                "reasons": entry_result["reasons"],
                "trend_1h": trend["direction"],
                "structure_15m": structure["structure"],
            }

        except Exception as exc:
            return {
                "signal": "ERROR",
                "reason": str(exc),
            }


if __name__ == "__main__":
    print("AymanTraderBTC loaded successfully.")
    print("Import AymanTraderBTC and pass closed OHLC candles to generate_signal().")
