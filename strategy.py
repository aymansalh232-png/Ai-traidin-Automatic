"""Strategy with clear gates (Part 2). No additive score as main filter."""
import time
import config
from indicators import (
    ema, atr, atr_series, rsi, swing_low, swing_high,
    detect_trend, detect_fvg, detect_order_block, detect_liquidity_sweep,
    price_in_zone, atr_percentile_rank,
)

BASE_TF = "5M"
NEEDS = ["5M", "15M", "1H"]
SNAP_BARS = {"5M": 220, "15M": 220, "1H": 220}
WARMUP = 2600
EVAL_STEP = 1
MAX_HOLD_BARS = 216  # 18 hours

EMA_FAST = 20
EMA_SLOW = 50
RSI_PERIOD = 14
ATR_PERIOD = 14
FVG_LOOKBACK = 40
OB_LOOKBACK = 40
SWEEP_LOOKBACK = 40


def _wait(reasons, market, price, spread, gate=None):
    return {
        "signal": "WAIT", "reasons": reasons, "market": market,
        "price": price, "spread_pips": spread, "gate": gate,
        "entry": None, "sl": None, "tp1": None, "tp2": None,
        "confidence": 0, "time": time.time(),
    }


def _sanitize(snap):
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

    if len(c5) < 100 or len(c15) < 100 or len(c1h) < 100:
        return _wait(["Not enough candles"], [], price, spread)
    if spread > config.MAX_VALID_SPREAD:
        return _wait(["Spread too high (%.2f)" % spread], [], price, spread)

    # --- Session filter (Part 2.5) ---
    if config.SESSION_ENABLED:
        hour = time.gmtime(T).tm_hour
        if not (config.SESSION_START_HOUR <= hour < config.SESSION_END_HOUR):
            return _wait(["Outside session (%02d UTC)" % hour], [], price, spread)

    # --- ATR and regime filter (Part 2.4) ---
    atr_val = atr(c5, ATR_PERIOD)
    if not atr_val or atr_val <= 0:
        return _wait(["ATR not ready"], [], price, spread)

    atr_hist = atr_series(c5, ATR_PERIOD)
    pct = atr_percentile_rank(atr_hist, atr_val, config.ATR_LOOKBACK_REGIME)
    if pct is not None:
        if pct < config.ATR_LOW_PERCENTILE:
            return _wait(["ATR too low (dead market)"], [], price, spread, "regime")
        if pct > config.ATR_HIGH_PERCENTILE:
            return _wait(["ATR too high (news spike)"], [], price, spread, "regime")

    market = []
    # --- Gate A: H1 + M15 trend alignment ---
    h1_trend, h1_info = detect_trend(c1h, EMA_FAST, EMA_SLOW, config.TREND_MIN_SEP_PCT)
    m15_trend, m15_info = detect_trend(c15, EMA_FAST, EMA_SLOW, config.TREND_MIN_SEP_PCT)
    market.append("H1: %s | %s" % (h1_trend, h1_info))
    market.append("M15: %s | %s" % (m15_trend, m15_info))

    if h1_trend == "NEUTRAL" or m15_trend == "NEUTRAL":
        return _wait(["Trend not aligned (neutral)"], market, price, spread, "trend")
    if h1_trend != m15_trend:
        return _wait(["H1/M15 trend mismatch"], market, price, spread, "trend")

    direction = "BUY" if h1_trend == "BULLISH" else "SELL"

    # --- Gate B: valid zone near price ---
    fvg = detect_fvg(c15, direction, FVG_LOOKBACK, config.ZONE_MAX_BARS_OLD)
    ob = detect_order_block(c15, direction, OB_LOOKBACK, max_bars_old=config.ZONE_MAX_BARS_OLD)

    # Choose the most recent valid zone
    zone = None
    zone_type = None
    if fvg and ob:
        if fvg["index"] >= ob["index"]:
            zone, zone_type = fvg, "FVG"
        else:
            zone, zone_type = ob, "OB"
    elif fvg:
        zone, zone_type = fvg, "FVG"
    elif ob:
        zone, zone_type = ob, "OB"

    if zone is None:
        return _wait(["No valid FVG/OB near price"], market, price, spread, "zone")

    if config.ZONE_REQUIRE_UNMITIGATED:
        # Already enforced in detect_fvg/ob
        pass

    if not price_in_zone(price, zone, atr_val, config.ZONE_MAX_ATR_DISTANCE):
        return _wait(["Price not near %s" % zone_type], market, price, spread, "zone")

    market.append("%s: %.2f-%.2f (%.0f bars old)" % (
        zone_type, zone["low"], zone["high"], zone.get("bars_old", 0)))

    # --- Gate C: confirmation trigger on M5 ---
    # Rejection candle or break of last minor structure
    trigger = None
    last = c5[-1]
    if direction == "BUY":
        # Bullish rejection: lower wick > body, close in upper half
        body = abs(last["c"] - last["o"])
        lower_wick = min(last["o"], last["c"]) - last["l"]
        if body > 0 and lower_wick > body and last["c"] > last["o"]:
            trigger = "bullish_rejection"
        # Break of last minor high
        if len(c5) >= 6:
            minor_high = max(c["h"] for c in c5[-6:-1])
            if last["c"] > minor_high:
                trigger = "break_minor_high"
    else:
        body = abs(last["c"] - last["o"])
        upper_wick = last["h"] - max(last["o"], last["c"])
        if body > 0 and upper_wick > body and last["c"] < last["o"]:
            trigger = "bearish_rejection"
        if len(c5) >= 6:
            minor_low = min(c["l"] for c in c5[-6:-1])
            if last["c"] < minor_low:
                trigger = "break_minor_low"

    if trigger is None:
        return _wait(["No M5 confirmation trigger"], market, price, spread, "trigger")

    market.append("Trigger: %s" % trigger)

    # --- Optional: Liquidity sweep as extra confirmation (not required) ---
    sweep = detect_liquidity_sweep(c15, direction, SWEEP_LOOKBACK, config.SWEEP_MAX_BARS_OLD)
    if sweep:
        market.append("Sweep: level=%.2f (%.0f bars old)" % (sweep["level"], sweep.get("bars_old", 0)))

    # --- SL from structure ---
    d = 1 if direction == "BUY" else -1
    entry = ask if d == 1 else bid

    if d == 1:
        # Beyond the sweep low or zone low
        struct_low = swing_low(c5, 20) or zone["low"]
        if sweep:
            struct_low = min(struct_low, sweep["level"])
        sl = min(struct_low - atr_val * 0.5, entry - config.MIN_SL_PIPS * config.PIP)
        risk = entry - sl
        if config.MAX_SL_PIPS > 0 and risk > config.MAX_SL_PIPS * config.PIP:
            risk = config.MAX_SL_PIPS * config.PIP
            sl = entry - risk
    else:
        struct_high = swing_high(c5, 20) or zone["high"]
        if sweep:
            struct_high = max(struct_high, sweep["level"])
        sl = max(struct_high + atr_val * 0.5, entry + config.MIN_SL_PIPS * config.PIP)
        risk = sl - entry
        if config.MAX_SL_PIPS > 0 and risk > config.MAX_SL_PIPS * config.PIP:
            risk = config.MAX_SL_PIPS * config.PIP
            sl = entry + risk

    tp1 = entry + d * risk * config.TP1_R
    tp2 = entry + d * risk * config.TP2_R

    reasons = list(market)
    reasons.append("Gate: trend=%s zone=%s trigger=%s" % (h1_trend, zone_type, trigger))

    r = lambda x: round(x, config.DIGITS)
    return {
        "signal": direction,
        "price": price, "bid": bid, "ask": ask, "spread_pips": spread,
        "entry": r(entry), "sl": r(sl),
        "tp1": r(tp1), "tp2": r(tp2),
        "risk_pips": round(risk / config.PIP, 2),
        "confidence": 8,
        "quality": "A+",
        "setup": "Multi-engine %s" % direction,
        "entry_type": config.ENTRY_MODE,
        "reasons": reasons,
        "market": market,
        "parts": [],
        "time": time.time(),
    }
