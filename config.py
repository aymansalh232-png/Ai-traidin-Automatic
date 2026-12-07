import os

# ------------------------------------------------------------------
# Symbol (Gold XAU/USD)
# ------------------------------------------------------------------
SYMBOL_NAME = "XAUUSD"
SYMBOL_LABEL = "XAU/USD"
SYMBOL_ID_FALLBACK = None
PRICE_SCALE = 100000.0
PIP = 1.0                       # 1 pip = 1 USD for Gold
UNIT = "USD"
POINT = 0.01
DIGITS = 2
MARKET_24_7 = False             # Gold closes on weekends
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
# Strategy thresholds (Gold specific)
# ------------------------------------------------------------------
MAX_SPREAD_PIPS = 5.0
GOOD_SPREAD_PIPS = 2.0
MIN_SIGNAL_SCORE = 9
COUNTER_TREND_EXTRA_SCORE = 2
MIN_SL_PIPS = 40.0
MAX_SL_PIPS = 70.0
MIN_FIRST_TARGET_R = 1.5
EQUAL_LEVEL_TOL_PIPS = 0.10

# ------------------------------------------------------------------
# Auto-Trading Settings (تنفيذ الصفقات)
# ------------------------------------------------------------------
AUTO_TRADE = True               # تفعيل التداول الآلي (اجعله False إذا أردت إيقافه)
RISK_PERCENT = 1.0              # نسبة المخاطرة من رصيد الحساب في كل صفقة (1%)
MAX_OPEN_POSITIONS = 1          # الحد الأقصى للصفقات المفتوحة في نفس الوقت
