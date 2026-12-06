import time
from datetime import datetime, timezone

import config


def is_market_closed(ts=None):
    if config.MARKET_24_7:
        return False
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc)
    wd = dt.weekday()
    if wd == 5:
        return True
    if wd == 4 and dt.hour >= 22:
        return True
    if wd == 6 and dt.hour < 22:
        return True
    return False


class MarketEngine:
    def __init__(self):
        self.candles = {tf: [] for tf in config.TIMEFRAMES}
        self.bid = None
        self.ask = None
        self.last_tick = 0.0
        self.tick_count = 0

    def set_history(self, tf, bars):
        store = {c["t"]: c for c in self.candles[tf]}
        for b in bars:
            store[b["t"]] = dict(b)
        merged = [store[k] for k in sorted(store)]
        self.candles[tf] = merged[-config.KEEP_CANDLES:]

    def on_tick(self, bid, ask, ts):
        self.bid, self.ask, self.last_tick = bid, ask, ts
        self.tick_count += 1
        mid = (bid + ask) / 2.0
        for tf in config.TIMEFRAMES:
            sec = config.TF_SECONDS[tf]
            bucket = int(ts // sec * sec)
            lst = self.candles[tf]
            if lst and lst[-1]["t"] == bucket:
                c = lst[-1]
                if mid > c["h"]:
                    c["h"] = mid
                if mid < c["l"]:
                    c["l"] = mid
                c["c"] = mid
            elif not lst or bucket > lst[-1]["t"]:
                lst.append({"t": bucket, "o": mid, "h": mid, "l": mid, "c": mid})
                if len(lst) > config.KEEP_CANDLES + 50:
                    del lst[: len(lst) - config.KEEP_CANDLES]

    def closed(self, tf, now=None):
        now = time.time() if now is None else now
        lst = self.candles[tf]
        if lst and lst[-1]["t"] + config.TF_SECONDS[tf] > now:
            return list(lst[:-1])
        return list(lst)

    def counts(self, now=None):
        return {tf: len(self.closed(tf, now)) for tf in config.TIMEFRAMES}

    def price_age(self, now=None):
        now = time.time() if now is None else now
        if not self.last_tick:
            return 10 ** 9
        return now - self.last_tick

    def spread_pips(self):
        if self.bid is None or self.ask is None:
            return None
        return (self.ask - self.bid) / config.PIP
