"""
Backtest for AYMAN TRADER.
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


# ======================================================================
# CSV I/O — accepts multiple file naming conventions and column names
# ======================================================================
def get_candidates(tf):
    """Return possible CSV filenames for a given timeframe."""
    if tf == "1H":
        return ["1H.csv", "H1.csv", "BITCOIN_H1.csv", "BITCOIN_1H.csv"]
    if tf == "1M":
        return ["1M.csv", "M1.csv", "BITCOIN_M1.csv", "BITCOIN_1M.csv"]
    m = tf.replace("M", "")
    return ["%s.csv" % tf, "M%s.csv" % m, "BITCOIN_M%s.csv" % m, "BITCOIN_%s.csv" % tf]


def save_csv(directory, tf, bars):
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "%s.csv" % tf), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "o", "h", "l", "c"])
        for b in bars:
            w.writerow([b["t"], "%.5f" % b["o"], "%.5f" % b["h"], "%.5f" % b["l"], "%.5f" % b["c"]])


def _parse_time(val):
    val = str(val).strip()
    try:
        v = int(val)
        if v > 10000000000:  # if timestamp is in milliseconds
            v //= 1000
        return v
    except ValueError:
        pass
    formats = [
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
        "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y.%m.%d",
        "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
        "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y",
        "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(val, fmt)
            return int(dt.replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            pass
    raise ValueError("Cannot parse time: %s" % val)


def load_csv(directory, tf):
    path = None
    for c in get_candidates(tf):
        p = os.path.join(directory, c)
        if os.path.exists(p):
            path = p
            break
    if not path:
        return None
    bars = []
    with open(path, encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            return None
        
        # Normalize headers (e.g. 'Open' -> 'open')
        reader.fieldnames = [str(x).strip().lower() for x in reader.fieldnames]
        
        t_key = next((k for k in ['t', 'time', 'timestamp', 'date', 'datetime'] if k in reader.fieldnames), None)
        o_key = next((k for k in ['o', 'open'] if k in reader.fieldnames), None)
        h_key = next((k for k in ['h', 'high'] if k in reader.fieldnames), None)
        l_key = next((k for k in ['l', 'low'] if k in reader.fieldnames), None)
        c_key = next((k for k in ['c', 'close'] if k in reader.fieldnames), None)
        
        if not all([t_key, o_key, h_key, l_key, c_key]):
            raise ValueError("CSV %s missing required columns. Found headers: %s" % (path, reader.fieldnames))
            
        for row in reader:
            try:
                bars.append({
                    "t": _parse_time(row[t_key]),
                    "o": float(row[o_key]),
                    "h": float(row[h_key]),
                    "l": float(row[l_key]),
                    "c": float(row[c_key])
                })
            except Exception:
                continue  # Skip malformed rows
    bars.sort(key=lambda b: b["t"])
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
        raise RuntimeError("cTrader secrets are missing (CTRADER_CLIENT_ID / SECRET / ACCESS_TOKEN)")

    COUNT = 3000
    store = {tf: {} for tf in tfs}
    st = {"err": None, "account": None, "symbol": None, "to": 0, "empty": 0, "done": False}
    client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)

    def stop():
        if st["done"]:
            return
        st["done"] = True
        try:
            client.stopService()
        except Exception:
            pass
        if reactor.running:
            reactor.stop()

    def fail(msg):
        log("DOWNLOAD ERROR: %s" % msg)
        st["err"] = msg
        stop()

    def send(req, ok, what):
        def on_resp(resp):
            try:
                m = Protobuf.extract(resp)
            except Exception as e:
                return fail("%s: cannot read response (%s)" % (what, e))
            name = type(m).__name__
            if "Error" in name:
                return fail("%s: %s %s %s" % (what, name, getattr(m, "errorCode", "?"),
                                             getattr(m, "description", "")))
            try:
                ok(m)
            except Exception as e:
                fail("%s: %s: %s" % (what, type(e).__name__, e))

        def on_fail(f):
            fail("%s: %s" % (what, f.getErrorMessage()))

        try:
            d = client.send(req)
            d.addTimeout(40, reactor)
            d.addCallbacks(on_resp, on_fail)
        except Exception as e:
            fail("%s: send failed %s" % (what, e))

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
        if idx >= len(tfs):
            return stop()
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
        try:
            req.count = COUNT
        except Exception:
            pass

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
        for s in m.symbol:
            if s.symbolName.upper().replace("/", "") == config.SYMBOL_NAME:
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
        if not demo:
            return fail("no DEMO account for this token")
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
    reactor.callLater(60 + 40 * len(tfs) * 12, lambda: fail("overall download timeout"))
    client.startService()
    reactor.run()

    if st["err"]:
        raise RuntimeError(st["err"])

    now = time.time()
    out = {}
    for tf in tfs:
        bars = sorted(store[tf].values(), key=lambda b: b["t"])
        bars = [b for b in bars if b["t"] + TF_SEC[tf] <= now]
        out[tf] = bars[-targets[tf]:]
        if out[tf]:
            log("%s READY: %d candles (%s -> %s)"
                % (tf, len(out[tf]), fmt_ts(out[tf][0]["t"]), fmt_ts(out[tf][-1]["t"])))
        else:
            log("%s: NO CANDLES" % tf)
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
        if not hasattr(mod, k):
            raise SystemExit("Strategy %s has no parameter %s" % (name, k))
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
    max_hold = getattr(mod, "MAX_HOLD_BARS", 288)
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
                loss = -(pos["risk"] + slip) / pos["risk"]
                pos["R"] += pos["remain"] * loss
                pos["reason"] = "SL"
                closed = True
            else:
                if not pos["tp1_hit"] and d * (best - pos["tp1"]) >= 0:
                    pos["R"] += 0.5 * pos["r1"]
                    pos["remain"] = 0.5
                    pos["tp1_hit"] = True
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

        if (i - warmup) % eval_step != 0:
            continue
        T = c["t"] + TF_SEC[base]
        snap = {tf: [] for tf in ("1M", "5M", "15M", "1H")}
        for tf in needs:
            if tf == base:
                k = i + 1
            else:
                if tf not in close_times:
                    continue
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
        bull_s = res.get("raw_bull_score")
        bear_s = res.get("raw_bear_score")
        if isinstance(bull_s, (int, float)):
            diag["bull_scores"].append(bull_s)
        if isinstance(bear_s, (int, float)):
            diag["bear_scores"].append(bear_s)

        sig = res.get("signal", "WAIT")
        if sig == "WAIT":
            diag["waits"] += 1
            if isinstance(bull_s, (int, float)) and isinstance(bear_s, (int, float)):
                if bull_s > bear_s:
                    diag["buy_candidates"] += 1
                elif bear_s > bull_s:
                    diag["sell_candidates"] += 1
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

    if errors:
        log("  (%d strategy errors in total)" % errors)

    return trades, base, reasons_counter, diag


# ======================================================================
# Stats
# ======================================================================
def stats(trades, base, risk_percent=1.0):
    n = len(trades)
    if n == 0:
        return {"n": 0, "risk_pct": risk_percent}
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
        if r < 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0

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
        "per_month": n / (span_days / 30.4),
        "avg_hours": sum(t["bars"] for t in trades) / n * TF_SEC[base] / 3600.0,
        "avg_sl_pips": sum(t["risk_pips"] for t in trades) / n,
        "risk_pct": risk_percent,
    }


def stats_lines(s):
    if s["n"] == 0:
        return ["  no trades"]
    pf = "inf" if s["pf"] == float("inf") else "%.2f" % s["pf"]
    return [
        "  trades: %d (%.1f per month) | win rate: %.1f%%" % (s["n"], s["per_month"], s["win_rate"]),
        "  profit factor: %s | avg R per trade: %+.2f | total: %+.1f R" % (pf, s["avg_r"], s["total_r"]),
        "  max drawdown: %.1f R | longest losing streak: %d" % (s["max_dd_r"], s["max_streak"]),
        "  with %g%% risk/trade: %+.1f%% return, max drawdown %.1f%%"
            % (s.get("risk_pct", 1.0), s["ret_1pct"], s["dd_1pct"]),
        "  avg SL: %.2f %s | avg time in trade: %.1f h" % (s["avg_sl_pips"], config.UNIT, s["avg_hours"]),
    ]


def verdict(full, a, b):
    if full["n"] < 30:
        return "NOT ENOUGH TRADES (%d) - result is not statistically meaningful" % full["n"]
    if full["pf"] < 1.0 or full["avg_r"] <= 0:
        return "LOSING - do not use"
    if a["n"] < 10 or b["n"] < 10:
        return "TOO FEW TRADES in one half to judge stability"
    if a["pf"] > 1.15 and b["pf"] > 1.15:
        return "PROMISING - profitable in both halves (still test on Demo before trusting)"
    if full["pf"] > 1.0:
        return "UNSTABLE - profitable overall but not in both halves"
    return "LOSING - do not use"


def write_trades(path, trades):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["open_time_utc", "close_time_utc", "dir", "entry", "sl",
                    "risk_pips", "R", "reason", "bars"])
        for t in trades:
            w.writerow([fmt_ts(t["open_t"]), fmt_ts(t["close_t"]), t["dir"],
                        "%.5f" % t["entry"], "%.5f" % t["sl"], "%.1f" % t["risk_pips"],
                        "%.3f" % t["R"], t["reason"], t["bars"]])


def print_diagnostics(diag, evaluated):
    log("")
    log("DIAGNOSTICS:")
    log("  evaluations    : %d" % diag["evaluations"])
    log("  waits          : %d (%.1f%%)"
        % (diag["waits"], 100.0 * diag["waits"] / max(1, diag["evaluations"])))
    log("  buy signals    : %d" % diag["buys"])
    log("  sell signals   : %d" % diag["sells"])
    log("  buy candidates : %d" % diag["buy_candidates"])
    log("  sell candidates: %d" % diag["sell_candidates"])
    log("  signal ready   : %d (score >= required)" % diag["signal_ready"])
    log("  entered        : %d" % diag["entered"])
    log("  skipped (risk) : %d" % diag["skipped_risk"])
    if diag["bull_scores"]:
        bs = diag["bull_scores"]
        log("  bull score     : min=%d max=%d avg=%.2f"
            % (min(bs), max(bs), sum(bs) / len(bs)))
    if diag["bear_scores"]:
        bs = diag["bear_scores"]
        log("  bear score     : min=%d max=%d avg=%.2f"
            % (min(bs), max(bs), sum(bs) / len(bs)))
    if diag["score_hist"]:
        log("  score histogram of READY signals: %s"
            % dict(sorted(diag["score_hist"].items())))


# ======================================================================
# Main
# ======================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategies", default="strategy")
    ap.add_argument("--days-1h", type=float, default=730)
    ap.add_argument("--days-15m", type=float, default=365)
    ap.add_argument("--days-5m", type=float, default=365)
    ap.add_argument("--days-1m", type=float, default=14)
    ap.add_argument("--spread", type=float, default=config.BT_DEFAULT_SPREAD,
                    help="spread in price units (USD for BTC)")
    ap.add_argument("--slip", "--slippage", type=float, default=config.BT_DEFAULT_SLIP,
                    dest="slip",
                    help="slippage in price units (applied at entry and stop)")
    ap.add_argument("--capital", type=float, default=1000.0,
                    help="starting capital in USD (used only with --commission)")
    ap.add_argument("--risk-percent", type=float, default=1.0,
                    help="risk per trade as %% of capital (equity curve)")
    ap.add_argument("--commission", type=float, default=0.0,
                    help="round-trip commission in USD per trade")
    ap.add_argument("--csv-dir", default="",
                    help="load candles from this folder instead of downloading")
    ap.add_argument("--data-dir", default="bt_data")
    ap.add_argument("--out", "--output", default="bt_out", dest="out")
    args = ap.parse_args()

    log("==========================================")
    log("AYMAN TRADER - BACKTEST")
    log("==========================================")
    log("Capital: %.2f USD | risk/trade: %.2f%% | spread: %.2f USD | slip: %.2f USD | commission: %.2f USD/trade"
        % (args.capital, args.risk_percent, args.spread, args.slip, args.commission))

    specs = [s.strip() for s in args.strategies.split(";") if s.strip()]
    loaded = [load_strategy(s) for s in specs]

    needed = []
    for _, mod, _ in loaded:
        for tf in list(getattr(mod, "NEEDS", DEFAULT_NEEDS)) + [getattr(mod, "BASE_TF", "5M")]:
            if tf not in needed:
                needed.append(tf)
    days = {"1H": args.days_1h, "15M": args.days_15m, "5M": args.days_5m, "1M": args.days_1m}
    targets = {tf: target_bars(tf, days[tf]) for tf in needed}
    log("Timeframes: %s" % ", ".join("%s (%d bars)" % (tf, targets[tf]) for tf in needed))

    # ---- Auto-detect CSV data in bt_data/, data/, or current folder ----
    if not args.csv_dir:
        possible_dirs = [args.data_dir, "data", "."]
        for d in possible_dirs:
            if not os.path.isdir(d):
                continue
            log("Looking inside folder '%s'... found files: %s" % (d, os.listdir(d)))
            missing = []
            for tf in needed:
                found = any(os.path.exists(os.path.join(d, c)) for c in get_candidates(tf))
                if not found:
                    missing.append(tf)
            if not missing:
                log("--> Using existing CSV data from %s/" % d)
                args.csv_dir = d
                break
            else:
                log("--> WARNING: %s/ exists but missing: %s" % (d, ", ".join(missing)))

    data = {}
    if args.csv_dir:
        for tf in needed:
            bars = load_csv(args.csv_dir, tf)
            if not bars:
                raise SystemExit("Missing %s.csv in %s" % (tf, args.csv_dir))
            data[tf] = bars[-targets[tf]:]
            log("%s loaded: %d candles (%s -> %s)" % (tf, len(data[tf]),
                fmt_ts(data[tf][0]["t"]), fmt_ts(data[tf][-1]["t"])))
    else:
        data = download(needed, targets)
        for tf in needed:
            save_csv(args.data_dir, tf, data[tf])

    os.makedirs(args.out, exist_ok=True)
    summary = []
    log("")
    log("Spread %.2f %s | slippage %.2f %s | one trade at a time | SL checked before TP in same candle"
        % (args.spread, config.UNIT, args.slip, config.UNIT))

    for spec in specs:
        name, mod, applied = load_strategy(spec)
        label = name + (" [%s]" % ", ".join(applied) if applied else "")
        log("")
        log("------------------------------------------")
        log("STRATEGY: %s" % label)
        t0 = time.time()
        trades, base, reasons, diag = simulate(mod, data, args.spread, args.slip)

        if args.commission > 0 and args.capital > 0 and args.risk_percent > 0:
            risk_amount_usd = args.capital * args.risk_percent / 100.0
            commission_r = args.commission / risk_amount_usd
            for t in trades:
                t["R"] -= commission_r
            log("Commission applied: %.4f R per trade (%.2f USD / %.2f USD risk)"
                % (commission_r, args.commission, risk_amount_usd))

        full = stats(trades, base, args.risk_percent)
        cut = int(len(trades) * 0.7)
        first = stats(trades[:cut], base, args.risk_percent)
        second = stats(trades[cut:], base, args.risk_percent)
        period = "%s -> %s" % (fmt_ts(data[base][0]["t"]), fmt_ts(data[base][-1]["t"]))
        log("Period: %s (simulation %.0fs)" % (period, time.time() - t0))
        log("ALL TRADES:")
        for line in stats_lines(full):
            log(line)
        if full["n"] >= 10:
            log("FIRST 70% OF TRADES (in-sample):")
            for line in stats_lines(first):
                log(line)
            log("LAST 30% OF TRADES (out-of-sample):")
            for line in stats_lines(second):
                log(line)
            v = verdict(full, first, second)
        else:
            v = "NOT ENOUGH TRADES (%d)" % full["n"]
        log("VERDICT: %s" % v)
        print_diagnostics(diag, diag["evaluations"])
        if reasons:
            log("")
            log("WHY NO TRADE (top reasons over %d evaluations):" % diag["evaluations"])
            for text, cnt in reasons.most_common(8):
                log("  %5.1f%%  %s" % (cnt / max(1, diag["evaluations"]) * 100, text))
        safe = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in spec)[:60]
        write_trades(os.path.join(args.out, "trades_%s.csv" % safe), trades)
        summary.append("%s | trades %d | win %.0f%% | PF %s | avg R %+.2f | %s" % (
            label, full["n"], full.get("win_rate", 0),
            ("inf" if full.get("pf") == float("inf") else "%.2f" % full.get("pf", 0)),
            full.get("avg_r", 0), v.split(" - ")[0]))

    log("")
    log("==========================================")
    log("SUMMARY")
    for line in summary:
        log(line)
    with open(os.path.join(args.out, "summary.txt"), "w") as f:
        f.write("\n".join(summary) + "\n")
    log("")
    log("Trade lists saved in %s/ (download them from the workflow Artifacts)" % args.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:
        import traceback
        log("ERROR: %s: %s" % (type(e).__name__, e))
        log(traceback.format_exc())
        sys.exit(1)
