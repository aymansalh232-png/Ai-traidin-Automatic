import os
import sys
import time
import pandas as pd

from datetime import datetime, timedelta, timezone

from twisted.internet import reactor
from ctrader_open_api import Client, TcpProtocol, Protobuf, EndPoints
from ctrader_open_api.messages import OpenApiMessages_pb2 as OA


# ==========================================
# AYMAN TRADER BTC - CTRADER DATA FEED
# ==========================================

CLIENT_ID = os.getenv("CTRADER_CLIENT_ID")
CLIENT_SECRET = os.getenv("CTRADER_CLIENT_SECRET")
ACCESS_TOKEN = os.getenv("CTRADER_ACCESS_TOKEN")
ACCOUNT_ID = os.getenv("CTRADER_ACCOUNT_ID")

SYMBOL_ID = os.getenv("CTRADER_SYMBOL_ID")

HOST = EndPoints.PROTOBUF_DEMO_HOST
PORT = EndPoints.PROTOBUF_PORT

TIMEFRAMES = {
    "M1": OA.ProtoOATrendbarPeriod.M1,
    "M5": OA.ProtoOATrendbarPeriod.M5,
    "M15": OA.ProtoOATrendbarPeriod.M15,
    "H1": OA.ProtoOATrendbarPeriod.H1,
}

DAYS_HISTORY = 30

client = None
authenticated = False
account_authenticated = False
pending_timeframes = []
all_data = {}


def validate_config():
    required = {
        "CTRADER_CLIENT_ID": CLIENT_ID,
        "CTRADER_CLIENT_SECRET": CLIENT_SECRET,
        "CTRADER_ACCESS_TOKEN": ACCESS_TOKEN,
        "CTRADER_ACCOUNT_ID": ACCOUNT_ID,
        "CTRADER_SYMBOL_ID": SYMBOL_ID,
    }

    missing = [key for key, value in required.items() if not value]

    if missing:
        raise ValueError(
            "Missing configuration: " + ", ".join(missing)
        )


def send_message(message):
    client.send(message)


def request_history(timeframe):
    period = TIMEFRAMES[timeframe]

    now = datetime.now(timezone.utc)
    start = now - timedelta(days=DAYS_HISTORY)

    request = OA.ProtoOAGetTrendbarsReq()

    request.ctidTraderAccountId = int(ACCOUNT_ID)
    request.symbolId = int(SYMBOL_ID)
    request.period = period
    request.fromTimestamp = int(start.timestamp() * 1000)
    request.toTimestamp = int(now.timestamp() * 1000)

    print(f"[REQUEST] BTCUSD {timeframe}")

    send_message(request)


def save_bars(message, timeframe):
    rows = []

    for bar in message.trendbar:
        low = bar.low / 100000.0

        rows.append({
            "timestamp": pd.to_datetime(
                bar.utcTimestampInMinutes,
                unit="m",
                utc=True
            ),
            "open": (bar.low + bar.deltaOpen) / 100000.0,
            "high": (bar.low + bar.deltaHigh) / 100000.0,
            "low": low,
            "close": (bar.low + bar.deltaClose) / 100000.0,
            "volume": getattr(bar, "volume", 0),
        })

    if not rows:
        print(f"[WARNING] No bars received for {timeframe}")
        return

    df = pd.DataFrame(rows)

    df = (
        df.drop_duplicates(subset=["timestamp"])
        .sort_values("timestamp")
        .reset_index(drop=True)
    )

    os.makedirs("data", exist_ok=True)

    filename = f"data/BTCUSD_{timeframe}.csv"

    df.to_csv(filename, index=False)

    all_data[timeframe] = df

    print(
        f"[SAVED] {timeframe}: {len(df)} candles -> {filename}"
    )


def on_connected(_client):
    print("[CONNECTED] cTrader Demo")

    request = OA.ProtoOAApplicationAuthReq()
    request.clientId = CLIENT_ID
    request.clientSecret = CLIENT_SECRET

    send_message(request)


def on_disconnected(_client, reason):
    print("[DISCONNECTED]", reason)


def on_error(_client, error):
    print("[ERROR]", error)


def on_message_received(_client, message):
    global authenticated
    global account_authenticated

    try:
        payload = Protobuf.extract(message)

        if isinstance(payload, OA.ProtoOAApplicationAuthRes):
            authenticated = True

            print("[OK] APPLICATION AUTHORIZED")

            request = OA.ProtoOAAccountAuthReq()
            request.ctidTraderAccountId = int(ACCOUNT_ID)
            request.accessToken = ACCESS_TOKEN

            send_message(request)

            return

        if isinstance(payload, OA.ProtoOAAccountAuthRes):
            account_authenticated = True

            print("[OK] DEMO ACCOUNT AUTHORIZED")

            pending_timeframes.extend(TIMEFRAMES.keys())

            request_next_timeframe()

            return

        if isinstance(payload, OA.ProtoOAGetTrendbarsRes):
            timeframe = current_timeframe[0]

            save_bars(payload, timeframe)

            request_next_timeframe()

            return

        if isinstance(payload, OA.ProtoOAErrorRes):
            print("[CTRADER ERROR]", payload)

            reactor.stop()

    except Exception as error:
        print("[PROCESSING ERROR]", repr(error))
        reactor.stop()


current_timeframe = [None]


def request_next_timeframe():
    if not pending_timeframes:
        print("\n================================")
        print("HISTORICAL DATA DOWNLOAD FINISHED")
        print("================================")

        for name, df in all_data.items():
            print(f"{name}: {len(df)} candles")

        reactor.stop()
        return

    timeframe = pending_timeframes.pop(0)
    current_timeframe[0] = timeframe

    request_history(timeframe)


def main():
    global client

    validate_config()

    print("================================")
    print("      AYMAN TRADER BTC")
    print("      CTRADER DATA FEED")
    print("================================")

    client = Client(HOST, PORT, TcpProtocol)

    client.setConnectedCallback(on_connected)
    client.setDisconnectedCallback(on_disconnected)
    client.setMessageReceivedCallback(on_message_received)

    print("[STARTING] Connecting to cTrader Demo...")

    client.startService()

    reactor.run()


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        print("Stopped by user.")

    except Exception as error:
        print("[FATAL ERROR]", repr(error))
        sys.exit(1)
