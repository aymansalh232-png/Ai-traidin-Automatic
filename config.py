import os

# ------------------------------------------------------------------
# Symbol (Gold XAU/USD) — DEMO ONLY
# ------------------------------------------------------------------
SYMBOL_NAME = "XAUUSD"
SYMBOL_LABEL = "XAU/USD"
SYMBOL_ID_FALLBACK = None
PRICE_SCALE = 100000.0
PIP = 1.0
UNIT = "USD"
POINT = 0.01
DIGITS = 2
MARKET_24_7 = False
MAX_VALID_SPREAD = 10.0
BT_DEFAULT_SPREAD = 2.5
BT_DEFAULT_SLIP = 0.5

# ------------------------------------------------------------------
# Timeframes
# ------------------------------------------------------------------
TIMEFRAMES = ["1M", "5M", "15M", "1H"]
TF_SECONDS = {"1M": 60, "5M": 300, "15M": 900, "1H": 3600}
TF_PERIOD = {"1M": 1, "5M": 5, "15M": 7, "1H": 9}

HISTORY_MIN_CANDLES = 100
KEEP_CANDLES = 600
HISTORY_COUNT_REQUEST = 3000
HISTORY_LOOKBACK_HOURS = {
    "1M": [8, 20, 40],
    "5M": [12, 48, 120],
    "15M": [36, 120, 360],
    "1H": [150, 400, 900],
}

# ------------------------------------------------------------------
# Connection / Runtime
# ------------------------------------------------------------------
REQUEST_TIMEOUT_SECONDS = 20
SETUP_TIMEOUT_SECONDS = 150
HEARTBEAT_SECONDS = 10
STALL_RECONNECT_SECONDS = 300
MIN_SECONDS_BETWEEN_RECONNECTS = 30
RECONNECT_DELAY_SECONDS = 3
ANALYSIS_INTERVAL_SECONDS = 300
ANALYSIS_DELAY_AFTER_CLOSE = 3
STALE_PRICE_SECONDS = 120
STATUS_LOG_SECONDS = 60
MAX_RUNTIME_SECONDS = 340 * 60

# ------------------------------------------------------------------
# Strategy gates (Part 2) — all configurable
# ------------------------------------------------------------------
# Trend alignment
TREND_MIN_SEP_PCT = 0.05

# Zone validity
ZONE_MAX_BARS_OLD = 30          # max bars since zone formed
ZONE_MAX_ATR_DISTANCE = 1.0     # price must be within this * ATR of zone
ZONE_REQUIRE_UNMITIGATED = True # price must not have closed through zone

# Sweep recency
SWEEP_MAX_BARS_OLD = 5          # on M15, last N bars

# ATR regime
ATR_LOW_PERCENTILE = 20.0       # skip if ATR below this percentile of last 200 bars
ATR_HIGH_PERCENTILE = 95.0      # skip if ATR above this percentile
ATR_LOOKBACK_REGIME = 200

# Session filter (UTC hours)
SESSION_ENABLED = True
SESSION_START_HOUR = 12         # London/NY overlap start
SESSION_END_HOUR = 16           # London/NY overlap end

# News blackout file
NEWS_BLACKOUT_FILE = "news_blackout.json"

# ------------------------------------------------------------------
# Risk / execution (Part 1 & 3)
# ------------------------------------------------------------------
RISK_PERCENT = 1.0              # target risk per trade (% of balance)
MAX_RISK_MULTIPLIER = 1.5       # skip if min lot risks > this * target
MAX_OPEN_POSITIONS = 1

# Protection layer
MAX_DAILY_LOSS_PCT = 3.0        # stop trading for the day after this loss
MAX_TRADES_PER_DAY = 5
MAX_CONSECUTIVE_LOSSES = 3      # halt after N consecutive losses

# SL/TP
MIN_SL_PIPS = 0.0               # 0 = disabled (use structure only)
MAX_SL_PIPS = 100.0             # cap
TP1_R = 1.5                     # partial 50% + breakeven
TP2_R = 3.0                     # final target (or ATR trailing)
USE_ATR_TRAILING = False        # if True, use ATR trailing instead of TP2
ATR_TRAILING_MULT = 1.5

# Entry mode
ENTRY_MODE = "MARKET"           # "MARKET" or "LIMIT"
LIMIT_EXPIRY_MINUTES = 30

# ------------------------------------------------------------------
# Telegram (optional, not used in auto-trader)
# ------------------------------------------------------------------
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
