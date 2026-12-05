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
# ONE-YEAR HISTORICAL DATA ENGINE
# ==================================================

SYMBOL_NAME = "BITCOIN"

# Download one rolling year, ending at the moment this workflow starts.
HISTORY_DAYS = 365

# cTrader trendbar requests are paginated in batches.
CHUNK_SIZE = 4999

# Split the year into 30-day windows, then paginate each window.
WINDOW_DAYS = 30
MAX_CHUNKS_PER_TIMEFRAME = 200

REQUEST_DELAY = 0.50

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
    key for key, value in required_secrets.items()
    if not value
]

if missing:
    raise RuntimeError(
        "Missing GitHub Secrets: " + ", ".join(missing)
    )

ACCOUNT_ID = int(ACCOUNT_ID)
SYMBOL_ID = int(SYMBOL_ID)

os.makedirs(OUTPUT_DIR, exist_ok=True)


# ==================================================
# GLOBAL STATE
# ==================================================

client = None

timeframe_index = 0
current_timeframe = None

history_start_timestamp = None
history_end_timestamp = None

window_start_timestamp = None
window_end_timestamp = None
cursor_timestamp = None

window_number = 0
total_windows = 0
chunk_number = 0
total_chunks_for_timeframe = 0

all_bars = []
download_results = {}


# ==================================================
# TIME HELPERS
# ==================================================

def utc_now():
    return datetime.now(timezone.utc)


def to_milliseconds(value):
    return int(value.timestamp() * 1000)


def timestamp_to_datetime(value):
    return pd.to_datetime(value, unit="ms", utc=True)


# ==================================================
# CONVERT CTRADER BARS
# ==================================================

def convert_bar(bar):
    low_raw = int(bar.low)

    open_raw = low_raw + int(bar.deltaOpen)
    high_raw = low_raw + int(bar.deltaHigh)
    close_raw = low_raw + int(bar.deltaClose)

    timestamp_ms = int(bar.utcTimestampInMinutes) * 60 * 1000

    return {
        "timestamp": timestamp_to_datetime(timestamp_ms),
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
        | (df["high"] < df["open"])
        | (df["high"] < df["close"])
        | (df["low"] > df["open"])
        | (df["low"] > df["close"])
    )

    if invalid.any():
        bad_count = int(invalid.sum())
        raise RuntimeError(f"Invalid OHLC candles detected: {bad_count}")

    if df[["open", "high", "low", "close"]].isnull().any().any():
        raise RuntimeError("Missing OHLC values detected.")

    if (df[["open", "high", "low", "close"]] <= 0).any().any():
        raise RuntimeError("Zero or negative OHLC price detected.")

    return True


# ==================================================
# GAP DIAGNOSTICS
# ==================================================

def calculate_gap_stats(df, timeframe):
    interval_minutes = TIMEFRAME_MINUTES[timeframe]

    if len(df) < 2:
        return 0, 0

    differences = df["timestamp"].diff().dropna()
    expected = pd.Timedelta(minutes=interval_minutes)

    gap_mask = differences > expected
    gap_count = int(gap_mask.sum())

    missing_candles = 0
    if gap_count:
        missing_candles = int(
            sum(
                max(0, round(delta / expected) - 1)
                for delta in differences[gap_mask]
            )
        )

    max_gap_minutes = (
        int(differences.max().total_seconds() / 60)
        if len(differences)
        else 0
    )

    return missing_candles, max_gap_minutes


# ==================================================
# SAVE TIMEFRAME DATA
# ==================================================

def save_timeframe_data(tf, bars):
    if not bars:
        raise RuntimeError(f"No data received for {tf}")

    print(f"[PROCESSING] {tf} | Raw candles: {len(bars)}")

    df = pd.DataFrame(bars)

    df = df.drop_duplicates(
        subset=["timestamp"],
        keep="last",
    )

    df = df.sort_values("timestamp").reset_index(drop=True)

    start_dt = timestamp_to_datetime(history_start_timestamp)
    end_dt = timestamp_to_datetime(history_end_timestamp)

    df = df[
        (df["timestamp"] >= start_dt)
        & (df["timestamp"] <= end_dt)
    ].copy()

    # Keep only fully closed candles.
    duration = timedelta(minutes=TIMEFRAME_MINUTES[tf])
    current_time = utc_now()

    df = df[
        df["timestamp"] + duration <= current_time
    ].copy()

    df = df.sort_values("timestamp").reset_index(drop=True)

    if df.empty:
        raise RuntimeError(f"No closed candles available for {tf}")

    validate_ohlc(df)

    missing_candles, max_gap_minutes = calculate_gap_stats(df, tf)

    file_path = os.path.join(
        OUTPUT_DIR,
        f"{SYMBOL_NAME}_{tf}.csv",
    )

    df.to_csv(file_path, index=False)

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
    print(f"[MISSING CANDLES ESTIMATE] {missing_candles}")
    print(f"[MAX GAP MINUTES] {max_gap_minutes}")
    print("====================================")

    download_results[tf] = {
        "candles": len(df),
        "first": str(first_time),
        "last": str(last_time),
        "missing_candles_estimate": missing_candles,
        "max_gap_minutes": max_gap_minutes,
        "file": file_path,
    }


