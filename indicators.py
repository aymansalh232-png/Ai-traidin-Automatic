"""Pure indicator functions. Zones are recent, unmitigated and size-filtered."""


def ema(values, period):
    if len(values) < period: return None
    k = 2.0 / (period + 1.0)
    e = float(sum(values[:period])) / period
    for v in values[period:]:
        e = v * k + e * (1.0 - k)
    return e


def atr_series(cands, period=14):
    """Wilder ATR for every bar (last value == atr())."""
    if len(cands) < period + 1: return []
    trs = []
    for i in range(1, len(cands)):
        h, l, pc = cands[i]["h"], cands[i]["l"], cands[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:period]) / period
    out = [a]
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
        out.append(a)
    return out


def atr(cands, period=14):
    s = atr_series(cands, period)
    return s[-1] if s else None


def percentile_rank(values, x):
    """Percent of values <= x (0-100)."""
    if not values: return 50.0
    return 100.0 * sum(1 for v in values if v <= x) / len(values)


def rsi(closes, period=14):
    if len(closes) < period + 1: return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        if d > 0: gains.append(d); losses.append(0.0)
        else: gains.append(0.0); losses.append(-d)
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
    if al == 0: return 100.0
    return 100.0 - 100.0 / (1.0 + (ag / al))


def swing_low(cands, lookback):
    if len(cands) < lookback: return None
    return min(c["l"] for c in cands[-lookback:])


def swing_high(cands, lookback):
    if len(cands) < lookback: return None
    return max(c["h"] for c in cands[-lookback:])


def detect_trend(cands, ema_fast=20, ema_slow=50, min_sep_pct=0.05):
    closes = [c["c"] for c in cands]
    if len(closes) < ema_slow + 2: return "NEUTRAL", "not enough candles"
    fast = ema(closes, ema_fast); slow = ema(closes, ema_slow)
    if fast is None or slow is None or slow == 0: return "NEUTRAL", "EMAs not ready"
    sep = (fast - slow) / slow * 100.0
    if fast > slow and sep >= min_sep_pct: return "BULLISH", "EMA%d>%d (+%.3f%%)" % (ema_fast, ema_slow, sep)
    if fast < slow and sep <= -min_sep_pct: return "BEARISH", "EMA%d<%d (%.3f%%)" % (ema_fast, ema_slow, sep)
    return "NEUTRAL", "EMAs flat (%.3f%%)" % sep


def zone_near(price, low, high, tol):
    """True if price is inside the zone or within `tol` of it."""
    return (low - tol) <= price <= (high + tol)


def detect_fvg(cands, direction, lookback=40, max_bars_old=None,
               atr_val=None, min_gap_atr=0.2, unmitigated=True):
    """Most recent FVG that is big enough, young enough and not fully filled."""
    n = len(cands)
    if n < 3: return None
    start = max(2, n - lookback)
    if max_bars_old is not None:
        start = max(start, n - 1 - int(max_bars_old))
    for i in range(n - 1, start - 1, -1):
        a, b = cands[i - 2], cands[i]
        if direction == "BUY" and b["l"] > a["h"]:
            lo, hi = a["h"], b["l"]
        elif direction == "SELL" and b["h"] < a["l"]:
            lo, hi = b["h"], a["l"]
        else:
            continue
        if atr_val and (hi - lo) < min_gap_atr * atr_val:
            continue
        if unmitigated:
            later = cands[i + 1:]
            if direction == "BUY" and any(c["l"] <= lo for c in later): continue
            if direction == "SELL" and any(c["h"] >= hi for c in later): continue
        return {"low": lo, "high": hi, "index": i, "gap": hi - lo, "age": n - 1 - i}
    return None


def detect_order_block(cands, direction, lookback=40, move_mult=1.5,
                       max_bars_old=None, unmitigated=True):
    """Last opposite candle before an impulse; skipped if price closed through it."""
    n = len(cands)
    if n < 20: return None
    start = max(20, n - lookback)
    if max_bars_old is not None:
        start = max(start, n - 1 - int(max_bars_old))
    ranges = [c["h"] - c["l"] for c in cands[-lookback:]]
    avg_range = sum(ranges) / len(ranges) if ranges else 0.0
    if avg_range <= 0: return None
    strong = avg_range * move_mult
    for i in range(n - 1, start - 1, -1):
        c = cands[i]
        body = c["c"] - c["o"]
        if direction == "BUY" and body > strong:
            want_bear = True
        elif direction == "SELL" and -body > strong:
            want_bear = False
        else:
            continue
        for j in range(i - 1, max(start - 1, i - 6), -1):
            k = cands[j]
            is_bear = k["c"] < k["o"]
            if is_bear != want_bear:
                continue
            if unmitigated:
                after = cands[i + 1:]
                if direction == "BUY" and any(x["c"] < k["l"] for x in after): break
                if direction == "SELL" and any(x["c"] > k["h"] for x in after): break
            return {"mid": (k["h"] + k["l"]) / 2.0, "high": k["h"], "low": k["l"],
                    "index": j, "impulse": i, "age": n - 1 - j}
    return None


def detect_liquidity_sweep(cands, direction, lookback=40, max_bars_old=5):
    """Most recent sweep: wick takes the prior extreme, close returns back inside."""
    if max_bars_old is None: max_bars_old = 5
    max_bars_old = int(max_bars_old)
    n = len(cands)
    if n < lookback + max_bars_old + 2: return None
    for j in range(n - 1, n - 2 - max_bars_old, -1):
        prior = cands[j - lookback:j]
        if direction == "BUY":
            level = min(c["l"] for c in prior)
            if cands[j]["l"] < level and cands[j]["c"] > level:
                return {"level": level, "index": j, "age": n - 1 - j}
        else:
            level = max(c["h"] for c in prior)
            if cands[j]["h"] > level and cands[j]["c"] < level:
                return {"level": level, "index": j, "age": n - 1 - j}
    return None
        
