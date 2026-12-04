import os
import traceback
from datetime import datetime, timedelta, timezone

import pandas as pd

from twisted.internet import reactor

from ctrader_open_api import Client, TcpProtocol, EndPoints

from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAApplicationAuthReq,
    ProtoOAAccountAuthReq,
    ProtoOAGetTrendbarsReq,
    ProtoOAApplicationAuthRes,
    ProtoOAAccountAuthRes,
    ProtoOAGetTrendbarsRes,
    ProtoOAErrorRes,
)

from ctrader_open_api.protobuf import Protobuf


# ==================================================
# AYMAN TRADER BTC
# HISTORICAL DATA ENGINE
# ==================================================

SYMBOL_NAME = "BITCOIN"

HISTORY_DAYS = 30

CHUNK_SIZE = 4999

MIN_FULL_CHUNK = 4900

MAX_CHUNKS_PER_TIMEFRAME = 100

REQUEST_DELAY = 0.35

PRICE_DIVISOR = 100000

OUTPUT_DIR = "data"


# ==================================================
# GITHUB SECRETS
# ==================================================

CLIENT_ID = os.getenv("CTRADER_CLIENT_ID")
CLIENT_SECRET = os.getenv("CTRADER_CLIENT_SECRET")
ACCESS_TOKEN = os.getenv("CTRADER_ACCESS_TOKEN")
ACCOUNT_ID = os.getenv("CTRADER_ACCOUNT_ID")
SYMBOL_ID = os.getenv("CTRADER_SYMBOL_ID")


# ==================================================
# TIMEFRAMES
# ==================================================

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


# ==================================================
# VALIDATE SETTINGS
# ==================================================

required_secrets = {
    "CTRADER_CLIENT_ID": CLIENT_ID,
    "CTRADER_CLIENT_SECRET": CLIENT_SECRET,
    "CTRADER_ACCESS_TOKEN": ACCESS_TOKEN,
    "CTRADER_ACCOUNT_ID": ACCOUNT_ID,
    "CTRADER_SYMBOL_ID": SYMBOL_ID,
}

missing = [
    key
    for key, value in required_secrets.items()
    if not value
]

if missing:
    raise RuntimeError(
        "Missing GitHub Secrets: "
        + ", ".join(missing)
    )

ACCOUNT_ID = int(ACCOUNT_ID)
SYMBOL_ID = int(SYMBOL_ID)

os.makedirs(OUTPUT_DIR, exist_ok=True)


# ==================================================
# GLOBAL VARIABLES
# ==================================================

client = None

timeframe_index = 0

current_timeframe = None

start_timestamp = None
end_timestamp = None
cursor_timestamp = None

all_bars = []

chunk_number = 0

download_results = {}

download_failed = False


# ==================================================
# TIME FUNCTIONS
# ==================================================

def utc_now():
    return datetime.now(timezone.utc)


def to_milliseconds(value):
    return int(value.timestamp() * 1000)


def timestamp_to_datetime(value):
    return pd.to_datetime(
        value,
        unit="ms",
        utc=True
    )


# ==================================================
# CONVERT CTRADER BARS
# ==================================================

def convert_bar(bar):

    low_raw = int(bar.low)

    open_raw = low_raw + int(bar.deltaOpen)

    high_raw = low_raw + int(bar.deltaHigh)

    close_raw = low_raw + int(bar.deltaClose)

    timestamp_ms = (
        int(bar.utcTimestampInMinutes) * 60 * 1000
    )

    return {
        "timestamp": timestamp_to_datetime(
            timestamp_ms
        ),

        "open": open_raw / PRICE_DIVISOR,

        "high": high_raw / PRICE_DIVISOR,

        "low": low_raw / PRICE_DIVISOR,

        "close": close_raw / PRICE_DIVISOR,
    }


# ==================================================
# VALIDATE OHLC
# ==================================================

def validate_ohlc(df):

    invalid = (
        (df["high"] < df["low"])
        |
        (df["high"] < df["open"])
        |
        (df["high"] < df["close"])
        |
        (df["low"] > df["open"])
        |
        (df["low"] > df["close"])
    )

    if invalid.any():

        raise RuntimeError(
            "Invalid OHLC values detected."
        )

    if df[
        ["open", "high", "low", "close"]
    ].isnull().any().any():

        raise RuntimeError(
            "Missing OHLC values detected."
        )

    return True


# ==================================================
# SAVE DATA
# ==================================================

