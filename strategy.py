"""
AYMAN TRADER - Multi-engine BTC/USD strategy.

Engines (max 13 points):
  H1 trend            : 0 / 1 / 2
  M15 trend           : 0 / 1 / 2
  M15 FVG             : 0 / 2
  M15 Order Block     : 0 / 2
  M15 Liquidity Sweep : 0 / 2
  M5 RSI momentum     : 0 / 1 / 2
  ATR volatility      : 0 / 1
Entry requires score >= MIN_SIGNAL_SCORE (7). Counter-trend needs +2.

NO LOOKAHEAD:
  - analyze() copies snap, then drops any candle whose close time
    (t + TF_SECONDS[tf]) is strictly AFTER T = close of last base candle.
  - All indicator windows therefore only see fully-closed data.
"""

import time

import config
from indicators import (
    ema, atr, rsi, swing_low, swing_high,
    detect_trend, detect_fvg, detect_order_block, detect_liquidity_sweep,
)

# ---- backtest metadata ----
BASE_TF = "5M"
NEEDS = ["5M", "15M", "1H"]
SNAP_BARS = {"5M": 220, "15M": 220, "1H": 220}
WARMUP = 2600
EVAL_STEP = 1
MAX_HOLD_BARS = 288

# ---- strategy parameters (overridable from backtest.py) ----
EMA_FAST = 20
EMA_SLOW = 50
RSI_PERIOD = 14
ATR_PERIOD = 14
ATR_SL_MULT = 2.0
FVG_LOOKBACK = 40
OB_LOOKBACK = 40
SWEEP_LOOKBACK = 40
TP1_R = 1.5
TP2_R = 3.0
TP3_R = 5.0
TREND_MIN_SEP_PCT = 0.05


def _wait(reasons, market, price, spread, bull=0, bear=0, required=0):
    return {
        "signal": "WAIT",
        "reasons": reasons,
        "market": market,
        "price": price,
        "spread_pips": spread,
        "score": 0,
        "raw_bull_score": bull,
        "raw_bear_score": bear,
        "required_score": required,
        "direction_chosen": "NEUTRAL",
        "confidence": 0,
        "time": time.time(),
    }


def _sanitize(snap):
    """Return a fresh dict whose lists contain only candles closed by T."""
    base_arr = list(snap.get(BASE_TF) or [])
    if not base_arr:
        return None, None
    T = base_arr[-1]["t"] + config.TF_SECONDS[BASE_TF]
    clean = {}
    for tf in ("1M", "5M", "15M", "1H"):
        arr = list(snap.get(tf) or [])
        sec = config.TF_SECONDS[tf]
        clean[tf] = [c for c in arr if c["t"] + sec <= T]
    return clean, T


