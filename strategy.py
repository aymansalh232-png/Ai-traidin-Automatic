"""Pullback strategy: H1 sets bias (filter), M15 unmitigated zone at price, M5 trigger.

Score (max 10): FVG 2 + OB 2 + Sweep 2 + M5 trigger 2 + M15 aligned 1 + RSI 1.
A zone at price (FVG or OB) is mandatory. Trades only in H1 direction.
"""
import time
import config
from indicators import (
    ema, atr, atr_series, percentile_rank, rsi, swing_low, swing_high,
    detect_trend, detect_fvg, detect_order_block, detect_liquidity_sweep, zone_near,
)


def _cfg(name, default):
    return getattr(config, name, default)


BASE_TF = "5M"
NEEDS = ["5M", "15M", "1H"]
SNAP_BARS = {"5M": 220, "15M": 220, "1H": 220}
WARMUP = 2600
EVAL_STEP = 1
MAX_HOLD_BARS = 216  # unchanged on purpose: test 96 separately, one change at a time

EMA_FAST = 20
EMA_SLOW = 50
RSI_PERIOD = 14
ATR_PERIOD = 14
FVG_LOOKBACK = 40
OB_LOOKBACK = 40
SWEEP_LOOKBACK = 40

# New knobs (override in config.py if you like)
MAX_SCORE = 10
REQUIRED_SCORE = _cfg("STRAT_MIN_SCORE", 6)
ZONE_NEAR_ATR = _cfg("ZONE_NEAR_ATR", 0.5)        # in units of M15 ATR
SL_BUFFER_ATR = _cfg("SL_BUFFER_ATR", 0.5)        # in units of M5 ATR, behind the structure
SL_SWING_BARS = _cfg("SL_SWING_BARS", 12)         # M5 bars for the swing extreme

# Already in your config, previously unused
ZONE_MAX_BARS_OLD = _cfg("ZONE_MAX_BARS_OLD", 30)
ZONE_REQUIRE_UNMITIGATED = _cfg("ZONE_REQUIRE_UNMITIGATED", True)
SWEEP_MAX_BARS_OLD = _cfg("SWEEP_MAX_BARS_OLD", 5)
ATR_LOW_PCT = _cfg("ATR_LOW_PERCENTILE", 20.0)
ATR_HIGH_PCT = _cfg("ATR_HIGH_PERCENTILE", 95.0)
ATR_REGIME_BARS = _cfg("ATR_LOOKBACK_REGIME", 200)


def _wait(reasons, market, price, spread, bull=0, bear=0, required=0):
    return {
        "signal": "WAIT", "reasons": reasons, "market": market, "price": price,
        "spread_pips": spread, "score": 0, "raw_bull_score": bull,
        "raw_bear_score": bear, "required_score": required,
        "direction_chosen": "NEUTRAL", "confidence": 0, "time": time.time(),
    }


