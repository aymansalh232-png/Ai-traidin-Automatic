import os
import sys
import time
import pandas as pd

from datetime import datetime, timedelta, timezone

from twisted.internet import reactor

from ctrader_open_api import (
    Client,
    TcpProtocol,
    Protobuf,
    EndPoints
)

from ctrader_open_api.messages import OpenApiMessages_pb2 as OA


# ==========================================
# AYMAN TRADER BTC
# HISTORICAL DATA ENGINE
# ==========================================

CLIENT_ID = os.getenv("CTRADER_CLIENT_ID")
CLIENT_SECRET = os.getenv("CTRADER_CLIENT_SECRET")
ACCESS_TOKEN = os.getenv("CTRADER_ACCESS_TOKEN")
ACCOUNT_ID = os.getenv("CTRADER_ACCOUNT_ID")
SYMBOL_ID = os.getenv("CTRADER_SYMBOL_ID")

SYMBOL_NAME = "BITCOIN"
HISTORY_DAYS = 30
MAX_BARS = 5000

# cTrader official timeframe enum values
TIMEFRAMES = {
    "M1": 1,
    "M5": 5,
    "M15": 7,
    "H1": 9,
}

client = None

pending = []
current_timeframe = None

downloaded = {}
request_started = False


# ==========================================
# VALIDATE CONFIGURATION
# ==========================================

def validate_config():

    required = {
        "CTRADER_CLIENT_ID": CLIENT_ID,
        "CTRADER_CLIENT_SECRET": CLIENT_SECRET,
        "CTRADER_ACCESS_TOKEN": ACCESS_TOKEN,
        "CTRADER_ACCOUNT_ID": ACCOUNT_ID,
        "CTRADER_SYMBOL_ID": SYMBOL_ID,
    }

    missing = [
        name for name, value in required.items()
        if not value
    ]

    if missing:
        raise ValueError(
            "Missing GitHub Secrets: " + ", ".join(missing)
        )


# ==========================================
# SEND MESSAGE
# ==========================================

def send(message):

    client.send(message)


# ==========================================
# REQUEST HISTORICAL DATA
# ==========================================

def request_next():

    global current_timeframe
    global request_started

    if not pending:

        print("\n====================================")
        print("HISTORICAL DATA DOWNLOAD FINISHED")
        print("====================================")

        for timeframe, df in downloaded.items():

            print(
                f"{timeframe}: {len(df)} candles"
            )

        print("\nFiles saved successfully.")

        reactor.stop()
        return

    current_timeframe = pending.pop(0)

    now = datetime.now(timezone.utc)

    start = now - timedelta(
        days=HISTORY_DAYS
    )

    request = OA.ProtoOAGetTrendbarsReq()

    request.ctidTraderAccountId = int(
        ACCOUNT_ID
    )

    request.symbolId = int(
        SYMBOL_ID
    )

    request.period = TIMEFRAMES[
        current_timeframe
    ]

    request.fromTimestamp = int(
        start.timestamp() * 1000
    )

    request.toTimestamp = int(
        now.timestamp() * 1000
    )

    request.count = MAX_BARS

    print("\n------------------------------------")
    print("[REQUEST]", SYMBOL_NAME)
    print("[TIMEFRAME]", current_timeframe)
    print("[PERIOD]", TIMEFRAMES[current_timeframe])
    print("------------------------------------")

    request_started = True

    send(request)


# ==========================================
# PROCESS HISTORICAL BARS
# ==========================================

