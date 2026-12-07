import os
import time
from datetime import datetime, timezone
import config

def calc_volume(risk_usd, sl_dist, balance, min_vol, step_vol, max_vol):
    """Returns (volume, ok, reason)."""
    if sl_dist <= 0:
        return None, False, "SL distance <= 0"

    # تحديد المقياس بناءً على الحد الأدنى للوسيط
    if min_vol >= 100:
        scale = 10000  # يعني 100 = 0.01 لوت
    else:
        scale = 100    # يعني 1 = 0.01 لوت

    lots = risk_usd / (sl_dist * 100.0)
    raw_vol = int(round(lots * scale))

    if step_vol > 1:
        raw_vol = (raw_vol // step_vol) * step_vol
    if raw_vol < min_vol:
        raw_vol = min_vol

    min_risk = (raw_vol / scale) * sl_dist * 100.0
    if min_risk > config.MAX_RISK_MULTIPLIER * risk_usd:
        return None, False, ("min lot risks $%.2f (%.1f%% of balance) > %.1fx target $%.2f"
                             % (min_risk, min_risk / balance * 100.0, config.MAX_RISK_MULTIPLIER, risk_usd))

    if raw_vol > max_vol:
        raw_vol = max_vol
    return raw_vol, True, "ok"


class RiskManager:
    def __init__(self):
        self.daily_loss = 0.0
        self.daily_trades = 0
        self.consecutive_losses = 0
        self.halted = False
        self.day_start = None

    def reset_if_new_day(self, now=None):
        now = time.time() if now is None else now
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        if self.day_start != day:
            self.day_start = day
            self.daily_loss = 0.0
            self.daily_trades = 0
            self.halted = False

    def can_trade(self, balance, spread):
        if os.environ.get("TRADING_ENABLED", "true").lower() == "false":
            return False, "kill switch (TRADING_ENABLED=false)"
        self.reset_if_new_day()
        if self.halted: return False, "halted (daily limits)"
        if spread > config.MAX_VALID_SPREAD: return False, "spread too high"
        if self.daily_loss >= config.MAX_DAILY_LOSS_PCT: return False, "daily loss limit reached"
        if self.daily_trades >= config.MAX_TRADES_PER_DAY: return False, "max trades per day"
        if self.consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES: return False, "max consecutive losses"
        return True, "ok"

    def on_trade_closed(self, pnl_pct):
        self.daily_trades += 1
        if pnl_pct < 0:
            self.daily_loss += abs(pnl_pct)
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        if self.daily_loss >= config.MAX_DAILY_LOSS_PCT or self.consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES:
            self.halted = True

    def rebuild_from_deals(self, deals, balance):
        self.reset_if_new_day()
        day_start = datetime.strptime(self.day_start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
        for d in deals:
            if d.get("close_time", 0) < day_start: continue
            self.daily_trades += 1
            pnl_pct = (d.get("profit", 0.0) / balance * 100.0) if balance > 0 else 0.0
            if pnl_pct < 0:
                self.daily_loss += abs(pnl_pct)
                self.consecutive_losses += 1
            else:
                self.consecutive_losses = 0
        if self.daily_loss >= config.MAX_DAILY_LOSS_PCT or self.consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES:
            self.halted = True
