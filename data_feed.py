import os
import time
import traceback
from datetime import datetime, timedelta, timezone

import pandas as pd

from twisted.internet import reactor

from ctrader_open_api import Client, TcpProtocol, EndPoints
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq,
    ProtoOAAccountAuthReq,
    ProtoOAGetTrendbarsReq,
)
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthRes,
    ProtoOAAccountAuthRes,
    ProtoOAGetTrendbarsRes,
    ProtoOAErrorRes,
)
from ctrader_open_api.protobuf import Protobuf


# ==========================================
# SETTINGS
# ==========================================

CLIENT_ID = os.getenv("CTRADER_CLIENT_ID")
CLIENT_SECRET = os.getenv("CTRADER_CLIENT_SECRET")
ACCESS_TOKEN = os.getenv("CTRADER_ACCESS_TOKEN")
ACCOUNT_ID = os.getenv("CTRADER_ACCOUNT_ID")
SYMBOL_ID = os.getenv("CTRADER_SYMBOL_ID")

SYMBOL_NAME = "BITCOIN"

HISTORY_DAYS = 30

# أقل من الحد الأقصى لتجنب تجاوز عدد النتائج
CHUNK_SIZE = 4999

OUTPUT_DIR = "data"

# قيم الفترات التي نجح استخدامها في مشروعك
TIMEFRAMES = {
    "M1": 1,
    "M5": 5,
    "M15": 7,
    "H1": 9,
}

TIMEFRAME_MINUTES = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "H1": 60,
}

PRICE_DIVISOR = 100000

# مهلة بسيطة بين طلبات البيانات التاريخية
REQUEST_DELAY = 0.30


# ==========================================
# VALIDATION
# ==========================================

required = {
    "CTRADER_CLIENT_ID": CLIENT_ID,
    "CTRADER_CLIENT_SECRET": CLIENT_SECRET,
    "CTRADER_ACCESS_TOKEN": ACCESS_TOKEN,
    "CTRADER_ACCOUNT_ID": ACCOUNT_ID,
    "CTRADER_SYMBOL_ID": SYMBOL_ID,
}

missing = [key for key, value in required.items() if not value]

if missing:
    raise RuntimeError(
        "Missing GitHub Secrets: " + ", ".join(missing)
    )

ACCOUNT_ID = int(ACCOUNT_ID)
SYMBOL_ID = int(SYMBOL_ID)

os.makedirs(OUTPUT_DIR, exist_ok=True)


# ==========================================
# GLOBAL STATE
# ==========================================

client = None

application_authorized = False
account_authorized = False

timeframe_index = 0
current_timeframe = None

start_timestamp = None
cursor_timestamp = None
end_timestamp = None

all_bars = []
request_number = 0

download_results = {}


# ==========================================
# TIME HELPERS
# ==========================================

def utc_now():
    return datetime.now(timezone.utc)


def to_milliseconds(dt):
    return int(dt.timestamp() * 1000)


def timeframe_duration_ms(tf):
    return TIMEFRAME_MINUTES[tf] * 60 * 1000


# ==========================================
# BAR CONVERSION
# ==========================================

def convert_bar(bar):
    """
    cTrader stores trendbar prices in relative format.

    low      = bar.low
    high     = low + deltaHigh
    open     = low + deltaOpen
    close    = low + deltaClose

    Trendbar timestamps are UTC minutes.
    """

    low_raw = int(bar.low)

    high_raw = low_raw + int(bar.deltaHigh)
    open_raw = low_raw + int(bar.deltaOpen)
    close_raw = low_raw + int(bar.deltaClose)

    timestamp_minutes = int(bar.utcTimestampInMinutes)

    timestamp_ms = timestamp_minutes * 60 * 1000

    return {
        "timestamp": pd.to_datetime(
            timestamp_ms,
            unit="ms",
            utc=True
        ),
        "open": open_raw / PRICE_DIVISOR,
        "high": high_raw / PRICE_DIVISOR,
        "low": low_raw / PRICE_DIVISOR,
        "close": close_raw / PRICE_DIVISOR,
    }