def save_timeframe_data(tf, bars):

    if not bars:

        raise RuntimeError(
            f"No data received for {tf}"
        )

    print(
        f"[PROCESSING] {tf} "
        f"Total received: {len(bars)}"
    )

    df = pd.DataFrame(bars)

    # Remove duplicates
    df = df.drop_duplicates(
        subset=["timestamp"],
        keep="last"
    )

    # Sort chronologically
    df = df.sort_values(
        "timestamp"
    ).reset_index(drop=True)

    # Keep requested historical period only
    start_dt = timestamp_to_datetime(
        start_timestamp
    )

    end_dt = timestamp_to_datetime(
        end_timestamp
    )

    df = df[
        (df["timestamp"] >= start_dt)
        &
        (df["timestamp"] <= end_dt)
    ].copy()

    # Remove incomplete candles
    duration = timedelta(
        minutes=TIMEFRAME_MINUTES[tf]
    )

    current_time = utc_now()

    df = df[
        df["timestamp"] + duration <= current_time
    ].copy()

    df = df.sort_values(
        "timestamp"
    ).reset_index(drop=True)

    if df.empty:

        raise RuntimeError(
            f"No closed candles available for {tf}"
        )

    validate_ohlc(df)

    # Save CSV
    file_path = os.path.join(
        OUTPUT_DIR,
        f"{SYMBOL_NAME}_{tf}.csv"
    )

    df.to_csv(
        file_path,
        index=False
    )

    first_time = df["timestamp"].iloc[0]

    last_time = df["timestamp"].iloc[-1]

    last_price = df["close"].iloc[-1]

    print("\n====================================")
    print(f"[SAVED] {file_path}")
    print(f"[TIMEFRAME] {tf}")
    print(f"[CANDLES] {len(df)}")
    print(f"[FIRST] {first_time}")
    print(f"[LAST] {last_time}")
    print(f"[LAST PRICE] {last_price}")
    print("====================================")

    download_results[tf] = {
        "candles": len(df),
        "first": str(first_time),
        "last": str(last_time),
        "file": file_path,
    }


# ==================================================
# START TIMEFRAME
# ==================================================

def start_timeframe():

    global current_timeframe

    global start_timestamp
    global end_timestamp
    global cursor_timestamp

    global all_bars
    global chunk_number

    if timeframe_index >= len(TIMEFRAMES):

        finish_download()

        return

    current_timeframe = list(
        TIMEFRAMES.keys()
    )[timeframe_index]

    now = utc_now()

    start_dt = now - timedelta(
        days=HISTORY_DAYS
    )

    start_timestamp = to_milliseconds(
        start_dt
    )

    end_timestamp = to_milliseconds(
        now
    )

    cursor_timestamp = end_timestamp

    all_bars = []

    chunk_number = 0

    print("\n====================================")
    print(f"[START] {SYMBOL_NAME} {current_timeframe}")
    print(f"[HISTORY] {HISTORY_DAYS} days")
    print(f"[FROM] {start_dt}")
    print(f"[TO] {now}")
    print("====================================")

    send_next_chunk()


# ==================================================
# SEND HISTORICAL REQUEST
# ==================================================

def send_next_chunk():

    global chunk_number

    if cursor_timestamp <= start_timestamp:

        finish_timeframe()

        return

    if chunk_number >= MAX_CHUNKS_PER_TIMEFRAME:

        raise RuntimeError(
            f"Maximum chunks reached for {current_timeframe}"
        )

    request = ProtoOAGetTrendbarsReq()

    request.ctidTraderAccountId = ACCOUNT_ID

    request.symbolId = SYMBOL_ID

    request.period = TIMEFRAMES[
        current_timeframe
    ]

    request.fromTimestamp = start_timestamp

    request.toTimestamp = cursor_timestamp

    request.count = CHUNK_SIZE

    chunk_number += 1

    print(
        f"\n[REQUEST] {current_timeframe} "
        f"Chunk #{chunk_number}"
    )

    print(
        f"[TO TIMESTAMP] "
        f"{timestamp_to_datetime(cursor_timestamp)}"
    )

    client.send(request)


# ==================================================
# PROCESS HISTORICAL RESPONSE
# ==================================================

