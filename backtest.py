"""
Honest Backtest for AYMAN TRADER (Gold).
Simulates exact live logic: min volume, step volume, partial close, breakeven.
"""
import argparse
import bisect
import collections
import csv
import importlib
import math
import os
import re
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from risk_manager import calc_volume

PIP = config.PIP
TF_SEC = config.TF_SECONDS
BARS_PER_DAY = {"1M": 1440, "5M": 288, "15M": 96, "1H": 24}
DEFAULT_NEEDS = ["5M", "15M", "1H"]
DEFAULT_SNAP = {"1M": 0, "5M": 220, "15M": 220, "1H": 220}


def log(msg=""):
    print(msg, flush=True)


def fmt_ts(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")


def get_candidates(tf):
    if tf == "1H": return ["1H.csv", "H1.csv", "XAUUSD_H1.csv", "XAUUSD_1H.csv"]
    if tf == "1M": return ["1M.csv", "M1.csv", "XAUUSD_M1.csv", "XAUUSD_1M.csv"]
    m = tf.replace("M", "")
    return ["%s.csv" % tf, "M%s.csv" % m, "XAUUSD_M%s.csv" % m, "XAUUSD_%s.csv" % tf]


def _parse_time(val):
    val = str(val).strip()
    try:
        v = int(float(val))
        if v > 10000000000: v //= 1000
        return v
    except ValueError: pass
    
    if len(val) >= 19 and val[4] == '-' and val[7] == '-': val = val[:19]
    elif len(val) >= 10 and val[4] == '-' and val[7] == '-' and len(val) <= 10: val = val[:10]
        
    formats = [
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
        "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y.%m.%d",
        "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
        "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y",
        "%Y-%m-%dT%H:%M:%S"
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(val, fmt)
            return int(dt.replace(tzinfo=timezone.utc).timestamp())
        except ValueError: pass
    raise ValueError("Cannot parse time: %s" % val)


def load_csv(directory, tf):
    path = None
    for c in get_candidates(tf):
        p = os.path.join(directory, c)
        if os.path.exists(p):
            path = p
            break
    if not path: return None

    with open(path, 'r', encoding='utf-8-sig') as f:
        sample = f.read(4096)
        if not sample.strip(): return None
        delimiter = ','
        if ';' in sample and sample.count(';') > sample.count(','): delimiter = ';'
        elif '\t' in sample: delimiter = '\t'

    bars = []
    with open(path, encoding='utf-8-sig') as f:
        reader = csv.DictReader(f, delimiter=delimiter)
        if not reader.fieldnames: return None
        
        reader.fieldnames = [str(x).strip().lower().replace('<', '').replace('>', '') for x in reader.fieldnames]
        
        date_key = next((k for k in ['date'] if k in reader.fieldnames), None)
        time_key = next((k for k in ['time'] if k in reader.fieldnames), None)
        combined_dt = bool(date_key and time_key)

        if combined_dt: t_key = None
        else: t_key = next((k for k in ['t', 'time', 'timestamp', 'date', 'datetime'] if k in reader.fieldnames), None)

        o_key = next((k for k in ['o', 'open'] if k in reader.fieldnames), None)
        h_key = next((k for k in ['h', 'high'] if k in reader.fieldnames), None)
        l_key = next((k for k in ['l', 'low'] if k in reader.fieldnames), None)
        c_key = next((k for k in ['c', 'close'] if k in reader.fieldnames), None)

        if not all([o_key, h_key, l_key, c_key]) or (not combined_dt and not t_key):
            raise ValueError("Missing required columns")

        for row in reader:
            try:
                o_str = str(row[o_key]).replace(',', '').strip()
                h_str = str(row[h_key]).replace(',', '').strip()
                l_str = str(row[l_key]).replace(',', '').strip()
                c_str = str(row[c_key]).replace(',', '').strip()

                if combined_dt: dt_str = str(row[date_key]).strip() + " " + str(row[time_key]).strip(); t_parsed = _parse_time(dt_str)
                else: t_parsed = _parse_time(row[t_key])

                bars.append({"t": t_parsed, "o": float(o_str), "h": float(h_str), "l": float(l_str), "c": float(c_str)})
            except Exception: continue
                
    bars.sort(key=lambda b: b["t"])
    return bars


def target_bars(tf, days):
    factor = 1.0 if config.MARKET_24_7 else 5.0 / 7.0
    return int(days * BARS_PER_DAY[tf] * factor)

def load_strategy(spec):
    name, _, params = spec.partition(":")
    mod = importlib.import_module(name.strip())
    mod = importlib.reload(mod)
    applied = []
    for item in [p for p in params.split("|") if p.strip()]:
        k, _, v = item.partition("=")
        k = k.strip().upper()
        if hasattr(mod, k):
            cur = getattr(mod, k)
            setattr(mod, k, type(cur)(float(v)) if isinstance(cur, (int, float)) else v)
            applied.append("%s=%s" % (k, getattr(mod, k)))
    return name, mod, applied
    
def simulate(mod, data, spread_pips, slip_pips):
    base = getattr(mod, "BASE_TF", "5M")
    needs = list(getattr(mod, "NEEDS", DEFAULT_NEEDS))
    snap_bars = dict(DEFAULT_SNAP)
    snap_bars.update(getattr(mod, "SNAP_BARS", {}))
    warmup = getattr(mod, "WARMUP", 2600)
    max_hold = getattr(mod, "MAX_HOLD_BARS", 216)
    eval_step = max(1, int(getattr(mod, "EVAL_STEP", 1)))

    bars = data[base]
    if len(bars) <= warmup + 10:
        raise SystemExit("Not enough candles for warmup")

    close_times = {tf: [b["t"] + TF_SEC[tf] for b in data[tf]] for tf in needs if data.get(tf)}
    half = spread_pips * PIP / 2.0
    slip = slip_pips * PIP

    trades = []
    pos = None
    errors = 0
    reasons_counter = collections.Counter()
    
    # إعدادات محاكاة الحساب
    balance = 10000.0  # رصيد افتراضي للباكست
    min_vol = 100      # 0.01 لوت
    step_vol = 100
    max_vol = 10000

    diag = {
        "evaluations": 0, "waits": 0, "signals": 0, "entered": 0, "skipped_vol": 0
    }

    for i in range(warmup, len(bars)):
        c = bars[i]

        if pos is not None:
            d = pos["dir"]
            hi = c["h"] - half if d == 1 else c["h"] + half
            lo = c["l"] - half if d == 1 else c["l"] + half
            worst = lo if d == 1 else hi
            best = hi if d == 1 else lo
            pos["bars"] += 1
            closed = False

            # تحقق من الوقف
            if d * (worst - pos["sl"]) <= 0:
                loss_r = -(slip) / pos["risk"] if pos["tp1_hit"] else -(pos["risk"] + slip) / pos["risk"]
                pos["R"] += pos["remain"] * loss_r
                pos["reason"] = "SL (BE)" if pos["tp1_hit"] else "SL"
                closed = True
            else:
                # تحقق من الهدف الأول (إغلاق جزئي)
                if not pos["tp1_hit"] and d * (best - pos["tp1"]) >= 0:
                    pos["R"] += 0.5 * pos["r1"]
                    pos["remain"] = 0.5
                    pos["tp1_hit"] = True
                    pos["sl"] = pos["entry"]  # نقل الوقف للتعادل
                    
                # تحقق من الهدف الثاني (إغلاق كلي)
                if pos["tp1_hit"] and d * (best - pos["tp2"]) >= 0:
                    pos["R"] += pos["remain"] * pos["r2"]
                    pos["remain"] = 0.0
                    pos["reason"] = "TP2"
                    closed = True
                elif pos["bars"] >= max_hold:
                    exit_px = (c["c"] - half) if d == 1 else (c["c"] + half)
                    pos["R"] += pos["remain"] * d * (exit_px - pos["entry"]) / pos["risk"]
                    pos["reason"] = "TIME"
                    closed = True

            if closed:
                trades.append({
                    "open_t": pos["open_t"], "close_t": c["t"] + TF_SEC[base],
                    "dir": "BUY" if d == 1 else "SELL",
                    "entry": pos["entry"], "sl": pos["sl"],
                    "volume": pos["volume"],
                    "R": pos["R"], "reason": pos["reason"], "bars": pos["bars"],
                })
                pos = None
            continue

        if (i - warmup) % eval_step != 0: continue
        T = c["t"] + TF_SEC[base]
        snap = {tf: [] for tf in ("1M", "5M", "15M", "1H")}
        for tf in needs:
            if tf == base: k = i + 1
            else:
                if tf not in close_times: continue
                k = bisect.bisect_right(close_times[tf], T)
            n = snap_bars.get(tf, 220)
            snap[tf] = data[tf][max(0, k - n):k]

        mid = c["c"]
        bid, ask = mid - half, mid + half
        try: res = mod.analyze(snap, bid, ask)
        except Exception as e:
            errors += 1
            continue

        diag["evaluations"] += 1
        sig = res.get("signal", "WAIT")
        
        if sig == "WAIT":
            diag["waits"] += 1
            rs_ = res.get("reasons") or ["(no reason)"]
            reasons_counter[re.sub(r"[0-9]+(\.[0-9]+)?", "#", str(rs_[0]))[:110]] += 1
        elif sig in ("BUY", "SELL"):
            diag["signals"] += 1
            d = 1 if sig == "BUY" else -1
            entry = res["entry"] + d * slip
            sl, tp1, tp2 = res["sl"], res["tp1"], res["tp2"]
            risk = d * (entry - sl)
            
            if risk <= 0: continue
            
            # استخدام نفس دالة حساب الحجم الخاصة بالبوت الحي
            risk_usd = balance * (config.RISK_PERCENT / 100.0)
            volume, ok, reason = calc_volume(risk_usd, risk, balance, min_vol, step_vol, max_vol)
            
            if not ok:
                diag["skipped_vol"] += 1
                continue
                
            diag["entered"] += 1
            pos = {
                "dir": d, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "risk": risk,
                "r1": d * (tp1 - entry) / risk, "r2": d * (tp2 - entry) / risk,
                "R": 0.0, "remain": 1.0, "tp1_hit": False, "bars": 0, "volume": volume,
                "open_t": T, "reason": "",
            }

    if errors: log("  (%d strategy errors)" % errors)
    return trades, base, reasons_counter, diag


def stats(trades, base, risk_percent=1.0):
    n = len(trades)
    if n == 0: return {"n": 0}
    rs = [t["R"] for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    gross_w, gross_l = sum(wins), -sum(losses)
    pf = (gross_w / gross_l) if gross_l > 0 else float("inf")

    cum, peak, max_dd = 0.0, 0.0, 0.0
    streak, max_streak = 0, 0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        if r < 0: streak += 1; max_streak = max(max_streak, streak)
        else: streak = 0

    eq, eq_peak, eq_dd = 100.0, 100.0, 0.0
    risk_frac = risk_percent / 100.0
    for r in rs:
        eq *= 1 + risk_frac * r
        eq_peak = max(eq_peak, eq)
        eq_dd = max(eq_dd, (eq_peak - eq) / eq_peak * 100)

    span_days = max(1.0, (trades[-1]["close_t"] - trades[0]["open_t"]) / 86400.0)
    return {
        "n": n, "win_rate": len(wins) / n * 100, "avg_r": sum(rs) / n, "total_r": sum(rs), "pf": pf,
        "max_dd_r": max_dd, "max_streak": max_streak, "ret_1pct": eq - 100.0, "dd_1pct": eq_dd,
        "per_month": n / (span_days / 30.4), "avg_hours": sum(t["bars"] for t in trades) / n * TF_SEC[base] / 3600.0,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategies", default="strategy")
    ap.add_argument("--days-1h", type=float, default=730)
    ap.add_argument("--days-15m", type=float, default=365)
    ap.add_argument("--days-5m", type=float, default=365)
    ap.add_argument("--days-1m", type=float, default=14)
    ap.add_argument("--spread", type=float, default=config.BT_DEFAULT_SPREAD)
    ap.add_argument("--slip", "--slippage", type=float, default=config.BT_DEFAULT_SLIP, dest="slip")
    ap.add_argument("--capital", type=float, default=10000.0)
    ap.add_argument("--risk-percent", type=float, default=1.0)
    ap.add_argument("--csv-dir", default="")
    ap.add_argument("--data-dir", default="bt_data")
    ap.add_argument("--out", "--output", default="bt_out", dest="out")
    args = ap.parse_args()

    log("==========================================")
    log("AYMAN TRADER - HONEST BACKTEST (GOLD)")
    log("==========================================")
    
    specs = [s.strip() for s in args.strategies.split(";") if s.strip()]
    loaded = [load_strategy(s) for s in specs]

    needed = []
    for _, mod, _ in loaded:
        for tf in list(getattr(mod, "NEEDS", DEFAULT_NEEDS)) + [getattr(mod, "BASE_TF", "5M")]:
            if tf not in needed: needed.append(tf)
    days = {"1H": args.days_1h, "15M": args.days_15m, "5M": args.days_5m, "1M": args.days_1m}
    targets = {tf: target_bars(tf, days[tf]) for tf in needed}
    
    if not args.csv_dir:
        for d in [args.data_dir, "data", "."]:
            if not os.path.isdir(d): continue
            missing = [tf for tf in needed if not any(os.path.exists(os.path.join(d, c)) for c in get_candidates(tf))]
            if not missing:
                args.csv_dir = d
                break

    data = {}
    if args.csv_dir:
        for tf in needed:
            bars = load_csv(args.csv_dir, tf)
            if not bars: raise SystemExit("Missing %s CSV" % tf)
            data[tf] = bars[-targets[tf]:]
    else: raise SystemExit("No CSV data found.")

    os.makedirs(args.out, exist_ok=True)

    for spec in specs:
        name, mod, applied = load_strategy(spec)
        log("\nSTRATEGY: %s" % name)
        trades, base, reasons, diag = simulate(mod, data, args.spread, args.slip)

        full = stats(trades, base, args.risk_percent)
        if full["n"] == 0:
            log("  no trades")
            continue
            
        log("ALL TRADES:")
        log("  trades: %d (%.1f per month) | win rate: %.1f%%" % (full["n"], full["per_month"], full["win_rate"]))
        log("  profit factor: %.2f | avg R: %+.2f | total: %+.1f R" % (full["pf"], full["avg_r"], full["total_r"]))
        log("  max drawdown: %.1f R | longest losing streak: %d" % (full["max_dd_r"], full["max_streak"]))
        log("  with %.1f%% risk/trade: %+.1f%% return, max drawdown %.1f%%" % (args.risk_percent, full["ret_1pct"], full["dd_1pct"]))
        
        log("\nDIAGNOSTICS:")
        log("  evaluations    : %d" % diag["evaluations"])
        log("  signals        : %d" % diag["signals"])
        log("  entered        : %d" % diag["entered"])
        log("  skipped (vol)  : %d" % diag["skipped_vol"])
        
        if reasons:
            log("\nWHY NO TRADE (top 5):")
            for text, cnt in reasons.most_common(5):
                log("  %5.1f%%  %s" % (cnt / max(1, diag["evaluations"]) * 100, text))

    return 0

if __name__ == "__main__":
    try: sys.exit(main())
    except SystemExit: raise
    except Exception as e:
        import traceback; log("ERROR: %s" % e); log(traceback.format_exc()); sys.exit(1)