def analyze(snap, bid, ask):
    spread = (ask - bid) / config.PIP
    price = (bid + ask) / 2.0

    clean, T = _sanitize(snap)
    if clean is None:
        return _wait(["No base candles"], [], price, spread)
    snap = clean

    c5 = snap.get("5M") or []
    c15 = snap.get("15M") or []
    c1h = snap.get("1H") or []

    if len(c5) < 100:
        return _wait(["Not enough 5M candles (%d/100)" % len(c5)], [], price, spread)
    if len(c15) < 100:
        return _wait(["Not enough 15M candles (%d/100)" % len(c15)], [], price, spread)
    if len(c1h) < 100:
        return _wait(["Not enough 1H candles (%d/100)" % len(c1h)], [], price, spread)
    if spread > config.MAX_SPREAD_PIPS:
        return _wait(["Spread %.2f > %.2f %s" % (spread, config.MAX_SPREAD_PIPS, config.UNIT)], [], price, spread)

    market = []
    bull, bear = 0, 0
    rb, rs = [], []

    # ---- 1) H1 trend (0-2) ----
    h1_trend, h1_info = detect_trend(c1h, EMA_FAST, EMA_SLOW, TREND_MIN_SEP_PCT)
    market.append("H1: %s | %s" % (h1_trend, h1_info))
    if h1_trend == "BULLISH":
        bull += 2; rb.append("H1 trend BULLISH (%s)" % h1_info)
    elif h1_trend == "BEARISH":
        bear += 2; rs.append("H1 trend BEARISH (%s)" % h1_info)
    else:
        bull += 1; bear += 1  # neutral helps neither side fully

    # ---- 2) M15 trend (0-2) ----
    m15_trend, m15_info = detect_trend(c15, EMA_FAST, EMA_SLOW, TREND_MIN_SEP_PCT)
    market.append("M15: %s | %s" % (m15_trend, m15_info))
    if m15_trend == "BULLISH":
        bull += 2; rb.append("M15 trend BULLISH")
    elif m15_trend == "BEARISH":
        bear += 2; rs.append("M15 trend BEARISH")
    else:
        bull += 1; bear += 1

    # ---- 3) FVG on M15 (0 or 2) ----
    fvg_b = detect_fvg(c15, "BUY", FVG_LOOKBACK)
    fvg_s = detect_fvg(c15, "SELL", FVG_LOOKBACK)
    if fvg_b:
        bull += 2; rb.append("Bullish FVG %.2f-%.2f" % (fvg_b["low"], fvg_b["high"]))
        market.append("FVG: BULLISH (%.2f-%.2f)" % (fvg_b["low"], fvg_b["high"]))
    elif fvg_s:
        bear += 2; rs.append("Bearish FVG %.2f-%.2f" % (fvg_s["low"], fvg_s["high"]))
        market.append("FVG: BEARISH (%.2f-%.2f)" % (fvg_s["low"], fvg_s["high"]))
    else:
        market.append("FVG: NONE")

    # ---- 4) Order Block on M15 (0 or 2) ----
    ob_b = detect_order_block(c15, "BUY", OB_LOOKBACK)
    ob_s = detect_order_block(c15, "SELL", OB_LOOKBACK)
    # Choose the more recent of the two
    if ob_b and (not ob_s or ob_b["index"] >= ob_s["index"]):
        bull += 2; rb.append("Bullish OB @ %.2f" % ob_b["mid"])
        market.append("OB: BULLISH @ %.2f" % ob_b["mid"])
    elif ob_s:
        bear += 2; rs.append("Bearish OB @ %.2f" % ob_s["mid"])
        market.append("OB: BEARISH @ %.2f" % ob_s["mid"])
    else:
        market.append("OB: NONE")

    # ---- 5) Liquidity sweep on M15 (0 or 2) ----
    sw_b = detect_liquidity_sweep(c15, "BUY", SWEEP_LOOKBACK)
    sw_s = detect_liquidity_sweep(c15, "SELL", SWEEP_LOOKBACK)
    if sw_b and (not sw_s or sw_b["index"] >= sw_s["index"]):
        bull += 2; rb.append("Liquidity swept below %.2f" % sw_b["level"])
        market.append("Sweep: BULLISH @ %.2f" % sw_b["level"])
    elif sw_s:
        bear += 2; rs.append("Liquidity swept above %.2f" % sw_s["level"])
        market.append("Sweep: BEARISH @ %.2f" % sw_s["level"])
    else:
        market.append("Sweep: NONE")

    # ---- 6) M5 RSI momentum (0/1/2) ----
    rsi_val = rsi([c["c"] for c in c5], RSI_PERIOD)
    if rsi_val is None:
        market.append("RSI: N/A")
    else:
        market.append("RSI(14) %.1f" % rsi_val)
        if 52 < rsi_val < 72:
            bull += 2; rb.append("RSI %.1f bullish momentum" % rsi_val)
        elif 28 < rsi_val < 48:
            bear += 2; rs.append("RSI %.1f bearish momentum" % rsi_val)
        elif 48 <= rsi_val <= 52:
            bull += 1; bear += 1
            market.append("RSI neutral")

    # ---- 7) ATR volatility filter (0 or 1) ----
    atr_val = atr(c5, ATR_PERIOD)
    if atr_val is None or atr_val <= 0:
        return _wait(["ATR not ready"], market, price, spread, bull, bear)
    # require ATR within a sane band relative to the last 100 candles avg
    recent_ranges = [c["h"] - c["l"] for c in c5[-100:]]
    avg_range = sum(recent_ranges) / len(recent_ranges) if recent_ranges else 0.0
    vol_ok = avg_range > 0 and 0.5 * avg_range <= atr_val <= 2.5 * avg_range
    market.append("ATR %.2f | avg100 %.2f | %s" % (atr_val, avg_range, "OK" if vol_ok else "OUT OF BAND"))
    if vol_ok:
        bull += 1; bear += 1

    # ---- decide direction ----
    if bull > bear:
        direction = "BUY"
        score = bull
        reasons = rb
    elif bear > bull:
        direction = "SELL"
        score = bear
        reasons = rs
    else:
        return _wait(["Bull and bear tied (%d / %d)" % (bull, bear)],
                     market, price, spread, bull, bear)

    counter_trend = (direction == "BUY" and h1_trend == "BEARISH") or \
                    (direction == "SELL" and h1_trend == "BULLISH")
    required = config.MIN_SIGNAL_SCORE + (config.COUNTER_TREND_EXTRA_SCORE if counter_trend else 0)

    if score < required:
        return _wait(["Score %d < required %d%s" % (score, required, " (counter-trend)" if counter_trend else "")],
                     market, price, spread, bull, bear, required)

    # ---- SL / TP ----
    d = 1 if direction == "BUY" else -1
    entry = ask if d == 1 else bid

    if d == 1:
        recent_low = swing_low(c5, 20)
        if recent_low is None:
            recent_low = entry - config.MIN_SL_PIPS * config.PIP
        sl = min(recent_low - atr_val * 0.2, entry - config.MIN_SL_PIPS * config.PIP)
        risk = entry - sl
        if risk > config.MAX_SL_PIPS * config.PIP:
            risk = config.MAX_SL_PIPS * config.PIP
            sl = entry - risk
    else:
        recent_high = swing_high(c5, 20)
        if recent_high is None:
            recent_high = entry + config.MIN_SL_PIPS * config.PIP
        sl = max(recent_high + atr_val * 0.2, entry + config.MIN_SL_PIPS * config.PIP)
        risk = sl - entry
        if risk > config.MAX_SL_PIPS * config.PIP:
            risk = config.MAX_SL_PIPS * config.PIP
            sl = entry + risk

    tp1 = entry + d * risk * TP1_R
    tp2 = entry + d * risk * TP2_R
    tp3 = entry + d * risk * TP3_R

    reasons = list(reasons)
    reasons.append("Score %d/%d (required %d%s)" % (score, 13, required,
                    ", counter-trend" if counter_trend else ""))
    reasons.append("SL = %.2f %s (risk %.2f %s), TP1=%.2f TP2=%.2f TP3=%.2f"
                   % (risk, config.UNIT, risk, config.UNIT, tp1, tp2, tp3))

    quality = "H1/M15 aligned" if (direction == "BUY" and h1_trend == "BULLISH") or \
                                  (direction == "SELL" and h1_trend == "BEARISH") else "counter-trend"

    r = lambda x: round(x, config.DIGITS)
    return {
        "signal": direction,
        "price": price, "bid": bid, "ask": ask, "spread_pips": spread,
        "entry": r(entry), "sl": r(sl),
        "tp1": r(tp1), "tp2": r(tp2), "tp3": r(tp3),
        "rr": TP1_R, "risk_pips": round(risk / config.PIP, 2),
        "score": score,
        "raw_bull_score": bull,
        "raw_bear_score": bear,
        "required_score": required,
        "direction_chosen": direction,
        "confidence": min(10, max(1, int(round(score * 10.0 / 13.0)))),
        "quality": quality,
        "setup": "Multi-engine %s (%s)" % (direction.lower(), quality),
        "entry_type": "Market",
        "reasons": reasons,
        "market": market,
        "parts": [],
        "time": time.time(),
    }