def process_trendbars(message):

    global cursor_timestamp

    global all_bars

    bars = list(
        message.trendbar
    )

    print(
        f"[RECEIVED] {current_timeframe}: "
        f"{len(bars)} candles"
    )

    if not bars:

        print(
            "[INFO] No older candles available."
        )

        finish_timeframe()

        return

    converted = []

    for bar in bars:

        converted.append(
            convert_bar(bar)
        )

    all_bars.extend(converted)

    timestamps = [
        int(
            bar["timestamp"].timestamp() * 1000
        )
        for bar in converted
    ]

    oldest_timestamp = min(timestamps)

    newest_timestamp = max(timestamps)

    print(
        f"[RANGE] "
        f"{timestamp_to_datetime(oldest_timestamp)}"
        f" -> "
        f"{timestamp_to_datetime(newest_timestamp)}"
    )

    print(
        f"[TOTAL COLLECTED] {len(all_bars)}"
    )

    # Reached the requested start
    if oldest_timestamp <= start_timestamp:

        print(
            "[COMPLETE] Reached requested start date."
        )

        finish_timeframe()

        return

    # cTrader may return fewer bars when no more
    # historical bars are available.
    has_more = getattr(
        message,
        "hasMore",
        False
    )

    if len(bars) < MIN_FULL_CHUNK and not has_more:

        print(
            "[INFO] No further historical batch indicated."
        )

        finish_timeframe()

        return

    # Move cursor to before the oldest received bar
    new_cursor = oldest_timestamp - 1

    if new_cursor >= cursor_timestamp:

        raise RuntimeError(
            "Pagination cursor did not move backwards."
        )

    cursor_timestamp = new_cursor

    print(
        "[PAGINATION] Requesting older candles..."
    )

    reactor.callLater(
        REQUEST_DELAY,
        send_next_chunk
    )


# ==================================================
# FINISH TIMEFRAME
# ==================================================

def finish_timeframe():

    global timeframe_index

    print("\n====================================")
    print(f"[FINISH] {current_timeframe}")
    print(f"[TOTAL RECEIVED] {len(all_bars)}")
    print("====================================")

    save_timeframe_data(
        current_timeframe,
        all_bars
    )

    timeframe_index += 1

    reactor.callLater(
        REQUEST_DELAY,
        start_timeframe
    )


# ==================================================
# FINISH DOWNLOAD
# ==================================================

def finish_download():

    print("\n")
    print("====================================")
    print("       DOWNLOAD COMPLETE")
    print("====================================")

    for tf in TIMEFRAMES:

        result = download_results.get(tf)

        if result:

            print(
                f"{tf}: {result['candles']} candles"
            )

            print(
                f"  FROM: {result['first']}"
            )

            print(
                f"  TO:   {result['last']}"
            )

        else:

            print(
                f"{tf}: MISSING"
            )

    if len(download_results) != len(TIMEFRAMES):

        raise RuntimeError(
            "Some timeframes were not downloaded."
        )

    print("\n[OK] All timeframe files saved.")

    if reactor.running:

        reactor.stop()


# ==================================================
# AUTHENTICATION
# ==================================================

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


# ==================================================
# CONNECTION CALLBACKS
# ==================================================

def on_connected(_client):

    print("[CONNECTED] cTrader Demo")

    send_application_auth()


def on_disconnected(_client, reason):

    print("[DISCONNECTED]", reason)


# ==================================================
# MESSAGE CALLBACK
# ==================================================

def on_message_received(_client, raw_message):

    try:

        message = Protobuf.extract(
            raw_message
        )

        if isinstance(message, ProtoOAErrorRes):

            print("\n[CTRADER API ERROR]")

            print(message)

            raise RuntimeError(
                "cTrader returned an API error."
            )

        if isinstance(
            message,
            ProtoOAApplicationAuthRes
        ):

            print(
                "[OK] Application authorized"
            )

            send_account_auth()

            return

        if isinstance(
            message,
            ProtoOAAccountAuthRes
        ):

            print(
                "[OK] Demo account authorized"
            )

            start_timeframe()

            return

        if isinstance(
            message,
            ProtoOAGetTrendbarsRes
        ):

            process_trendbars(
                message
            )

            return

    except Exception:

        print("\n[FATAL ERROR]")

        traceback.print_exc()

        if reactor.running:

            reactor.stop()


# ==================================================
# MAIN
# ==================================================

def main():

    global client

    print("====================================")
    print("       AYMAN TRADER BTC")
    print("   HISTORICAL DATA ENGINE")
    print("====================================")

    print(
        "[STARTING] Connecting to cTrader..."
    )

    client = Client(
        EndPoints.PROTOBUF_DEMO_HOST,
        EndPoints.PROTOBUF_PORT,
        TcpProtocol
    )

    client.setConnectedCallback(
        on_connected
    )

    client.setDisconnectedCallback(
        on_disconnected
    )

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

        print("\n[PROGRAM ERROR]")

        traceback.print_exc()

        raise
