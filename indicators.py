"""Pure indicator and pattern functions. No I/O, no lookahead."""

def ema(values, period):
    if len(values) < period: return None
    k = 2.0 / (period + 1.0)
    e = float(sum(values[:period])) / period
    for v in values[period:]:
        e = v * k + e * (1.0 - k)
    return e

def atr(cands, period=14):
    if len(cands) < period + 1: return None
    trs = []
    for i in range(1, len(cands)):
        h, l, pc = cands[i]["h"], cands[i]["l"], cands[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a

def rsi(closes, period=14):
    if len(closes) < period + 1: return None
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
    fast = ema(closes, ema_fast)
    slow = ema(closes, ema_slow)
    if fast is None or slow is None or slow == 0: return "NEUTRAL", "EMAs not ready"
    sep = (fast - slow) / slow * 100.0
    if fast > slow and sep >= min_sep_pct: return "BULLISH", "EMA%d>%d (+%.3f%%)" % (ema_fast, ema_slow, sep)
    if fast < slow and sep <= -min_sep_pct: return "BEARISH", "EMA%d<%d (%.3f%%)" % (ema_fast, ema_slow, sep)
    return "NEUTRAL", "EMAs flat (%.3f%%)" % sep

def detect_fvg(cands, direction, lookback=40, max_bars_old=None):
    n = len(cands)
    if n < 3: return None
    start = max(2, n - lookback)
    candidates = []
    for i in range(n - 1, start - 1, -1):
        a, b = cands[i - 2], cands[i]
        if direction == "BUY" and b["l"] > a["h"]:
            low, high = a["h"], b["l"]
            mitigated = any(cands[j]["c"] < low for j in range(i + 1, n))
            if not mitigated:
                candidates.append({"low": low, "high": high, "index": i, "gap": high - low, "bars_old": n - 1 - i})
        elif direction == "SELL" and b["h"] < a["l"]:
            low, high = b["h"], a["l"]
            mitigated = any(cands[j]["c"] > high for j in range(i + 1, n))
            if not mitigated:
                candidates.append({"low": low, "high": high, "index": i, "gap": high - low, "bars_old": n - 1 - i})
    if not candidates: return None
    candidates.sort(key=lambda x: x["index"], reverse=True)
    best = candidates[0]
    if max_bars_old is not None and best["bars_old"] > max_bars_old:
        return None
    return best

def detect_order_block(cands, direction, lookback=40, move_mult=1.5, max_bars_old=None):
    n = len(cands)
    if n < 20: return None
    start = max(20, n - lookback)
    ranges = [c["h"] - c["l"] for c in cands[-lookback:]]
    avg_range = sum(ranges) / len(ranges) if ranges else 0.0
    if avg_range <= 0: return None
    strong = avg_range * move_mult
    candidates = []
    for i in range(n - 1, start - 1, -1):
        c = cands[i]
        body = c["c"] - c["o"]
        if direction == "BUY" and body > strong:
            for j in range(i - 1, max(start - 1, i - 6), -1):
                if cands[j]["c"] < cands[j]["o"]:
                    low, high = cands[j]["l"], cands[j]["h"]
                    mitigated = any(cands[k]["c"] < low for k in range(i + 1, n))
                    if not mitigated:
                        candidates.append({"mid": (high + low) / 2.0, "high": high, "low": low, "index": j, "bars_old": n - 1 - j})
                    break
        if direction == "SELL" and -body > strong:
            for j in range(i - 1, max(start - 1, i - 6), -1):
                if cands[j]["c"] > cands[j]["o"]:
                    low, high = cands[j]["l"], cands[j]["h"]
                    mitigated = any(cands[k]["c"] > high for k in range(i + 1, n))
                    if not mitigated:
                        candidates.append({"mid": (high + low) / 2.0, "high": high, "low": low, "index": j, "bars_old": n - 1 - j})
                    break
    if not candidates: return None
    candidates.sort(key=lambda x: x["index"], reverse=True)
    best = candidates[0]
    if max_bars_old is not None and best["bars_old"] > max_bars_old:
        return None
    return best

def detect_liquidity_sweep(cands, direction, lookback=40, max_bars_old=5):
    n = len(cands)
    if n < lookback + 5: return None
    window = cands[-lookback:]
    mid = len(window) // 2
    if direction == "BUY":
        prior = [c["l"] for c in window[:mid]]
        if not prior: return None
        level = min(prior)
        candidates = []
        for j in range(mid, len(window)):
            if window[j]["l"] < level and window[j]["c"] > level:
                bars_old = len(window) - 1 - j
                if bars_old <= max_bars_old:
                    candidates.append({"level": level, "index": n - lookback + j, "bars_old": bars_old})
        if not candidates: return None
        candidates.sort(key=lambda x: x["index"], reverse=True)
        return candidates[0]
    else:
        prior = [c["h"] for c in window[:mid]]
        if not prior: return None
        level = max(prior)
        candidates = []
        for j in range(mid, len(window)):
            if window[j]["h"] > level and window[j]["c"] < level:
                bars_old = len(window) - 1 - j
                if bars_old <= max_bars_old:
                    candidates.append({"level": level, "index": n - lookback + j, "bars_old": bars_old})
        if not candidates: return None
        candidates.sort(key=lambda x: x["index"], reverse=True)
        return candidates[0]