# ==================================================
# START DOWNLOAD
# ==================================================

def start_timeframe():
    global current_timeframe
    global history_start_timestamp
    global history_end_timestamp
    global total_windows
    global window_number
    global all_bars
    global total_chunks_for_timeframe

    if timeframe_index >= len(TIMEFRAMES):
        finish_download()
        return

    current_timeframe = list(TIMEFRAMES.keys())[timeframe_index]

    now = utc_now()
    start_dt = now - timedelta(days=HISTORY_DAYS)

    history_start_timestamp = to_milliseconds(start_dt)
    history_end_timestamp = to_milliseconds(now)

    total_windows = (HISTORY_DAYS + WINDOW_DAYS - 1) // WINDOW_DAYS
    window_number = 0
    total_chunks_for_timeframe = 0
    all_bars = []

    print("\n====================================")
    print(f"[START] {SYMBOL_NAME} {current_timeframe}")
    print(f"[HISTORY] {HISTORY_DAYS} days")
    print(f"[FROM] {start_dt}")
    print(f"[TO] {now}")
    print(f"[WINDOW SIZE] {WINDOW_DAYS} days")
    print(f"[WINDOWS] approximately {total_windows}")
    print("====================================")

    start_next_window()


# ==================================================
# START NEXT 30-DAY WINDOW
# ==================================================

def start_next_window():
    global window_start_timestamp
    global window_end_timestamp
    global cursor_timestamp
    global window_number
    global chunk_number

    if window_number >= total_windows:
        finish_timeframe()
        return

    if window_number == 0:
        window_end_timestamp = history_end_timestamp
    else:
        # Windows are inclusive; subtract 1 ms to avoid overlap.
        window_end_timestamp = window_start_timestamp - 1

    window_start_timestamp = max(
        history_start_timestamp,
        window_end_timestamp - WINDOW_DAYS * 24 * 60 * 60 * 1000,
    )

    cursor_timestamp = window_end_timestamp
    chunk_number = 0
    window_number += 1

    print("\n------------------------------------")
    print(
        f"[WINDOW {window_number}/{total_windows}] "
        f"{current_timeframe}"
    )
    print(
        f"[WINDOW FROM] "
        f"{timestamp_to_datetime(window_start_timestamp)}"
    )
    print(
        f"[WINDOW TO] "
        f"{timestamp_to_datetime(window_end_timestamp)}"
    )
    print("------------------------------------")

    send_next_chunk()


# ==================================================
# SEND PAGINATED HISTORICAL REQUEST
# ==================================================

def send_next_chunk():
    global chunk_number
    global total_chunks_for_timeframe

    if cursor_timestamp < window_start_timestamp:
        finish_window()
        return

    if total_chunks_for_timeframe >= MAX_CHUNKS_PER_TIMEFRAME:
        raise RuntimeError(
            f"Safety limit reached for {current_timeframe}: "
            f"{total_chunks_for_timeframe} chunks. "
            "Download stopped to avoid silently incomplete data."
        )

    request = ProtoOAGetTrendbarsReq()
    request.ctidTraderAccountId = ACCOUNT_ID
    request.symbolId = SYMBOL_ID
    request.period = TIMEFRAMES[current_timeframe]
    request.fromTimestamp = window_start_timestamp
    request.toTimestamp = cursor_timestamp
    request.count = CHUNK_SIZE

    chunk_number += 1
    total_chunks_for_timeframe += 1

    print(
        f"[REQUEST] {current_timeframe} | "
        f"Window {window_number}/{total_windows} | "
        f"Chunk #{chunk_number} | "
        f"Total chunks: {total_chunks_for_timeframe}"
    )
    print(
        f"[TO] {timestamp_to_datetime(cursor_timestamp)}"
    )

    client.send(request)


# ==================================================
# PROCESS HISTORICAL RESPONSE
# ==================================================