# ==========================================
# SAVE DATA
# ==========================================

def save_timeframe_data(tf, bars):

    if not bars:
        raise RuntimeError(
            f"No historical data received for {tf}"
        )

    df = pd.DataFrame(bars)

    df = df.drop_duplicates(
        subset=["timestamp"],
        keep="last"
    )

    df = df.sort_values("timestamp")

    df = df.reset_index(drop=True)

    # استبعاد الشمعة التي لم يكتمل وقت إغلاقها
    now = utc_now()

    duration = timedelta(
        minutes=TIMEFRAME_MINUTES[tf]
    )

    df = df[
        df["timestamp"] + duration <= now
    ].copy()

    if df.empty:
        raise RuntimeError(
            f"No closed candles available for {tf}"
        )

    # فحص قيم OHLC
    invalid = (
        (df["high"] < df["low"]) |
        (df["high"] < df["open"]) |
        (df["high"] < df["close"]) |
        (df["low"] > df["open"]) |
        (df["low"] > df["close"])
    )

    if invalid.any():
        raise RuntimeError(
            f"Invalid OHLC candles detected in {tf}"
        )

    path = os.path.join(
        OUTPUT_DIR,
        f"{SYMBOL_NAME}_{tf}.csv"
    )

    df.to_csv(path, index=False)

    first_time = df["timestamp"].iloc[0]
    last_time = df["timestamp"].iloc[-1]

    print("\n================================")
    print(f"[SAVED] {path}")
    print(f"[TIMEFRAME] {tf}")
    print(f"[CANDLES] {len(df)}")
    print(f"[FIRST] {first_time}")
    print(f"[LAST] {last_time}")
    print(f"[LAST PRICE] {df['close'].iloc[-1]}")
    print("================================")

    download_results[tf] = {
        "candles": len(df),
        "first": str(first_time),
        "last": str(last_time),
        "file": path,
    }


# ==========================================
# DOWNLOAD ENGINE
# ==========================================

def start_timeframe():

    global current_timeframe
    global start_timestamp
    global cursor_timestamp
    global end_timestamp
    global all_bars
    global request_number

    if timeframe_index >= len(TIMEFRAMES):

        print("\n[DOWNLOAD COMPLETE]")

        for tf, result in download_results.items():
            print(
                f"{tf}: {result['candles']} candles | "
                f"{result['first']} -> {result['last']}"
            )

        print("\nAll files saved successfully.")

        reactor.stop()
        return

    current_timeframe = list(TIMEFRAMES.keys())[
        timeframe_index
    ]

    now = utc_now()

    start = now - timedelta(days=HISTORY_DAYS)

    start_timestamp = to_milliseconds(start)

    end_timestamp = to_milliseconds(now)

    cursor_timestamp = end_timestamp

    all_bars = []

    request_number = 0

    print("\n================================")
    print(f"[START] {SYMBOL_NAME} {current_timeframe}")
    print(f"[HISTORY] {HISTORY_DAYS} days")
    print(f"[FROM] {start}")
    print(f"[TO] {now}")
    print("================================")

    send_next_chunk()


def send_next_chunk():

    global request_number

    if cursor_timestamp <= start_timestamp:
        finish_timeframe()
        return

    request = ProtoOAGetTrendbarsReq()

    request.ctidTraderAccountId = ACCOUNT_ID
    request.symbolId = SYMBOL_ID
    request.period = TIMEFRAMES[current_timeframe]

    request.fromTimestamp = start_timestamp
    request.toTimestamp = cursor_timestamp

    request.count = CHUNK_SIZE

    request_number += 1

    print(
        f"[REQUEST] {current_timeframe} "
        f"Chunk #{request_number}"
    )

    client.send(request)


