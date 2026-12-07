"""Protection layer for live trading (Part 3)."""
import json
import os
import time
from datetime import datetime, timezone

import config


class RiskManager:
    def __init__(self):
        self.daily_loss = 0.0
        self.daily_trades = 0
        self.consecutive_losses = 0
        self.halted = False
        self.day_start = None  # UTC date string

    def reset_if_new_day(self, now=None):
        now = time.time() if now is None else now
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        if self.day_start != day:
            self.day_start = day
            self.daily_loss = 0.0
            self.daily_trades = 0
            self.halted = False

    def can_trade(self, balance, spread):
        """Return (bool, reason)."""
        if os.environ.get("TRADING_ENABLED", "true").lower() == "false":
            return False, "kill switch (TRADING_ENABLED=false)"
        self.reset_if_new_day()
        if self.halted:
            return False, "halted (daily limits)"
        if spread > config.MAX_VALID_SPREAD:
            return False, "spread too high"
        if self.daily_loss >= config.MAX_DAILY_LOSS_PCT:
            return False, "daily loss limit reached"
        if self.daily_trades >= config.MAX_TRADES_PER_DAY:
            return False, "max trades per day"
        if self.consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES:
            return False, "max consecutive losses"
        return True, "ok"

    def on_trade_closed(self, pnl_pct):
        """Update counters after a trade closes. pnl_pct is % of balance."""
        self.daily_trades += 1
        if pnl_pct < 0:
            self.daily_loss += abs(pnl_pct)
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        if self.daily_loss >= config.MAX_DAILY_LOSS_PCT:
            self.halted = True
        if self.consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES:
            self.halted = True

    def rebuild_from_deals(self, deals, balance):
        """
        Rebuild daily counters from deal history.
        deals: list of dicts with keys: close_time (ms), profit (account currency), volume
        This is called at startup on GitHub Actions.
        """
        self.reset_if_new_day()
        day_start = datetime.strptime(self.day_start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
        for d in deals:
            if d.get("close_time", 0) < day_start:
                continue
            self.daily_trades += 1
            pnl_pct = (d.get("profit", 0.0) / balance * 100.0) if balance > 0 else 0.0
            if pnl_pct < 0:
                self.daily_loss += abs(pnl_pct)
                self.consecutive_losses += 1
            else:
                self.consecutive_losses = 0
        if self.daily_loss >= config.MAX_DAILY_LOSS_PCT:
            self.halted = True
        if self.consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES:
            self.halted = True
