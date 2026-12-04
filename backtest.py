#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AYMAN TRADER BTC - Historical Backtest Engine

Assumptions:
- cTrader CSV timestamps are candle OPEN times and OHLC are BID prices.
- Signals are evaluated only after all relevant timeframe candles have closed.
- Entries occur at the next available M1 candle open.
- BUY enters at Ask (Bid open + spread); SELL enters at Bid.
- Exits use BID OHLC for BUY and ASK OHLC for SELL.
- If SL and TP are both touched in one candle, SL is assumed first (conservative).
- Position sizing is simulated in R-multiples; broker volume/contract conversion
  is deliberately NOT inferred from lotSize or contract_size.
- Spread, slippage and commission are configurable. Defaults are ZERO and must
  be changed to realistic broker values before interpreting results.
"""

import argparse
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd


TIMEFRAMES = {
    "M1": pd.Timedelta(minutes=1),
    "M5": pd.Timedelta(minutes=5),
    "M15": pd.Timedelta(minutes=15),
    "H1": pd.Timedelta(hours=1),
}

DEFAULT_FILES = {
    "M1": "data/BITCOIN_M1.csv",
    "M5": "data/BITCOIN_M5.csv",
    "M15": "data/BITCOIN_M15.csv",
    "H1": "data/BITCOIN_H1.csv",
}


def load_strategy():
    """Load the strategy from either common repository filename."""
    errors = []
    for module_name in ("strategy", "ayman_trader_btc"):
        try:
            module = __import__(module_name, fromlist=["AymanTraderBTC"])
            return module.AymanTraderBTC
        except Exception as exc:
            errors.append(f"{module_name}: {exc}")
    raise ImportError(
        "Could not import AymanTraderBTC. Put the strategy file in the "
        "repository root and name it strategy.py or ayman_trader_btc.py. "
        + " | ".join(errors)
    )


def load_candles(path, timeframe, now_utc):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Missing data file: {path}")

    df = pd.read_csv(path)
    df.columns = [str(c).strip().lower() for c in df.columns]

    if "timestamp" not in df.columns:
        for alternative in ("time", "date", "datetime"):
            if alternative in df.columns:
                df = df.rename(columns={alternative: "timestamp"})
                break

    required = ["timestamp", "open", "high", "low", "close"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"{path}: missing columns {missing}")

    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=required).copy()
    df = df.sort_values("timestamp")
    df = df.drop_duplicates(subset=["timestamp"], keep="last")
    duration = TIMEFRAMES[timeframe]

    # Treat timestamps as candle OPEN times; exclude any candle not yet closed.
    df = df.loc[df["timestamp"] + duration <= now_utc].copy()

    invalid = (
        (df["open"] <= 0)
        | (df["high"] <= 0)
        | (df["low"] <= 0)
        | (df["close"] <= 0)
        | (df["high"] < df["low"])
        | (df["high"] < df["open"])
        | (df["high"] < df["close"])
        | (df["low"] > df["open"])
        | (df["low"] > df["close"])
    )
    if invalid.any():
        raise ValueError(f"{path}: {int(invalid.sum())} invalid OHLC rows")

    if len(df) < 220:
        raise ValueError(
            f"{path}: only {len(df)} closed candles remain; at least 220 are required"
        )

    df = df.reset_index(drop=True)
    df["close_time"] = df["timestamp"] + duration
    return df


def add_indicators(strategy, frames):
    result = {}
    for tf, df in frames.items():
        # Indicator calculation is causal: EMA/RSI/ATR use only current and prior bars.
        result[tf] = strategy.calculate_indicators(df.copy())
    return result


def last_closed_index(df, decision_time):
    """Index of latest candle whose close time is <= decision_time."""
    decision_ns = pd.Timestamp(decision_time).value
    return int(np.searchsorted(
        df["close_time"].astype("int64").to_numpy(),
        decision_ns,
        side="right",
    ) - 1)




def score_breakdown(trend, structure, sweep, fvg, order_block, df_1m):
    """Mirror detect_entry scoring exactly, for diagnostics only."""
    buy = {}
    sell = {}

    def add(name, side, points):
        (buy if side == "BUY" else sell)[name] = points

    if trend["direction"] == "BULLISH":
        add("trend_1h", "BUY", 2)
    elif trend["direction"] == "BEARISH":
        add("trend_1h", "SELL", 2)

    if structure["structure"] == "BULLISH":
        add("structure_15m", "BUY", 2)
    elif structure["structure"] == "BEARISH":
        add("structure_15m", "SELL", 2)

    if structure.get("bos") == "BULLISH":
        add("bos_15m", "BUY", 2)
    elif structure.get("bos") == "BEARISH":
        add("bos_15m", "SELL", 2)

    if structure.get("choch") == "BULLISH":
        add("choch_15m", "BUY", 2)
    elif structure.get("choch") == "BEARISH":
        add("choch_15m", "SELL", 2)

    if sweep["signal"] == "BULLISH":
        add("liquidity_sweep_15m", "BUY", 2)
    elif sweep["signal"] == "BEARISH":
        add("liquidity_sweep_15m", "SELL", 2)

    if fvg:
        if fvg["direction"] == "BULLISH":
            add("fvg_5m", "BUY", 1)
        elif fvg["direction"] == "BEARISH":
            add("fvg_5m", "SELL", 1)

    if order_block:
        if order_block["direction"] == "BULLISH":
            add("order_block_5m", "BUY", 1)
        elif order_block["direction"] == "BEARISH":
            add("order_block_5m", "SELL", 1)

    candle = df_1m.iloc[-1]
    previous = df_1m.iloc[-2]
    if candle["close"] > candle["open"] and candle["close"] > previous["high"]:
        add("candle_confirmation_1m", "BUY", 2)
    if candle["close"] < candle["open"] and candle["close"] < previous["low"]:
        add("candle_confirmation_1m", "SELL", 2)

    rsi = float(df_1m["RSI"].iloc[-1])
    if 50 < rsi < 75:
        add("rsi_1m", "BUY", 1)
    elif 25 < rsi < 50:
        add("rsi_1m", "SELL", 1)

    return {
        "buy": buy,
        "sell": sell,
        "buy_score": sum(buy.values()),
        "sell_score": sum(sell.values()),
    }


def build_signal(strategy, frames, indices, balance, trades_today, daily_loss_pct, spread_price):
    """Return (signal, diagnostic_status, diagnostic_details); strategy rules unchanged."""
    i1h = indices["H1"]
    i15 = indices["M15"]
    i5 = indices["M5"]
    i1 = indices["M1"]

    if min(i1h, i15, i5, i1) < 209:
        return None, "WARMUP", {"score": None, "direction": "WAIT"}

    h1 = frames["H1"].iloc[[i1h]]
    m15 = frames["M15"].iloc[max(0, i15 - 99):i15 + 1]
    m5 = frames["M5"].iloc[max(0, i5 - 11):i5 + 1]
    m1 = frames["M1"].iloc[max(0, i1 - 2):i1 + 1]

    trend = strategy.detect_trend(h1)
    structure = strategy.detect_market_structure(m15)
    sweep = strategy.detect_liquidity_sweep(
        frames["M15"].iloc[max(0, i15 - 50):i15 + 1]
    )
    fvg = strategy.detect_fvg(frames["M5"].iloc[max(0, i5 - 2):i5 + 1])
    order_block = strategy.detect_order_block(m5)

    entry_result = strategy.detect_entry(trend, structure, sweep, fvg, order_block, m1)
    breakdown = score_breakdown(trend, structure, sweep, fvg, order_block, m1)
    direction = entry_result["direction"]
    score = int(entry_result.get("score", 0))
    details = {
        "score": score,
        "direction": direction,
        "buy_score": int(breakdown["buy_score"]),
        "sell_score": int(breakdown["sell_score"]),
        "components_buy": breakdown["buy"],
        "components_sell": breakdown["sell"],
        "trend_1h": trend["direction"],
        "structure_15m": structure["structure"],
        "bos_15m": structure.get("bos"),
        "choch_15m": structure.get("choch"),
        "sweep_15m": sweep.get("signal"),
        "fvg_5m": fvg.get("direction") if fvg else None,
        "order_block_5m": order_block.get("direction") if order_block else None,
        "rsi_1m": float(m1["RSI"].iloc[-1]),
    }

    if direction == "WAIT":
        return None, "WAIT_SCORE", details

    signal_close = float(frames["M1"]["close"].iloc[i1])
    atr = float(frames["M1"]["ATR"].iloc[i1])
    if not np.isfinite(atr) or atr <= 0:
        return None, "REJECT_ATR", details
    if spread_price < 0 or spread_price > atr * strategy.config.max_spread_atr:
        return None, "REJECT_SPREAD", details

    if trades_today >= strategy.config.max_daily_trades or daily_loss_pct >= 2.0:
        return None, "REJECT_DAILY_LIMIT", details

    risk = strategy.calculate_risk(
        direction=direction, entry=signal_close, atr=atr,
        structure=structure, account_balance=balance, spread=0.0,
    )
    if risk is None:
        return None, "REJECT_RISK", details

    if direction == "BUY":
        stop_distance = signal_close - float(risk["stop_loss"])
        target_distance = float(risk["take_profit"]) - signal_close
    else:
        stop_distance = float(risk["stop_loss"]) - signal_close
        target_distance = signal_close - float(risk["take_profit"])

    if stop_distance <= 0 or target_distance <= 0:
        return None, "REJECT_STOP_TARGET", details

    signal = {
        "direction": direction, "score": score,
        "reasons": " | ".join(entry_result.get("reasons", [])),
        "signal_time": frames["M1"]["close_time"].iloc[i1],
        "signal_close": signal_close, "stop_distance": stop_distance,
        "target_distance": target_distance, "risk_money": float(risk["risk_money"]),
        "risk_reward": float(risk["risk_reward"]),
    }
    return signal, "SIGNAL_READY", details


def close_trade(position, exit_price, exit_time, reason, commission_per_side):
    direction_sign = 1.0 if position["direction"] == "BUY" else -1.0
    price_move = (exit_price - position["entry_fill"]) * direction_sign
    gross_r = price_move / position["stop_distance"]
    gross_pnl = gross_r * position["risk_money"]
    commission = 2.0 * commission_per_side
    net_pnl = gross_pnl - commission

    return {
        "direction": position["direction"],
        "signal_time": position["signal_time"],
        "entry_time": position["entry_time"],
        "exit_time": exit_time,
        "entry_fill": position["entry_fill"],
        "exit_fill": exit_price,
        "stop_loss": position["stop_loss"],
        "take_profit": position["take_profit"],
        "stop_distance": position["stop_distance"],
        "risk_money": position["risk_money"],
        "score": position["score"],
        "reasons": position["reasons"],
        "exit_reason": reason,
        "gross_R": gross_r,
        "gross_pnl": gross_pnl,
        "commission": commission,
        "net_pnl": net_pnl,
    }


def run_backtest(args):
    now_utc = pd.Timestamp.now(tz="UTC")
    paths = {
        "M1": args.m1,
        "M5": args.m5,
        "M15": args.m15,
        "H1": args.h1,
    }

    raw = {
        tf: load_candles(path, tf, now_utc)
        for tf, path in paths.items()
    }

    print("\n========== AYMAN TRADER BTC BACKTEST ==========")
    for tf in ("M1", "M5", "M15", "H1"):
        print(
            f"{tf}: {len(raw[tf]):,} closed candles | "
            f"{raw[tf]['timestamp'].iloc[0]} -> {raw[tf]['timestamp'].iloc[-1]}"
        )
    print(f"Initial capital: ${args.capital:,.2f}")
    print(f"Risk per trade: {args.risk_percent:.3f}%")
    print(f"Spread (price units): {args.spread}")
    print(f"Slippage (price units per side): {args.slippage}")
    print(f"Commission (cash per side per trade): ${args.commission:.4f}")
    if args.spread == 0 and args.slippage == 0 and args.commission == 0:
        print("[WARNING] All trading costs are ZERO. Results are not realistic.")

    StrategyClass = load_strategy()
    strategy = StrategyClass(
        risk_percent=args.risk_percent,
        max_daily_trades=args.max_daily_trades,
        min_score=args.min_score,
        contract_size=1,  # Used only by legacy strategy volume output; volume is ignored.
    )
    frames = add_indicators(strategy, raw)

    m1 = frames["M1"]
    close_times = m1["close_time"]
    trades = []
    equity = float(args.capital)
    peak_equity = equity
    max_drawdown = 0.0
    position = None
    pending = None
    trades_today = 0
    current_day = None
    day_start_equity = equity
    signal_errors = 0
    skipped_gap_entries = 0

    # Diagnostic counters must exist before the first M1 iteration.
    # These counters observe the existing strategy decisions; they do not
    # alter entry rules, score thresholds, or risk calculations.
    diagnostics = {
        "warmup": 0,
        "wait_score": 0,
        "buy_candidates": 0,
        "sell_candidates": 0,
        "reject_spread": 0,
        "reject_atr": 0,
        "reject_risk": 0,
        "reject_stop_target": 0,
        "reject_daily_limit": 0,
        "signal_ready": 0,
        "gap_rejected": 0,
        "entered": 0,
    }
    score_histogram = {}
    direction_score_histogram = {}
    buy_score_histogram = {}
    sell_score_histogram = {}
    component_counts = {}
    component_points = {}
    state_counts = {
        "trend_1h": {}, "structure_15m": {}, "bos_15m": {},
        "choch_15m": {}, "sweep_15m": {}, "fvg_5m": {},
        "order_block_5m": {},
    }

    start_i = 210
    for i in range(start_i, len(m1) - 1):
        candle = m1.iloc[i]
        next_candle = m1.iloc[i + 1]
        candle_time = candle["timestamp"]
        candle_close_time = candle["close_time"]
        day = candle_close_time.date()

        if current_day != day:
            current_day = day
            trades_today = 0
            day_start_equity = equity

        # Manage an already-open position using the current completed M1 candle.
        if position is not None:
            o = float(candle["open"])
            h = float(candle["high"])
            l = float(candle["low"])
            spread = args.spread
            exit_fill = None
            exit_reason = None

            if position["direction"] == "BUY":
                # Long exits are sell-side BID prices.
                if o <= position["stop_loss"]:
                    exit_fill = o - args.slippage
                    exit_reason = "SL_GAP"
                elif o >= position["take_profit"]:
                    exit_fill = position["take_profit"] - args.slippage
                    exit_reason = "TP_GAP"
                else:
                    hit_sl = l <= position["stop_loss"]
                    hit_tp = h >= position["take_profit"]
                    if hit_sl:
                        exit_fill = position["stop_loss"] - args.slippage
                        exit_reason = "SL" if not hit_tp else "SL_AND_TP_SAME_BAR_SL_FIRST"
                    elif hit_tp:
                        exit_fill = position["take_profit"] - args.slippage
                        exit_reason = "TP"
            else:
                # Short exits are buy-side ASK prices = BID + spread.
                ask_open = o + spread
                ask_high = h + spread
                ask_low = l + spread
                if ask_open >= position["stop_loss"]:
                    exit_fill = ask_open + args.slippage
                    exit_reason = "SL_GAP"
                elif ask_open <= position["take_profit"]:
                    exit_fill = position["take_profit"] + args.slippage
                    exit_reason = "TP_GAP"
                else:
                    hit_sl = ask_high >= position["stop_loss"]
                    hit_tp = ask_low <= position["take_profit"]
                    if hit_sl:
                        exit_fill = position["stop_loss"] + args.slippage
                        exit_reason = "SL" if not hit_tp else "SL_AND_TP_SAME_BAR_SL_FIRST"
                    elif hit_tp:
                        exit_fill = position["take_profit"] + args.slippage
                        exit_reason = "TP"

            if exit_fill is not None:
                trade = close_trade(
                    position, float(exit_fill), candle_close_time,
                    exit_reason, args.commission
                )
                trades.append(trade)
                equity += trade["net_pnl"]
                position = None
                peak_equity = max(peak_equity, equity)
                dd = (peak_equity - equity) / peak_equity if peak_equity > 0 else 0
                max_drawdown = max(max_drawdown, dd)

        # No new entry if a position remains open.
        if position is not None:
            continue

        # Only candles closed by this M1 close are visible to the signal engine.
        decision_time = candle_close_time
        indices = {
            tf: last_closed_index(df, decision_time)
            for tf, df in frames.items()
        }
        if min(indices.values()) < 209:
            diagnostics["warmup"] += 1
            continue

        daily_loss_pct = 0.0
        if day_start_equity > 0:
            daily_loss_pct = max(
                0.0, (day_start_equity - equity) / day_start_equity * 100.0
            )

        try:
            signal, diagnostic_status, diagnostic_details = build_signal(
                strategy, frames, indices, equity, trades_today, daily_loss_pct,
                args.spread
            )
        except Exception as exc:
            signal_errors += 1
            if signal_errors <= 5:
                print(f"[SIGNAL ERROR] {candle_close_time}: {exc}")
            continue

        diagnostics_key = {
            "WARMUP": "warmup", "WAIT_SCORE": "wait_score",
            "REJECT_SPREAD": "reject_spread", "REJECT_ATR": "reject_atr",
            "REJECT_RISK": "reject_risk", "REJECT_STOP_TARGET": "reject_stop_target",
            "REJECT_DAILY_LIMIT": "reject_daily_limit",
            "SIGNAL_READY": "signal_ready",
        }.get(diagnostic_status)
        if diagnostics_key:
            diagnostics[diagnostics_key] += 1

        score_value = diagnostic_details.get("score")
        direction_value = diagnostic_details.get("direction", "WAIT")
        if score_value is not None:
            score_key = str(int(score_value))
            score_histogram[score_key] = score_histogram.get(score_key, 0) + 1
            if direction_value in ("BUY", "SELL"):
                ds_key = f"{direction_value}_{score_key}"
                direction_score_histogram[ds_key] = direction_score_histogram.get(ds_key, 0) + 1
                diagnostics["buy_candidates" if direction_value == "BUY" else "sell_candidates"] += 1

            buy_score = int(diagnostic_details.get("buy_score", 0))
            sell_score = int(diagnostic_details.get("sell_score", 0))
            buy_score_histogram[str(buy_score)] = buy_score_histogram.get(str(buy_score), 0) + 1
            sell_score_histogram[str(sell_score)] = sell_score_histogram.get(str(sell_score), 0) + 1

            for side_key in ("components_buy", "components_sell"):
                side = "BUY" if side_key.endswith("buy") else "SELL"
                for component, points in diagnostic_details.get(side_key, {}).items():
                    key = f"{side}_{component}"
                    component_counts[key] = component_counts.get(key, 0) + 1
                    component_points[key] = component_points.get(key, 0) + int(points)

            for state_key in state_counts:
                state = diagnostic_details.get(state_key)
                state_name = "NONE" if state is None else str(state)
                state_counts[state_key][state_name] = state_counts[state_key].get(state_name, 0) + 1

        if signal is None:
            continue

        next_open_time = next_candle["timestamp"]
        gap_minutes = (
            next_open_time - candle_time
        ).total_seconds() / 60.0
        if gap_minutes > args.max_entry_gap_minutes:
            skipped_gap_entries += 1
            diagnostics["gap_rejected"] += 1
            continue

        next_open = float(next_candle["open"])
        direction = signal["direction"]
        spread = args.spread

        if direction == "BUY":
            entry_fill = next_open + spread + args.slippage
            stop_loss = entry_fill - signal["stop_distance"]
            take_profit = entry_fill + signal["target_distance"]
        else:
            entry_fill = next_open - args.slippage
            stop_loss = entry_fill + signal["stop_distance"]
            take_profit = entry_fill - signal["target_distance"]

        position = {
            "direction": direction,
            "signal_time": signal["signal_time"],
            "entry_time": next_open_time,
            "entry_fill": entry_fill,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "stop_distance": signal["stop_distance"],
            "risk_money": signal["risk_money"],
            "score": signal["score"],
            "reasons": signal["reasons"],
        }
        trades_today += 1
        diagnostics["entered"] += 1

    # Close any remaining position at the final available M1 close.
    if position is not None:
        last = m1.iloc[-1]
        if position["direction"] == "BUY":
            exit_fill = float(last["close"]) - args.slippage
        else:
            exit_fill = float(last["close"]) + args.spread + args.slippage
        trade = close_trade(
            position, exit_fill, last["close_time"], "END_OF_DATA", args.commission
        )
        trades.append(trade)
        equity += trade["net_pnl"]

    results_dir = Path(args.output)
    results_dir.mkdir(parents=True, exist_ok=True)
    trades_df = pd.DataFrame(trades)
    trades_path = results_dir / "trades.csv"
    trades_df.to_csv(trades_path, index=False)

    if len(trades_df):
        wins = trades_df.loc[trades_df["net_pnl"] > 0, "net_pnl"]
        losses = trades_df.loc[trades_df["net_pnl"] < 0, "net_pnl"]
        gross_profit = float(wins.sum())
        gross_loss = float(abs(losses.sum()))
        net_profit = float(trades_df["net_pnl"].sum())
        win_rate = len(wins) / len(trades_df) * 100.0
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else np.inf
        expectancy = float(trades_df["net_pnl"].mean())
        avg_win = float(wins.mean()) if len(wins) else 0.0
        avg_loss = float(losses.mean()) if len(losses) else 0.0
        total_commission = float(trades_df["commission"].sum())
        avg_r = float(trades_df["gross_R"].mean())
    else:
        gross_profit = gross_loss = net_profit = 0.0
        win_rate = expectancy = avg_win = avg_loss = total_commission = avg_r = 0.0
        profit_factor = 0.0

    diagnostics_rows = [
        {"metric": key, "count": value} for key, value in diagnostics.items()
    ]
    diagnostics_rows += [
        {"metric": f"WAIT_SCORE_{score}", "count": count}
        for score, count in sorted(score_histogram.items(), key=lambda x: int(x[0]))
    ]
    diagnostics_rows += [
        {"metric": f"DIRECTION_SCORE_{key}", "count": count}
        for key, count in sorted(direction_score_histogram.items())
    ]
    diagnostics_rows += [
        {"metric": f"BUY_RAW_SCORE_{key}", "count": count}
        for key, count in sorted(buy_score_histogram.items(), key=lambda x: int(x[0]))
    ]
    diagnostics_rows += [
        {"metric": f"SELL_RAW_SCORE_{key}", "count": count}
        for key, count in sorted(sell_score_histogram.items(), key=lambda x: int(x[0]))
    ]
    diagnostics_path = results_dir / "diagnostics.csv"
    pd.DataFrame(diagnostics_rows).to_csv(diagnostics_path, index=False)

    component_rows = []
    for key in sorted(set(component_counts) | set(component_points)):
        component_rows.append({
            "component": key,
            "occurrences": component_counts.get(key, 0),
            "total_points": component_points.get(key, 0),
        })
    for state_key, states in state_counts.items():
        for state_name, count in sorted(states.items()):
            component_rows.append({
                "component": f"STATE_{state_key}_{state_name}",
                "occurrences": count,
                "total_points": "",
            })
    component_path = results_dir / "component_diagnostics.csv"
    pd.DataFrame(component_rows, columns=["component", "occurrences", "total_points"]).to_csv(
        component_path, index=False
    )

    summary = {
        "symbol": "BITCOIN",
        "initial_capital": args.capital,
        "final_equity": equity,
        "net_profit": net_profit,
        "return_percent": (equity / args.capital - 1) * 100 if args.capital else 0,
        "total_trades": len(trades_df),
        "winning_trades": int((trades_df["net_pnl"] > 0).sum()) if len(trades_df) else 0,
        "losing_trades": int((trades_df["net_pnl"] < 0).sum()) if len(trades_df) else 0,
        "win_rate_percent": win_rate,
        "profit_factor": profit_factor,
        "expectancy_cash_per_trade": expectancy,
        "average_win": avg_win,
        "average_loss": avg_loss,
        "average_gross_R": avg_r,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "commission_total": total_commission,
        "max_drawdown_percent": max_drawdown * 100,
        "signal_errors": signal_errors,
        "entries_skipped_due_to_gaps": skipped_gap_entries,
        **{f"diagnostic_{k}": v for k, v in diagnostics.items()},
        "spread_price_units": args.spread,
        "slippage_price_units_per_side": args.slippage,
        "commission_cash_per_side": args.commission,
        "costs_warning": (
            "ZERO COST MODEL - NOT REALISTIC"
            if args.spread == 0 and args.slippage == 0 and args.commission == 0
            else "CONFIGURED COST MODEL - verify broker values"
        ),
    }
    summary_df = pd.DataFrame([summary])
    summary_path = results_dir / "summary.csv"
    summary_df.to_csv(summary_path, index=False)

    print("\n================ BACKTEST RESULTS ================")
    print(f"Trades: {len(trades_df)}")
    print(f"Win rate: {win_rate:.2f}%")
    print(f"Profit factor: {profit_factor:.3f}")
    print(f"Net PnL: ${net_profit:.2f}")
    print(f"Final equity: ${equity:.2f}")
    print(f"Return: {summary['return_percent']:.2f}%")
    print(f"Max drawdown: {max_drawdown * 100:.2f}%")
    print(f"Expectancy: ${expectancy:.2f} per trade")
    print(f"Average win: ${avg_win:.2f}")
    print(f"Average loss: ${avg_loss:.2f}")
    print(f"Commission total: ${total_commission:.2f}")
    print(f"Signal errors: {signal_errors}")
    print(f"Skipped entries due to time gaps: {skipped_gap_entries}")
    print("\\n================ SIGNAL DIAGNOSTICS ================")
    for key, value in diagnostics.items():
        print(f"{key}: {value}")
    print("Score histogram (all evaluated signals):")
    if score_histogram:
        for score, count in sorted(score_histogram.items(), key=lambda x: int(x[0])):
            print(f"  score {score}: {count}")
    else:
        print("  no scored opportunities")
    print("Raw BUY score histogram:")
    for score, count in sorted(buy_score_histogram.items(), key=lambda x: int(x[0])):
        print(f"  BUY score {score}: {count}")
    print("Raw SELL score histogram:")
    for score, count in sorted(sell_score_histogram.items(), key=lambda x: int(x[0])):
        print(f"  SELL score {score}: {count}")
    print("Component occurrences and points:")
    for key in sorted(component_counts):
        print(f"  {key}: occurrences={component_counts[key]}, points={component_points.get(key, 0)}")
    print("Market-state distributions:")
    for state_key, states in state_counts.items():
        print(f"  {state_key}: {states}")
    print(f"[SAVED] {diagnostics_path}")
    print(f"[SAVED] {component_path}")
    print(f"[SAVED] {trades_path}")
    print(f"[SAVED] {summary_path}")
    print("\n[IMPORTANT] Trade volume is NOT calculated. PnL is simulated using risk cash "
          "and R-multiples because broker contract-value conversion has not yet been verified.")
    if args.spread == 0 and args.slippage == 0 and args.commission == 0:
        print("[IMPORTANT] Run again with realistic spread/slippage/commission before assessing results.")


def parse_args():
    parser = argparse.ArgumentParser(
        description="AYMAN TRADER BTC historical backtest"
    )
    parser.add_argument("--m1", default=DEFAULT_FILES["M1"])
    parser.add_argument("--m5", default=DEFAULT_FILES["M5"])
    parser.add_argument("--m15", default=DEFAULT_FILES["M15"])
    parser.add_argument("--h1", default=DEFAULT_FILES["H1"])
    parser.add_argument("--capital", type=float, default=1000.0)
    parser.add_argument("--risk-percent", type=float, default=0.5)
    parser.add_argument("--max-daily-trades", type=int, default=3)
    parser.add_argument("--min-score", type=int, default=7)
    parser.add_argument("--spread", type=float, default=0.0,
                        help="Full spread in BTC price units; zero is unrealistic")
    parser.add_argument("--slippage", type=float, default=0.0,
                        help="Adverse slippage in BTC price units per side")
    parser.add_argument("--commission", type=float, default=0.0,
                        help="Cash commission per side per trade")
    parser.add_argument("--max-entry-gap-minutes", type=float, default=5.0)
    parser.add_argument("--output", default="backtest_results")
    return parser.parse_args()


if __name__ == "__main__":
    try:
        run_backtest(parse_args())
    except Exception as exc:
        print(f"\n[BACKTEST FAILED] {exc}")
        sys.exit(1)