def process_trendbars(message):

    global cursor_timestamp
    global all_bars

    bars = list(message.trendbar)

    print(
        f"[RECEIVED] {current_timeframe}: "
        f"{len(bars)} candles"
    )

    if not bars:
        finish_timeframe()
        return

    converted = []

    for bar in bars:

        try:
            converted.append(
                convert_bar(bar)
            )

        except Exception as error:

            print(
                f"[BAR ERROR] {error}"
            )

            raise

    all_bars.extend(converted)

    timestamps = [
        int(bar["timestamp"].timestamp() * 1000)
        for bar in converted
    ]

    oldest_timestamp = min(timestamps)

    newest_timestamp = max(timestamps)

    print(
        f"[RANGE] "
        f"{pd.to_datetime(oldest_timestamp, unit='ms', utc=True)}"
        f" -> "
        f"{pd.to_datetime(newest_timestamp, unit='ms', utc=True)}"
    )

    has_more = getattr(
        message,
        "hasMore",
        False
    )

    reached_start = oldest_timestamp <= start_timestamp

    if reached_start or not has_more:

        finish_timeframe()
        return

    # الرجوع إلى ما قبل أقدم شمعة لتجنب تكرارها
    new_cursor = oldest_timestamp - 1

    if new_cursor >= cursor_timestamp:

        raise RuntimeError(
            "Pagination cursor did not move backwards."
        )

    cursor_timestamp = new_cursor

    reactor.callLater(
        REQUEST_DELAY,
        send_next_chunk
    )


# ==========================================
# FINISH TIMEFRAME
# ==========================================

def finish_timeframe():

    global timeframe_index

    print(
        f"\n[FINISH] {current_timeframe}"
    )

    print(
        f"[TOTAL RECEIVED] {len(all_bars)}"
    )

    save_timeframe_data(
        current_timeframe,
        all_bars
    )

    timeframe_index += 1

    reactor.callLater(
        REQUEST_DELAY,
        start_timeframe
    )


# ==========================================
# CONNECTION
# ==========================================

def send_application_auth():

    request = ProtoOAApplicationAuthReq()

    request.clientId = CLIENT_ID
    request.clientSecret = CLIENT_SECRET

    client.send(request)


def send_account_auth():

    request = ProtoOAAccountAuthReq()

    request.ctidTraderAccountId = ACCOUNT_ID
    request.accessToken = ACCESS_TOKEN

    client.send(request)


def on_connected(_client):

    print("[CONNECTED] cTrader Demo")

    send_application_auth()


def on_disconnected(_client, reason):

    print("[DISCONNECTED]", reason)


def on_message_received(_client, message):

    global application_authorized
    global account_authorized

    try:

        message = Protobuf.extract(message)

        if isinstance(message, ProtoOAErrorRes):

            print("\n[CTRADER API ERROR]")
            print(message)

            reactor.stop()
            return

        if isinstance(
            message,
            ProtoOAApplicationAuthRes
        ):

            print("[OK] Application authorized")

            application_authorized = True

            send_account_auth()
            return

        if isinstance(
            message,
            ProtoOAAccountAuthRes
        ):

            print("[OK] Demo account authorized")

            account_authorized = True

            start_timeframe()
            return

        if isinstance(
            message,
            ProtoOAGetTrendbarsRes
        ):

            process_trendbars(message)
            return

    except Exception:

        print("[FATAL MESSAGE ERROR]")

        traceback.print_exc()

        if reactor.running:
            reactor.stop()


# ==========================================
# MAIN
# ==========================================

def main():

    global client

    print("====================================")
    print("AYMAN TRADER BTC")
    print("CTRADER HISTORICAL DATA ENGINE")
    print("====================================")

    print("[STARTING] Connecting to cTrader...")

    client = Client(
        EndPoints.PROTOBUF_DEMO_HOST,
        EndPoints.PROTOBUF_PORT,
        TcpProtocol
    )

    client.setConnectedCallback(on_connected)

    client.setDisconnectedCallback(on_disconnected)

    client.setMessageReceivedCallback(
        on_message_received
    )

    client.startService()

    reactor.run()


if __name__ == "__main__":

    try:

        main()

    except KeyboardInterrupt:

        print("[STOPPED]")

    except Exception:

        traceback.print_exc()

        raise
