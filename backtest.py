"""
Honest Backtest for AYMAN TRADER (Gold).
Downloads data directly from cTrader, then simulates exact live logic.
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


def save_csv(directory, tf, bars):
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "%s.csv" % tf), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "o", "h", "l", "c"])
        for b in bars:
            w.writerow([b["t"], "%.5f" % b["o"], "%.5f" % b["h"], "%.5f" % b["l"], "%.5f" % b["c"]])


def load_csv(directory, tf):
    path = os.path.join(directory, "%s.csv" % tf)
    if not os.path.exists(path): return None
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            bars.append({"t": int(float(row["t"])), "o": float(row["o"]), "h": float(row["h"]),
                         "l": float(row["l"]), "c": float(row["c"])})
    return bars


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
        wanted = config.SYMBOL_NAME.upper().replace("/", "")
        found = None
        for s in m.symbol:
            if s.symbolName.upper().replace("/", "") == wanted:
                found = s.symbolId
                break
        if not found:
            for s in m.symbol:
                if "XAU" in s.symbolName.upper():
                    found = s.symbolId
                    break
        st["symbol"] = found if found is not None else config.SYMBOL_ID_FALLBACK
        log("SYMBOL ID: %s" % st["symbol"])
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

    log("CONNECTING TO CTRADER DEMO...")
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
        if out[tf]:
            log("%s READY: %d candles (%s -> %s)" % (tf, len(out[tf]), fmt_ts(out[tf][0]["t"]), fmt_ts(out[tf][-1]["t"])))
        else:
            log("%s: NO CANDLES" % tf)
    return out

# ======================================================================
# Strategy loading
# ======================================================================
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
    
def simulate(mod, data, spread_pips, slip_pips, capital, risk_percent):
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
    
    balance = capital
    min_vol = 100      # 0.01 lot for FxPro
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
        
        try: 
            res = mod.analyze(snap, bid, ask)
        except Exception as e:
            errors += 1
            if errors <= 3:
                log("  strategy error at %s: %s: %s" % (fmt_ts(T), type(e).__name__, e))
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
            
            risk_usd = balance * (risk_percent / 100.0)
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

    if errors: log("  (%d strategy errors in total)" % errors)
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


def report_split(trades, t0, t1, parts, base, risk_percent):
    """Print results for `parts` equal time slices of the tested period."""
    parts = max(2, int(parts))
    step = (t1 - t0) / float(parts)
    log("\nSPLIT TEST (%d equal time periods, same settings in all):" % parts)
    profitable, tested = 0, 0
    for k in range(parts):
        a, b = t0 + k * step, t0 + (k + 1) * step
        last = (k == parts - 1)
        part = [t for t in trades if a <= t["open_t"] and (t["open_t"] < b or last)]
        label = "  part %d/%d (%s -> %s)" % (k + 1, parts, fmt_ts(a), fmt_ts(b))
        st_ = stats(part, base, risk_percent)
        if st_["n"] == 0:
            log("%s: no trades" % label)
            continue
        tested += 1
        if st_["avg_r"] > 0: profitable += 1
        log("%s" % label)
        log("    trades: %d | win rate: %.1f%% | PF: %.2f | avg R: %+.2f | total: %+.1f R | max DD: %.1f R"
            % (st_["n"], st_["win_rate"], st_["pf"], st_["avg_r"], st_["total_r"], st_["max_dd_r"]))
    log("  profitable periods: %d of %d" % (profitable, tested))
    log("  (few trades per period = wide error margin; look for consistency, not exact numbers)")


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
    ap.add_argument("--out", "--output", default="bt_out", dest="out")
    ap.add_argument("--split", type=int, nargs="?", const=2, default=0,
                    help="also report results for N equal time periods (default 2 halves)")
    ap.add_argument("--cached", action="store_true",
                    help="reuse candles saved in bt_data/ (same data for every run)")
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

    data = None
    if args.cached:
        cached = {tf: load_csv("bt_data", tf) for tf in needed}
        if all(cached.values()):
            data = cached
            log("USING CACHED DATA from bt_data/")
        else:
            log("cache incomplete, downloading...")
    if data is None:
        data = download(needed, targets)
        for tf in needed:
            save_csv("bt_data", tf, data[tf])

    os.makedirs(args.out, exist_ok=True)

    for spec in specs:
        name, mod, applied = load_strategy(spec)
        log("\nSTRATEGY: %s" % name)
        log("  spread=%.2f slip=%.2f risk=%.1f%%" % (args.spread, args.slip, args.risk_percent))
        trades, base, reasons, diag = simulate(mod, data, args.spread, args.slip, args.capital, args.risk_percent)

        full = stats(trades, base, args.risk_percent)
        
        log("\nDIAGNOSTICS:")
        log("  evaluations    : %d" % diag["evaluations"])
        log("  signals        : %d" % diag["signals"])
        log("  entered        : %d" % diag["entered"])
        log("  skipped (vol)  : %d" % diag["skipped_vol"])
        
        if reasons:
            log("\nWHY NO TRADE (top 5):")
            for text, cnt in reasons.most_common(5):
                log("  %5.1f%%  %s" % (cnt / max(1, diag["evaluations"]) * 100, text))

        if full["n"] == 0:
            log("  no trades")
            continue
            
        log("\nALL TRADES:")
        log("  trades: %d (%.1f per month) | win rate: %.1f%%" % (full["n"], full["per_month"], full["win_rate"]))
        log("  profit factor: %.2f | avg R: %+.2f | total: %+.1f R" % (full["pf"], full["avg_r"], full["total_r"]))
        log("  max drawdown: %.1f R | longest losing streak: %d" % (full["max_dd_r"], full["max_streak"]))
        log("  with %.1f%% risk/trade: %+.1f%% return, max drawdown %.1f%%" % (args.risk_percent, full["ret_1pct"], full["dd_1pct"]))

        if args.split and args.split >= 2:
            wu = getattr(mod, "WARMUP", 2600)
            bars_ = data[base]
            report_split(trades, bars_[wu]["t"], bars_[-1]["t"] + TF_SEC[base],
                         args.split, base, args.risk_percent)

    return 0

if __name__ == "__main__":
    try: sys.exit(main())
    except SystemExit: raise
    except Exception as e:
        import traceback; log("ERROR: %s" % e); lo
