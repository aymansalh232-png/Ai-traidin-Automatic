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
MAX_HOLD_BARS = 216  # 18 hours

# ---- strategy parameters ----
EMA_FAST = 20
EMA_SLOW = 50
RSI_PERIOD = 14
ATR_PERIOD = 14
ATR_SL_MULT = 2.5
FVG_LOOKBACK = 40
OB_LOOKBACK = 40
SWEEP_LOOKBACK = 40

# --- إعدادات الأهداف ---
TP1_R = 2.0
TP2_R = 4.0
TP3_R = 6.0
TREND_MIN_SEP_PCT = 0.05
# -------------------------------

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
    if spread > config.MAX_SPREAD_PIPS:
        return _wait(["Spread too high (%.2f)" % spread], [], price, spread)

    market = []
    bull, bear = 0, 0
    rb, rs = [], []

    # 1) H1 trend
    h1_trend, _ = detect_trend(c1h, EMA_FAST, EMA_SLOW, TREND_MIN_SEP_PCT)
    market.append("H1: %s" % h1_trend)
    if h1_trend == "BULLISH":
        bull += 2; rb.append("H1 BULLISH")
    elif h1_trend == "BEARISH":
        bear += 2; rs.append("H1 BEARISH")
    else:
        bull += 1; bear += 1

    # 2) M15 trend
    m15_trend, _ = detect_trend(c15, EMA_FAST, EMA_SLOW, TREND_MIN_SEP_PCT)
    market.append("M15: %s" % m15_trend)
    if m15_trend == "BULLISH":
        bull += 2; rb.append("M15 BULLISH")
    elif m15_trend == "BEARISH":
        bear += 2; rs.append("M15 BEARISH")
    else:
        bull += 1; bear += 1

    # 3) FVG
    fvg_b = detect_fvg(c15, "BUY", FVG_LOOKBACK)
    fvg_s = detect_fvg(c15, "SELL", FVG_LOOKBACK)
    if fvg_b:
        bull += 2; rb.append("Bullish FVG")
    elif fvg_s:
        bear += 2; rs.append("Bearish FVG")

    # 4) Order Block
    ob_b = detect_order_block(c15, "BUY", OB_LOOKBACK)
    ob_s = detect_order_block(c15, "SELL", OB_LOOKBACK)
    if ob_b and (not ob_s or ob_b["index"] >= ob_s["index"]):
        bull += 2; rb.append("Bullish OB")
    elif ob_s:
        bear += 2; rs.append("Bearish OB")

    # 5) Liquidity Sweep
    sw_b = detect_liquidity_sweep(c15, "BUY", SWEEP_LOOKBACK)
    sw_s = detect_liquidity_sweep(c15, "SELL", SWEEP_LOOKBACK)
    if sw_b and (not sw_s or sw_b["index"] >= sw_s["index"]):
        bull += 2; rb.append("Swept Low")
    elif sw_s:
        bear += 2; rs.append("Swept High")

    # 6) RSI
    rsi_val = rsi([c["c"] for c in c5], RSI_PERIOD)
    if rsi_val:
        if 52 < rsi_val < 72:
            bull += 2; rb.append("RSI Bullish")
        elif 28 < rsi_val < 48:
            bear += 2; rs.append("RSI Bearish")
        elif 48 <= rsi_val <= 52:
            bull += 1; bear += 1

    # 7) ATR
    atr_val = atr(c5, ATR_PERIOD)
    if not atr_val or atr_val <= 0:
        return _wait(["ATR not ready"], market, price, spread, bull, bear)
    
    avg_range = sum(c["h"] - c["l"] for c in c5[-100:]) / 100.0
    if 0.5 * avg_range <= atr_val <= 2.5 * avg_range:
        bull += 1; bear += 1

    # Decision
    if bull > bear:
        direction, score, reasons = "BUY", bull, rb
    elif bear > bull:
        direction, score, reasons = "SELL", bear, rs
    else:
        return _wait(["Tied"], market, price, spread, bull, bear)

    # --- فلتر الذهب الصارم (منع التداول ضد H1) ---
    if direction == "BUY" and h1_trend == "BEARISH":
        return _wait(["Blocked: BUY against H1 BEARISH"], market, price, spread, bull, bear)
    if direction == "SELL" and h1_trend == "BULLISH":
        return _wait(["Blocked: SELL against H1 BULLISH"], market, price, spread, bull, bear)

    counter_trend = (direction == "BUY" and m15_trend == "BEARISH") or \
                    (direction == "SELL" and m15_trend == "BULLISH")
    
    required = config.MIN_SIGNAL_SCORE + (config.COUNTER_TREND_EXTRA_SCORE if counter_trend else 0)
    if score < required:
        return _wait(["Score %d < %d" % (score, required)], market, price, spread, bull, bear, required)

    d = 1 if direction == "BUY" else -1
    entry = ask if d == 1 else bid

    if d == 1:
        recent_low = swing_low(c5, 20) or (entry - config.MIN_SL_PIPS * config.PIP)
        sl = min(recent_low - atr_val * ATR_SL_MULT, entry - config.MIN_SL_PIPS * config.PIP)
        risk = entry - sl
        if risk > config.MAX_SL_PIPS * config.PIP:
            risk = config.MAX_SL_PIPS * config.PIP
            sl = entry - risk
    else:
        recent_high = swing_high(c5, 20) or (entry + config.MIN_SL_PIPS * config.PIP)
        sl = max(recent_high + atr_val * ATR_SL_MULT, entry + config.MIN_SL_PIPS * config.PIP)
        risk = sl - entry
        if risk > config.MAX_SL_PIPS * config.PIP:
            risk = config.MAX_SL_PIPS * config.PIP
            sl = entry + risk

    r = lambda x: round(x, config.DIGITS)
    return {
        "signal": direction,
        "price": price, "bid": bid, "ask": ask, "spread_pips": spread,
        "entry": r(entry), "sl": r(sl),
        "tp1": r(entry + d*risk*TP1_R), "tp2": r(entry + d*risk*TP2_R), "tp3": r(entry + d*risk*TP3_R),
        "rr": TP1_R, "risk_pips": round(risk / config.PIP, 2),
        "score": score, "raw_bull_score": bull, "raw_bear_score": bear,
        "required_score": required, "direction_chosen": direction,
        "confidence": min(10, max(1, int(round(score * 10.0 / 13.0)))),
        "quality": "Aligned" if not counter_trend else "Counter-trend",
        "setup": "Multi-engine %s" % direction, "entry_type": "Market",
        "reasons": reasons, "market": market, "parts": [], "time": time.time(),
        }
