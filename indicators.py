"""
Pure indicator and pattern functions. No I/O, no side effects, no lookahead.
All functions receive lists of bar dicts {t,o,h,l,c} and operate only on
candles that the caller has already confirmed are CLOSED.
"""


def ema(values, period):
    if len(values) < period:
        return None
    k = 2.0 / (period + 1.0)
    e = float(sum(values[:period])) / period
    for v in values[period:]:
        e = v * k + e * (1.0 - k)
    return e


def ema_series(values, period):
    if len(values) < period:
        return []
    k = 2.0 / (period + 1.0)
    out = [float(sum(values[:period])) / period]
    for v in values[period:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def atr(cands, period=14):
    if len(cands) < period + 1:
        return None
    trs = []
    for i in range(1, len(cands)):
        h, l, pc = cands[i]["h"], cands[i]["l"], cands[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a


def rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gains.append(d); losses.append(0.0)
        else:
            gains.append(0.0); losses.append(-d)
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
    if al == 0:
        return 100.0
    rs = ag / al
    return 100.0 - 100.0 / (1.0 + rs)


def swing_low(cands, lookback):
    if len(cands) < lookback:
        return None
    return min(c["l"] for c in cands[-lookback:])


def swing_high(cands, lookback):
    if len(cands) < lookback:
        return None
    return max(c["h"] for c in cands[-lookback:])


def detect_trend(cands, ema_fast=20, ema_slow=50, min_sep_pct=0.05):
    """("BULLISH"|"BEARISH"|"NEUTRAL", description)"""
    closes = [c["c"] for c in cands]
    if len(closes) < ema_slow + 2:
        return "NEUTRAL", "not enough candles"
    fast = ema(closes, ema_fast)
    slow = ema(closes, ema_slow)
    if fast is None or slow is None or slow == 0:
        return "NEUTRAL", "EMAs not ready"
    sep = (fast - slow) / slow * 100.0
    if fast > slow and sep >= min_sep_pct:
        return "BULLISH", "EMA%d>%d (+%.3f%%)" % (ema_fast, ema_slow, sep)
    if fast < slow and sep <= -min_sep_pct:
        return "BEARISH", "EMA%d<%d (%.3f%%)" % (ema_fast, ema_slow, sep)
    return "NEUTRAL", "EMAs flat (%.3f%%)" % sep


def detect_fvg(cands, direction, lookback=40):
    """Most recent unfilled fair value gap in direction."""
    n = len(cands)
    if n < 3:
        return None
    start = max(2, n - lookback)
    for i in range(n - 1, start - 1, -1):
        a, b = cands[i - 2], cands[i]
        if direction == "BUY":
            if b["l"] > a["h"]:
                return {"low": a["h"], "high": b["l"], "index": i, "gap": b["l"] - a["h"]}
        else:
            if b["h"] < a["l"]:
                return {"low": b["h"], "high": a["l"], "index": i, "gap": a["l"] - b["h"]}
    return None


def detect_order_block(cands, direction, lookback=40, move_mult=1.5):
    """Most recent order block in direction."""
    n = len(cands)
    if n < 20:
        return None
    start = max(20, n - lookback)
    ranges = [c["h"] - c["l"] for c in cands[-lookback:]]
    avg_range = sum(ranges) / len(ranges) if ranges else 0.0
    if avg_range <= 0:
        return None
    strong = avg_range * move_mult
    for i in range(n - 1, start - 1, -1):
        c = cands[i]
        body = c["c"] - c["o"]
        if direction == "BUY" and body > strong:
            for j in range(i - 1, max(start - 1, i - 6), -1):
                if cands[j]["c"] < cands[j]["o"]:
                    return {
                        "mid": (cands[j]["h"] + cands[j]["l"]) / 2.0,
                        "high": cands[j]["h"],
                        "low": cands[j]["l"],
                        "index": j,
                    }
        if direction == "SELL" and -body > strong:
            for j in range(i - 1, max(start - 1, i - 6), -1):
                if cands[j]["c"] > cands[j]["o"]:
                    return {
                        "mid": (cands[j]["h"] + cands[j]["l"]) / 2.0,
                        "high": cands[j]["h"],
                        "low": cands[j]["l"],
                        "index": j,
                    }
    return None


def detect_liquidity_sweep(cands, direction, lookback=40):
    """Recent candle that wicked through a prior swing and closed back."""
    n = len(cands)
    if n < lookback + 5:
        return None
    window = cands[-lookback:]
    mid = len(window) // 2
    if direction == "BUY":
        prior = [c["l"] for c in window[:mid]]
        if not prior:
            return None
        level = min(prior)
        for j in range(mid, len(window)):
            c = window[j]
            if c["l"] < level and c["c"] > level:
                return {"level": level, "index": n - lookback + j}
        return None
    else:
        prior = [c["h"] for c in window[:mid]]
        if not prior:
            return None
        level = max(prior)
        for j in range(mid, len(window)):
            c = window[j]
            if c["h"] > level and c["c"] < level:
                return {"level": level, "index": n - lookback + j}
        return None