def process_trendbars(message):
    global cursor_timestamp
    global all_bars

    bars = list(message.trendbar)

    print(
        f"[RECEIVED] {current_timeframe} | "
        f"Window {window_number}/{total_windows}: "
        f"{len(bars)} candles"
    )

    # An empty response inside a requested 30-day window is treated
    # as a failure, not as proof that the historical year is complete.
    if not bars:
        raise RuntimeError(
            f"Empty cTrader response for {current_timeframe}, "
            f"window {window_number}/{total_windows}. "
            "Stopped to prevent an incomplete historical dataset."
        )

    converted = [convert_bar(bar) for bar in bars]
    all_bars.extend(converted)

    timestamps = [
        int(bar["timestamp"].timestamp() * 1000)
        for bar in converted
    ]

    oldest_timestamp = min(timestamps)
    newest_timestamp = max(timestamps)

    print(
        f"[RANGE] {timestamp_to_datetime(oldest_timestamp)}"
        f" -> {timestamp_to_datetime(newest_timestamp)}"
    )
    print(f"[TOTAL COLLECTED] {len(all_bars)}")

    # This window is complete only after its earliest requested
    # timestamp has been reached.
    if oldest_timestamp <= window_start_timestamp:
        print("[WINDOW COMPLETE] Reached the beginning of this window.")
        finish_window()
        return

    # Do not stop merely because the returned batch has fewer than
    # CHUNK_SIZE bars. Continue backwards until the window boundary.
    new_cursor = oldest_timestamp - 1

    if new_cursor >= cursor_timestamp:
        raise RuntimeError(
            "Pagination cursor failed to move backwards. "
            "Stopping to prevent an infinite request loop."
        )

    cursor_timestamp = new_cursor

    print("[PAGINATION] Requesting the preceding batch...")

    reactor.callLater(REQUEST_DELAY, send_next_chunk)


# ==================================================
# FINISH CURRENT WINDOW
# ==================================================

def finish_window():
    print("\n------------------------------------")
    print(
        f"[WINDOW FINISHED] {current_timeframe} "
        f"{window_number}/{total_windows}"
    )
    print(f"[COLLECTED SO FAR] {len(all_bars)}")
    print("------------------------------------")

    reactor.callLater(REQUEST_DELAY, start_next_window)


# ==================================================
# FINISH TIMEFRAME
# ==================================================

def finish_timeframe():
    global timeframe_index

    print("\n====================================")
    print(f"[TIMEFRAME DOWNLOAD FINISHED] {current_timeframe}")
    print(f"[TOTAL RAW RECEIVED] {len(all_bars)}")
    print("====================================")

    save_timeframe_data(current_timeframe, all_bars)

    timeframe_index += 1

    reactor.callLater(REQUEST_DELAY, start_timeframe)


# ==================================================
# FINISH ALL DOWNLOADS
# ==================================================

def finish_download():
    print("\n")
    print("====================================")
    print("       ONE-YEAR DOWNLOAD COMPLETE")
    print("====================================")

    for tf in TIMEFRAMES:
        result = download_results.get(tf)

        if not result:
            raise RuntimeError(f"{tf}: MISSING")

        print(
            f"{tf}: {result['candles']} candles | "
            f"Missing estimate: {result['missing_candles_estimate']} | "
            f"Max gap: {result['max_gap_minutes']} min"
        )
        print(f"  FROM: {result['first']}")
        print(f"  TO:   {result['last']}")
        print(f"  FILE: {result['file']}")

    if len(download_results) != len(TIMEFRAMES):
        raise RuntimeError("Some timeframe files were not downloaded.")

    print("\n[OK] All timeframe CSV files were saved.")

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
    if reactor.running:
        reactor.stop()


# ==================================================
# MESSAGE CALLBACK
# ==================================================

def on_message_received(_client, raw_message):
    try:
        message = Protobuf.extract(raw_message)

        if isinstance(message, ProtoOAErrorRes):
            print("\n[CTRADER API ERROR]")
            print(message)
            raise RuntimeError("cTrader returned an API error.")

        if isinstance(message, ProtoOAApplicationAuthRes):
            print("[OK] Application authorized")
            send_account_auth()
            return

        if isinstance(message, ProtoOAAccountAuthRes):
            print("[OK] Demo account authorized")
            start_timeframe()
            return

        if isinstance(message, ProtoOAGetTrendbarsRes):
            process_trendbars(message)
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
    print("   ONE-YEAR HISTORICAL DATA ENGINE")
    print("====================================")

    print("[STARTING] Connecting to cTrader...")

    client = Client(
        EndPoints.PROTOBUF_DEMO_HOST,
        EndPoints.PROTOBUF_PORT,
        TcpProtocol,
    )

    client.setConnectedCallback(on_connected)
    client.setDisconnectedCallback(on_disconnected)
    client.setMessageReceivedCallback(on_message_received)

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
