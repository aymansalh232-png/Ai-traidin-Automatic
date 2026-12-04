import os
import sys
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


CLIENT_ID = os.getenv("CTRADER_CLIENT_ID")
CLIENT_SECRET = os.getenv("CTRADER_CLIENT_SECRET")
ACCESS_TOKEN = os.getenv("CTRADER_ACCESS_TOKEN")
ACCOUNT_ID = os.getenv("CTRADER_ACCOUNT_ID")
SYMBOL_ID = os.getenv("CTRADER_SYMBOL_ID")

HISTORY_DAYS = 30

TIMEFRAMES = {
    "M1": OA.ProtoOATrendbarPeriod.M1,
    "M5": OA.ProtoOATrendbarPeriod.M5,
    "M15": OA.ProtoOATrendbarPeriod.M15,
    "H1": OA.ProtoOATrendbarPeriod.H1,
}

client = None
pending = []
current_timeframe = None
downloaded = {}


def send(message):
    client.send(message)


def request_next():
    global current_timeframe

    if not pending:
        print("\n========== DOWNLOAD COMPLETE ==========")

        for timeframe, df in downloaded.items():
            print(
                f"{timeframe}: {len(df)} candles"
            )

        reactor.stop()
        return

    current_timeframe = pending.pop(0)

    now = datetime.now(timezone.utc)
    start = now - timedelta(days=HISTORY_DAYS)

    request = OA.ProtoOAGetTrendbarsReq()

    request.ctidTraderAccountId = int(ACCOUNT_ID)
    request.symbolId = int(SYMBOL_ID)
    request.period = TIMEFRAMES[current_timeframe]

    request.fromTimestamp = int(start.timestamp() * 1000)
    request.toTimestamp = int(now.timestamp() * 1000)

    print(
        f"[REQUEST] BITCOIN {current_timeframe}"
    )

    send(request)


def save_data(response):
    rows = []

    for bar in response.trendbar:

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
            "volume": bar.volume
        })

    if not rows:
        print(
            f"[WARNING] No data for {current_timeframe}"
        )
        return

    df = pd.DataFrame(rows)

    df = (
        df.drop_duplicates(subset=["timestamp"])
        .sort_values("timestamp")
        .reset_index(drop=True)
    )

    os.makedirs("data", exist_ok=True)

    filename = (
        f"data/BITCOIN_{current_timeframe}.csv"
    )

    df.to_csv(filename, index=False)

    downloaded[current_timeframe] = df

    print(
        f"[SAVED] {filename} | {len(df)} candles"
    )


def on_connected(_client):

    print("[CONNECTED] cTrader Demo")

    request = OA.ProtoOAApplicationAuthReq()

    request.clientId = CLIENT_ID
    request.clientSecret = CLIENT_SECRET

    send(request)


def on_message(_client, message):

    try:
        payload = Protobuf.extract(message)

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

        elif isinstance(
            payload,
            OA.ProtoOAAccountAuthRes
        ):

            print("[OK] Demo account authorized")

            pending.extend(TIMEFRAMES.keys())

            request_next()

        elif isinstance(
            payload,
            OA.ProtoOAGetTrendbarsRes
        ):

            save_data(payload)

            request_next()

        elif isinstance(
            payload,
            OA.ProtoOAErrorRes
        ):

            print("[CTRADER ERROR]", payload)

            reactor.stop()

    except Exception as error:

        print(
            "[PROCESSING ERROR]",
            repr(error)
        )

        reactor.stop()


def main():

    global client

    required = [
        CLIENT_ID,
        CLIENT_SECRET,
        ACCESS_TOKEN,
        ACCOUNT_ID,
        SYMBOL_ID
    ]

    if not all(required):
        raise ValueError(
            "Missing cTrader configuration"
        )

    client = Client(
        EndPoints.PROTOBUF_DEMO_HOST,
        EndPoints.PROTOBUF_PORT,
        TcpProtocol
    )

    client.setConnectedCallback(on_connected)

    client.setMessageReceivedCallback(on_message)

    print("====================================")
    print("       AYMAN TRADER BTC")
    print("       HISTORICAL DATA ENGINE")
    print("====================================")

    print("[SYMBOL] BITCOIN")
    print("[SYMBOL ID]", SYMBOL_ID)
    print("[HISTORY]", HISTORY_DAYS, "days")

    client.startService()

    reactor.run()


if __name__ == "__main__":

    try:
        main()

    except Exception as error:

        print("[FATAL ERROR]", repr(error))

        sys.exit(1)
