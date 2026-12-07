"""
Backtest for AYMAN TRADER (Gold).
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

PIP = config.PIP
TF_SEC = config.TF_SECONDS
BARS_PER_DAY = {"1M": 1440, "5M": 288, "15M": 96, "1H": 24}
DEFAULT_NEEDS = ["5M", "15M", "1H"]
DEFAULT_SNAP = {"1M": 0, "5M": 220, "15M": 220, "1H": 220}


def log(msg=""):
    print(msg, flush=True)


def fmt_ts(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")


def save_csv(directory, tf, bars):
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "%s.csv" % tf), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "o", "h", "l", "c"])
        for b in bars:
            w.writerow([b["t"], "%.5f" % b["o"], "%.5f" % b["h"], "%.5f" % b["l"], "%.5f" % b["c"]])


def target_bars(tf, days):
    factor = 1.0 if config.MARKET_24_7 else 5.0 / 7.0
    return int(days * BARS_PER_DAY[tf] * factor)


# ======================================================================
# Download (cTrader Demo)
# ======================================================================
def download(tfs, targets):
    from twisted.internet import reactor
    from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
    from ctrader_open_api.messages.OpenApiMessages_pb2 import (
        ProtoOAAccountAuthReq, ProtoOAApplicationAuthReq, ProtoOAGetAccountListByAccessTokenReq,
        ProtoOAGetTrendbarsReq, ProtoOASymbolsListReq,
    )

    cid = os.environ.get("CTRADER_CLIENT_ID", "").strip()
    secret = os.environ.get("CTRADER_CLIENT_SECRET", "").strip()
    token = os.environ.get("CTRADER_ACCESS_TOKEN", "").strip()
    if not (cid and secret and token):
    print("DEBUG INFO: CID length=%d, Secret length=%d, Token length=%d" % (len(cid), len(secret), len(token)))
    raise RuntimeError("cTrader secrets missing! Check GitHub Secrets.")

    COUNT = 3000
    store = {tf: {} for tf in tfs}
    st = {"err": None, "account": None, "symbol": None, "to": 0, "empty": 0, "done": False}
    client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)

    def stop():
        if st["done"]: return
        st["done"] = True
        try: client.stopService()
        except Exception: pass
        if reactor.running: reactor.stop()

    def fail(msg):
        log("DOWNLOAD ERROR: %s" % msg)
        st["err"] = msg
        stop()

    def send(req, ok, what):
        def on_resp(resp):
            try: m = Protobuf.extract(resp)
            except Exception as e: return fail("%s: cannot read response (%s)" % (what, e))
            name = type(m).__name__
            if "Error" in name: return fail("%s: %s %s" % (what, name, getattr(m, "description", "")))
            try: ok(m)
            except Exception as e: fail("%s: %s: %s" % (what, type(e).__name__, e))
        def on_fail(f): fail("%s: %s" % (what, f.getErrorMessage()))
        try:
            d = client.send(req)
            d.addTimeout(40, reactor)
            d.addCallbacks(on_resp, on_fail)
        except Exception as e: fail("%s: send failed %s" % (what, e))

    def convert(m):
        s = config.PRICE_SCALE
        out = []
        for tb in m.trendbar:
            low = tb.low
            out.append({
                "t": tb.utcTimestampInMinutes * 60,
                "o": (low + getattr(tb, "deltaOpen", 0)) / s,
                "h": (low + getattr(tb, "deltaHigh", 0)) / s,
                "l": low / s,
                "c": (low + getattr(tb, "deltaClose", 0)) / s,
            })
        return out

    def next_tf(idx):
        if idx >= len(tfs): return stop()
        st["to"] = int(time.time() * 1000)
        st["empty"] = 0
        fetch(idx)

    def fetch(idx):
        tf = tfs[idx]
        span = int(COUNT * TF_SEC[tf] * 1.7 * 1000)
        to_ms = st["to"]
        from_ms = max(1, to_ms - span)
        req = ProtoOAGetTrendbarsReq()
        req.ctidTraderAccountId = st["account"]
        req.symbolId = st["symbol"]
        req.period = config.TF_PERIOD[tf]
        req.fromTimestamp = from_ms
        req.toTimestamp = to_ms
        try: req.count = COUNT
        except Exception: pass

        def ok(m):
            bars = convert(m)
            new = 0
            for b in bars:
                if b["t"] not in store[tf]:
                    store[tf][b["t"]] = b
                    new += 1
            have = len(store[tf])
            log("%s: +%d new bars (total %d / target %d)" % (tf, new, have, targets[tf]))
            if bars:
                earliest = min(b["t"] for b in bars)
                st["to"] = earliest * 1000 - 1
                st["empty"] = 0
            else:
                st["empty"] += 1
                st["to"] = from_ms - 1
            if have >= targets[tf] or st["empty"] >= 3 or (bars and new == 0):
                return next_tf(idx + 1)
            reactor.callLater(0.4, fetch, idx)

        send(req, ok, "%s history" % tf)

    def on_symbols(m):
        found = None
        wanted = config.SYMBOL_NAME.upper().replace("/", "")
        candidates = []
        for s in m.symbol:
            norm = s.symbolName.upper().replace("/", "")
            if norm == wanted:
                found = s.symbolId
                log("EXACT SYMBOL MATCH: %s" % s.symbolName)
                break
            if "XAU" in norm or "GOLD" in norm:
                candidates.append((s.symbolName, s.symbolId))
        
        if not found:
            if candidates:
                found = candidates[0][1]
                log("FUZZY MATCH FOUND: %s" % candidates[0][0])
            else:
                log("WARNING: Gold symbol not found. Listing similar candidates:")
                for s in m.symbol:
                    if "XAU" in s.symbolName.upper() or "GOLD" in s.symbolName.upper():
                        log(" - %s" % s.symbolName)
                return fail("Gold symbol not found. Please set SYMBOL_NAME in config.py to the exact name.")
        
        st["symbol"] = found
        next_tf(0)

    def on_acc_auth(m):
        log("ACCOUNT AUTHORIZED")
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = st["account"]
        send(req, on_symbols, "symbols")

    def on_accounts(m):
        demo = [a for a in m.ctidTraderAccount if not a.isLive]
        if not demo: return fail("no DEMO account")
        st["account"] = demo[0].ctidTraderAccountId
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = st["account"]
        req.accessToken = token
        send(req, on_acc_auth, "account auth")

    def on_app_auth(m):
        log("APPLICATION AUTHORIZED")
        req = ProtoOAGetAccountListByAccessTokenReq()
        req.accessToken = token
        send(req, on_accounts, "account list")

    def on_connected(c):
        log("CONNECTED")
        req = ProtoOAApplicationAuthReq()
        req.clientId = cid
        req.clientSecret = secret
        send(req, on_app_auth, "application auth")

    client.setConnectedCallback(on_connected)
    client.setDisconnectedCallback(lambda c, r: None)
    client.setMessageReceivedCallback(lambda c, m: None)

    log("CONNECTING TO CTRADER...")
    reactor.callLater(60 + 40 * len(tfs) * 12, lambda: fail("overall timeout"))
    client.startService()
    reactor.run()

    if st["err"]: raise RuntimeError(st["err"])

    now = time.time()
    out = {}
    for tf in tfs:
        bars = sorted(store[tf].values(), key=lambda b: b["t"])
        bars = [b for b in bars if b["t"] + TF_SEC[tf] <= now]
        out[tf] = bars[-targets[tf]:]
        if out[tf]: log("%s READY: %d candles" % (tf, len(out[tf])))
    return out

# ======================================================================
# Strategy loading
# ======================================================================
def load_strategy(spec):
    name, _, params = spec.partition(":")
    name = name.strip()
    mod = importlib.import_module(name)
    mod = importlib.reload(mod)
    applied = []
    for item in [p for p in params.split("|") if p.strip()]:
        k, _, v = item.partition("=")
        k = k.strip().upper()
        if not hasattr(mod, k): raise SystemExit("Strategy %s has no parameter %s" % (name, k))
        cur = getattr(mod, k)
        setattr(mod, k, type(cur)(float(v)) if isinstance(cur, (int, float)) and not isinstance(cur, bool) else v)
        applied.append("%s=%s" % (k, getattr(mod, k)))
    return name, mod, applied
    
# ======================================================================
# Simulation
# ======================================================================
def simulate(mod, data, spread_pips, slip_pips):
    base = getattr(mod, "BASE_TF", "5M")
    needs = list(getattr(mod, "NEEDS", DEFAULT_NEEDS))
    snap_bars = dict(DEFAULT_SNAP)
    snap_bars.update(getattr(mod, "SNAP_BARS", {}))
    warmup = getattr(mod, "WARMUP", 2600)
    max_hold = getattr(mod, "MAX_HOLD_BARS", 144)
    eval_step = max(1, int(getattr(mod, "EVAL_STEP", 1)))

    bars = data[base]
    if len(bars) <= warmup + 10:
        raise SystemExit("Not enough %s candles (%d, need > %d)" % (base, len(bars), warmup + 10))

    close_times = {tf: [b["t"] + TF_SEC[tf] for b in data[tf]] for tf in needs if data.get(tf)}
    half = spread_pips * PIP / 2.0
    slip = slip_pips * PIP

    trades = []
    pos = None
    errors = 0
    reasons_counter = collections.Counter()

    diag = {
        "evaluations": 0, "waits": 0, "buys": 0, "sells": 0,
        "buy_candidates": 0, "sell_candidates": 0, "signal_ready": 0,
        "entered": 0, "skipped_risk": 0,
        "bull_scores": [], "bear_scores": [], "score_hist": collections.Counter(),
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

            if d * (worst - pos["sl"]) <= 0:
                loss_r = -(slip) / pos["risk"] if pos["tp1_hit"] else -(pos["risk"] + slip) / pos["risk"]
                pos["R"] += pos["remain"] * loss_r
                pos["reason"] = "SL (BE)" if pos["tp1_hit"] else "SL"
                closed = True
            else:
                if not pos["tp1_hit"] and d * (best - pos["tp1"]) >= 0:
                    pos["R"] += 0.5 * pos["r1"]
                    pos["remain"] = 0.5
                    pos["tp1_hit"] = True
                    pos["sl"] = pos["entry"]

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
                    "risk_pips": pos["risk"] / PIP,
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
            if errors <= 3: log("  strategy error at %s: %s: %s" % (fmt_ts(T), type(e).__name__, e))
            continue

        diag["evaluations"] += 1
        bull_s = res.get("raw_bull_score")
        bear_s = res.get("raw_bear_score")
        if isinstance(bull_s, (int, float)): diag["bull_scores"].append(bull_s)
        if isinstance(bear_s, (int, float)): diag["bear_scores"].append(bear_s)

        sig = res.get("signal", "WAIT")
        if sig == "WAIT":
            diag["waits"] += 1
            if isinstance(bull_s, (int, float)) and isinstance(bear_s, (int, float)):
                if bull_s > bear_s: diag["buy_candidates"] += 1
                elif bear_s > bull_s: diag["sell_candidates"] += 1
            rs_ = res.get("reasons") or ["(no reason)"]
            reasons_counter[re.sub(r"[0-9]+(\.[0-9]+)?", "#", str(rs_[0]))[:110]] += 1
        elif sig in ("BUY", "SELL"):
            diag[sig.lower() + "s"] += 1
            diag["signal_ready"] += 1
            diag["score_hist"][res.get("score", 0)] += 1

            d = 1 if sig == "BUY" else -1
            entry = res["entry"] + d * slip
            sl, tp1, tp2 = res["sl"], res["tp1"], res["tp2"]
            risk = d * (entry - sl)
            if risk <= 0:
                diag["skipped_risk"] += 1
                continue
            pos = {
                "dir": d, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "risk": risk,
                "r1": d * (tp1 - entry) / risk, "r2": d * (tp2 - entry) / risk,
                "R": 0.0, "remain": 1.0, "tp1_hit": False, "bars": 0,
                "open_t": T, "reason": "",
            }
            diag["entered"] += 1

    if errors: log("  (%d strategy errors in total)" % errors)
    return trades, base, reasons_counter, diag

def stats(trades, base, risk_percent=1.0):
    n = len(trades)
    if n == 0: return {"n": 0, "risk_pct": risk_percent}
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
        "avg_sl_pips": sum(t["risk_pips"] for t in trades) / n, "risk_pct": risk_percent,
    }

def stats_lines(s):
    if s["n"] == 0: return ["  no trades"]
    pf = "inf" if s["pf"] == float("inf") else "%.2f" % s["pf"]
    return [
        "  trades: %d (%.1f per month) | win rate: %.1f%%" % (s["n"], s["per_month"], s["win_rate"]),
        "  profit factor: %s | avg R per trade: %+.2f | total: %+.1f R" % (pf, s["avg_r"], s["total_r"]),
        "  max drawdown: %.1f R | longest losing streak: %d" % (s["max_dd_r"], s["max_streak"]),
        "  with %g%% risk/trade: %+.1f%% return, max drawdown %.1f%%" % (s.get("risk_pct", 1.0), s["ret_1pct"], s["dd_1pct"]),
        "  avg SL: %.2f %s | avg time in trade: %.1f h" % (s["avg_sl_pips"], config.UNIT, s["avg_hours"]),
    ]

def verdict(full, a, b):
    if full["n"] < 30: return "NOT ENOUGH TRADES (%d)" % full["n"]
    if full["pf"] < 1.0 or full["avg_r"] <= 0: return "LOSING - do not use"
    if a["n"] < 10 or b["n"] < 10: return "TOO FEW TRADES"
    if a["pf"] > 1.15 and b["pf"] > 1.15: return "PROMISING - profitable in both halves"
    if full["pf"] > 1.0: return "UNSTABLE - profitable overall"
    return "LOSING - do not use"

def write_trades(path, trades):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["open_time_utc", "close_time_utc", "dir", "entry", "sl", "risk_pips", "R", "reason", "bars"])
        for t in trades:
            w.writerow([fmt_ts(t["open_t"]), fmt_ts(t["close_t"]), t["dir"], "%.5f" % t["entry"], "%.5f" % t["sl"], "%.1f" % t["risk_pips"], "%.3f" % t["R"], t["reason"], t["bars"]])

def print_diagnostics(diag, evaluated):
    log("\nDIAGNOSTICS:")
    log("  evaluations    : %d" % diag["evaluations"])
    log("  waits          : %d (%.1f%%)" % (diag["waits"], 100.0 * diag["waits"] / max(1, diag["evaluations"])))
    log("  signal ready   : %d" % diag["signal_ready"])
    log("  entered        : %d" % diag["entered"])
    if diag["bull_scores"]: log("  bull score     : avg=%.2f" % (sum(diag["bull_scores"]) / len(diag["bull_scores"])))
    if diag["bear_scores"]: log("  bear score     : avg=%.2f" % (sum(diag["bear_scores"]) / len(diag["bear_scores"])))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategies", default="strategy")
    ap.add_argument("--days-1h", type=float, default=730)
    ap.add_argument("--days-15m", type=float, default=365)
    ap.add_argument("--days-5m", type=float, default=365)
    ap.add_argument("--days-1m", type=float, default=14)
    ap.add_argument("--spread", type=float, default=config.BT_DEFAULT_SPREAD)
    ap.add_argument("--slip", "--slippage", type=float, default=config.BT_DEFAULT_SLIP, dest="slip")
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-percent", type=float, default=1.0)
    ap.add_argument("--commission", type=float, default=0.0)
    ap.add_argument("--out", "--output", default="bt_out", dest="out")
    args = ap.parse_args()

    log("==========================================")
    log("AYMAN TRADER - GOLD BACKTEST (Auto-Download)")
    log("==========================================")
    
    specs = [s.strip() for s in args.strategies.split(";") if s.strip()]
    loaded = [load_strategy(s) for s in specs]

    needed = []
    for _, mod, _ in loaded:
        for tf in list(getattr(mod, "NEEDS", DEFAULT_NEEDS)) + [getattr(mod, "BASE_TF", "5M")]:
            if tf not in needed: needed.append(tf)
    days = {"1H": args.days_1h, "15M": args.days_15m, "5M": args.days_5m, "1M": args.days_1m}
    targets = {tf: target_bars(tf, days[tf]) for tf in needed}

    # 1. Download Data
    data = download(needed, targets)
    for tf in needed:
        save_csv("bt_data", tf, data[tf]) # Save for Artifacts

    os.makedirs(args.out, exist_ok=True)
    
    # 2. Run Simulation
    for spec in specs:
        name, mod, applied = load_strategy(spec)
        log("\nSTRATEGY: %s" % name)
        trades, base, reasons, diag = simulate(mod, data, args.spread, args.slip)

        full = stats(trades, base, args.risk_percent)
        cut = int(len(trades) * 0.7)
        first = stats(trades[:cut], base, args.risk_percent)
        second = stats(trades[cut:], base, args.risk_percent)
        
        log("ALL TRADES:")
        for line in stats_lines(full): log(line)
        if full["n"] >= 10:
            log("FIRST 70%:")
            for line in stats_lines(first): log(line)
            log("LAST 30%:")
            for line in stats_lines(second): log(line)
            v = verdict(full, first, second)
        else: v = "NOT ENOUGH TRADES"
        
        log("VERDICT: %s" % v)
        print_diagnostics(diag, diag["evaluations"])
        write_trades(os.path.join(args.out, "trades_%s.csv" % name), trades)

    return 0

if __name__ == "__main__":
    try: sys.exit(main())
    except SystemExit: raise
    except Exception as e:
        import traceback; log("ERROR: %s" % e); log(traceback.format_exc()); sys.exit(1)