def _sanitize(snap):
    base_arr = list(snap.get(BASE_TF) or [])
    if not base_arr: return None, None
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
    if clean is None: return _wait(["No base candles"], [], price, spread)
    snap = clean

    c5 = snap.get("5M") or []
    c15 = snap.get("15M") or []
    c1h = snap.get("1H") or []

    if len(c5) < 100 or len(c15) < 100 or len(c1h) < 100:
        return _wait(["Not enough candles"], [], price, spread)
    if spread > config.MAX_VALID_SPREAD:
        return _wait(["Spread too high (%.2f)" % spread], [], price, spread)

    # --- session filter (uses simulated time T, works in backtest and live) ---
    hour = int(T // 3600) % 24
    if _cfg("SESSION_ENABLED", False):
        if not (_cfg("SESSION_START_HOUR", 0) <= hour < _cfg("SESSION_END_HOUR", 24)):
            return _wait(["Outside session"], [], price, spread)

    market = []

    # --- H1 = bias filter (cheap, so it goes first) ---
    h1_trend, _ = detect_trend(c1h, EMA_FAST, EMA_SLOW, config.TREND_MIN_SEP_PCT)
    market.append("H1: %s" % h1_trend)
    if h1_trend == "NEUTRAL":
        return _wait(["H1 neutral"], market, price, spread)
    direction = "BUY" if h1_trend == "BULLISH" else "SELL"
    d = 1 if direction == "BUY" else -1

    m15_trend, _ = detect_trend(c15, EMA_FAST, EMA_SLOW, config.TREND_MIN_SEP_PCT)
    market.append("M15: %s" % m15_trend)

    # --- volatility regime (percentile of M5 ATR) ---
    series = atr_series(c5, ATR_PERIOD)
    atr5 = series[-1] if series else None
    atr15 = atr(c15, ATR_PERIOD)
    if not atr5 or atr5 <= 0 or not atr15 or atr15 <= 0:
        return _wait(["ATR not ready"], market, price, spread)
    rank = percentile_rank(series[-ATR_REGIME_BARS:], atr5)
    if rank < ATR_LOW_PCT or rank > ATR_HIGH_PCT:
        return _wait(["ATR regime out of range"], market, price, spread)

    # --- M15 zones: recent, unmitigated, and price must be at them ---
    tol = ZONE_NEAR_ATR * atr15
    fvg = detect_fvg(c15, direction, FVG_LOOKBACK, max_bars_old=ZONE_MAX_BARS_OLD,
                     atr_val=atr15, unmitigated=ZONE_REQUIRE_UNMITIGATED)
    ob = detect_order_block(c15, direction, OB_LOOKBACK, max_bars_old=ZONE_MAX_BARS_OLD,
                            unmitigated=ZONE_REQUIRE_UNMITIGATED)
    fvg_hit = bool(fvg) and zone_near(price, fvg["low"], fvg["high"], tol)
    ob_hit = bool(ob) and zone_near(price, ob["low"], ob["high"], tol)
    if not (fvg_hit or ob_hit):
        return _wait(["No zone at price"], market, price, spread)

    # --- scoring ---
    score = 0
    reasons = ["H1 %s" % h1_trend]
    zone_names = []
    if fvg_hit: score += 2; reasons.append("FVG at price"); zone_names.append("FVG")
    if ob_hit: score += 2; reasons.append("OB at price"); zone_names.append("OB")

    sweep = detect_liquidity_sweep(c15, direction, SWEEP_LOOKBACK, max_bars_old=SWEEP_MAX_BARS_OLD)
    if sweep: score += 2; reasons.append("Recent sweep")

    if m15_trend == h1_trend: score += 1; reasons.append("M15 aligned")

    closes5 = [c["c"] for c in c5]
    ema5 = ema(closes5, EMA_FAST)
    last = c5[-1]
    if ema5 is not None:
        if direction == "BUY" and last["c"] > last["o"] and last["c"] > ema5:
            score += 2; reasons.append("M5 trigger")
        elif direction == "SELL" and last["c"] < last["o"] and last["c"] < ema5:
            score += 2; reasons.append("M5 trigger")

    rsi_val = rsi(closes5, RSI_PERIOD)
    if rsi_val is not None:
        if direction == "BUY" and 40 < rsi_val < 70: score += 1; reasons.append("RSI ok")
        elif direction == "SELL" and 30 < rsi_val < 60: score += 1; reasons.append("RSI ok")

    bull = score if direction == "BUY" else 0
    bear = score if direction == "SELL" else 0
    required = REQUIRED_SCORE
    if score < required:
        return _wait(["Score %d < %d" % (score, required)], market, price, spread, bull, bear, required)

    # --- SL behind structure; skip (do not squeeze) if too wide ---
    entry = ask if d == 1 else bid
    buf = SL_BUFFER_ATR * atr5
    min_risk = config.MIN_SL_PIPS * config.PIP
    max_risk = config.MAX_SL_PIPS * config.PIP

    if d == 1:
        lows = [z["low"] for z, hit in ((fvg, fvg_hit), (ob, ob_hit)) if hit]
        sw = swing_low(c5, SL_SWING_BARS)
        if sw is not None: lows.append(sw)
        sl = min(lows) - buf
        risk = entry - sl
        if risk < min_risk:
            risk = min_risk; sl = entry - risk
    else:
        highs = [z["high"] for z, hit in ((fvg, fvg_hit), (ob, ob_hit)) if hit]
        sw = swing_high(c5, SL_SWING_BARS)
        if sw is not None: highs.append(sw)
        sl = max(highs) + buf
        risk = sl - entry
        if risk < min_risk:
            risk = min_risk; sl = entry + risk

    if risk > max_risk:
        return _wait(["SL too wide"], market, price, spread, bull, bear, required)

    r = lambda x: round(x, config.DIGITS)
    return {
        "signal": direction, "price": price, "bid": bid, "ask": ask, "spread_pips": spread,
        "entry": r(entry), "sl": r(sl),
        "tp1": r(entry + d * risk * config.TP1_R),
        "tp2": r(entry + d * risk * config.TP2_R),
        "risk_pips": round(risk / config.PIP, 2),
        "score": score, "raw_bull_score": bull, "raw_bear_score": bear,
        "required_score": required, "direction_chosen": direction,
        "confidence": min(10, max(1, int(round(score * 10.0 / MAX_SCORE)))),
        "quality": "Aligned" if m15_trend == h1_trend else "Pullback",
        "setup": "Pullback %s (%s)" % (direction, "+".join(zone_names)),
        "entry_type": "MARKET", "hour_utc": hour,
        "reasons": reasons, "market": market, "parts": [], "time": time.time(),
    }
    