def save_data(response):

    global request_started

    timeframe = current_timeframe

    rows = []

    for bar in response.trendbar:

        low_raw = bar.low

        open_raw = low_raw + bar.deltaOpen
        high_raw = low_raw + bar.deltaHigh
        close_raw = low_raw + bar.deltaClose

        rows.append({

            "timestamp": pd.to_datetime(
                bar.utcTimestampInMinutes,
                unit="m",
                utc=True
            ),

            "open": round(
                open_raw / 100000.0,
                2
            ),

            "high": round(
                high_raw / 100000.0,
                2
            ),

            "low": round(
                low_raw / 100000.0,
                2
            ),

            "close": round(
                close_raw / 100000.0,
                2
            ),

            "volume": int(
                bar.volume
            ),

        })

    if not rows:

        print(
            "[WARNING] No candles received:",
            timeframe
        )

        downloaded[timeframe] = pd.DataFrame()

        request_started = False

        request_next()
        return

    df = pd.DataFrame(rows)

    df = df.drop_duplicates(
        subset=["timestamp"]
    )

    df = df.sort_values(
        "timestamp"
    )

    df = df.reset_index(
        drop=True
    )

    # Remove invalid prices
    df = df[
        (df["open"] > 0) &
        (df["high"] > 0) &
        (df["low"] > 0) &
        (df["close"] > 0)
    ]

    # Validate candle structure
    df = df[
        (df["high"] >= df["low"]) &
        (df["high"] >= df["open"]) &
        (df["high"] >= df["close"]) &
        (df["low"] <= df["open"]) &
        (df["low"] <= df["close"])
    ]

    os.makedirs(
        "data",
        exist_ok=True
    )

    filename = (
        f"data/BITCOIN_{timeframe}.csv"
    )

    df.to_csv(
        filename,
        index=False
    )

    downloaded[timeframe] = df

    print("\n[SAVED]", filename)

    print("[CANDLES]", len(df))

    if not df.empty:

        print(
            "[FIRST]",
            df.iloc[0]["timestamp"]
        )

        print(
            "[LAST]",
            df.iloc[-1]["timestamp"]
        )

        print(
            "[LAST PRICE]",
            df.iloc[-1]["close"]
        )

    request_started = False

    request_next()


# ==========================================
# CONNECTION CALLBACK
# ==========================================

def on_connected(_client):

    print("[CONNECTED] cTrader Demo")

    request = OA.ProtoOAApplicationAuthReq()

    request.clientId = CLIENT_ID

    request.clientSecret = CLIENT_SECRET

    send(request)


# ==========================================
# MESSAGE CALLBACK
# ==========================================

def on_message(_client, message):

    try:

        payload = Protobuf.extract(message)

        # Application authentication
        if isinstance(
            payload,
            OA.ProtoOAApplicationAuthRes
        ):

            print("[OK] Application authorized")

            request = OA.ProtoOAAccountAuthReq()

            request.ctidTraderAccountId = int(
                ACCOUNT_ID
            )

            request.accessToken = ACCESS_TOKEN

            send(request)

            return

        # Account authentication
        if isinstance(
            payload,
            OA.ProtoOAAccountAuthRes
        ):

            print("[OK] Demo account authorized")

            print("[SYMBOL]", SYMBOL_NAME)

            print("[SYMBOL ID]", SYMBOL_ID)

            pending.extend(
                TIMEFRAMES.keys()
            )

            request_next()

            return

        # Historical data response
        if isinstance(
            payload,
            OA.ProtoOAGetTrendbarsRes
        ):

            print(
                "[RECEIVED]",
                len(payload.trendbar),
                "candles"
            )

            save_data(payload)

            return

        # API error
        if isinstance(
            payload,
            OA.ProtoOAErrorRes
        ):

            print("\n[CTRADER ERROR]")

            print(payload)

            reactor.stop()

            return

    except Exception as error:

        print(
            "[PROCESSING ERROR]",
            repr(error)
        )

        reactor.stop()


# ==========================================
# DISCONNECTION CALLBACK
# ==========================================

def on_disconnected(_client, reason):

    print("[DISCONNECTED]", reason)

    if reactor.running:
        reactor.stop()


# ==========================================
# MAIN
# ==========================================

def main():

    global client

    validate_config()

    print("====================================")
    print("       AYMAN TRADER BTC")
    print("       HISTORICAL DATA ENGINE")
    print("====================================")

    print("[SYMBOL] BITCOIN")
    print("[SYMBOL ID]", SYMBOL_ID)

    print("[ACCOUNT]", ACCOUNT_ID)

    print("[HISTORY DAYS]", HISTORY_DAYS)

    print("[TIMEFRAMES]", list(TIMEFRAMES.keys()))

    print("====================================")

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
        on_message
    )

    print("[STARTING] Connecting to cTrader...")

    client.startService()

    reactor.run()


# ==========================================
# ENTRY POINT
# ==========================================

if __name__ == "__main__":

    try:

        main()

    except KeyboardInterrupt:

        print("[STOPPED]")

    except Exception as error:

        print("[FATAL ERROR]", repr(error))

        sys.exit(1)
