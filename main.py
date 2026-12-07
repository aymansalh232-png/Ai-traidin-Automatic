import platform
import sys
import time
import traceback
import json
import os
from datetime import datetime, timezone
from twisted.internet import reactor
from twisted.internet.task import LoopingCall
import config
from data_feed import CTraderFeed
from market_engine import MarketEngine, is_market_closed
from strategy import analyze, BASE_TF

def log(message=""):
    print(message, flush=True)

def px(v):
    return ("%." + str(config.DIGITS) + "f") % v

def hms(ts=None):
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).strftime("%H:%M:%S")

def is_news_blackout(now_ts):
    if not os.path.exists(config.NEWS_BLACKOUT_FILE):
        return False
    try:
        with open(config.NEWS_BLACKOUT_FILE, "r") as f:
            data = json.load(f)
            for window in data.get("windows", []):
                if window["from"] <= now_ts <= window["to"]:
                    return True
    except Exception:
        pass
    return False

engine = MarketEngine()
state = {"code": 0, "scheduled": False, "started": time.time(), "stopping": False}
feed = None

def shutdown(code, reason):
    if state["stopping"]: return
    state["stopping"] = True
    state["code"] = code
    log("STOPPING: %s" % reason)
    try:
        if feed: feed.stop()
    except Exception: pass
    if reactor.running: reactor.callLater(0.5, reactor.stop)

def on_tick(bid, ask, ts):
    engine.on_tick(bid, ask, ts)

def on_ready():
    log("ENGINE READY")
    log("Candles: %s" % ", ".join("%s=%d" % (tf, n) for tf, n in engine.counts().items()))
    if not state["scheduled"]:
        state["scheduled"] = True
        reactor.callLater(1, run_analysis)

def on_fatal(reason):
    log("FATAL ERROR: %s" % reason)
    shutdown(1, reason)

def schedule_next():
    if state["stopping"]: return
    now = time.time()
    step = config.ANALYSIS_INTERVAL_SECONDS
    nxt = (int(now // step) + 1) * step + config.ANALYSIS_DELAY_AFTER_CLOSE
    log("NEXT ANALYSIS: %s UTC" % hms(nxt))
    reactor.callLater(max(1.0, nxt - now), run_analysis)

def run_analysis():
    try:
        now = time.time()
        log("\n========== ANALYSIS %s UTC ==========" % hms(now))
        if is_market_closed(now):
            log("MARKET CLOSED")
            return
        if is_news_blackout(now):
            log("NEWS BLACKOUT WINDOW - skipping")
            return
            
        age = engine.price_age(now)
        if engine.bid is None or age > config.STALE_PRICE_SECONDS:
            log("NO FRESH PRICE")
            return

        base_closed = engine.closed(BASE_TF, now)
        if not base_closed: return
        T = base_closed[-1]["t"] + config.TF_SECONDS[BASE_TF]

        snap = {tf: engine.closed(tf, T) for tf in config.TIMEFRAMES}
        result = analyze(snap, engine.bid, engine.ask)

        log("Price: %s | Spread: %.2f" % (px(result.get("price") or 0.0), result.get("spread_pips") or 0.0))
        log("SIGNAL: %s" % result["signal"])
        
        if result["signal"] in ("BUY", "SELL"):
            log("Entry %s | SL %s | TP1 %s | TP2 %s" % (px(result["entry"]), px(result["sl"]), px(result["tp1"]), px(result["tp2"])))
            for r in result["reasons"]: log("  - %s" % r)
            if config.AUTO_TRADE:
                feed.send_market_order(result)
        else:
            log("Reason: %s" % (result.get("reasons")[0] if result.get("reasons") else "None"))

    except Exception as e:
        log("ANALYSIS ERROR: %s" % e)
        log(traceback.format_exc())
    finally:
        schedule_next()

def main():
    global feed
    log("==========================================")
    log("AYMAN TRADER - AUTO EXECUTION (GOLD)")
    log("==========================================")
    
    feed = CTraderFeed(engine, on_ready, on_tick, on_fatal)

    reactor.callLater(config.MAX_RUNTIME_SECONDS, shutdown, 0, "max runtime reached")

    reactor.callWhenRunning(feed.start)
    try:
        reactor.run()
    except Exception as e:
        log("ERROR: %s" % e)
        return 1
    return state["code"]

if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:
        log("ERROR: %s" % e)
        log(traceback.format_exc())
        sys.exit(1)
