import os
import sys

from twisted.internet import reactor
from ctrader_open_api import Client, TcpProtocol, Protobuf, EndPoints
from ctrader_open_api.messages import OpenApiMessages_pb2 as OA

CLIENT_ID = os.getenv("CTRADER_CLIENT_ID")
CLIENT_SECRET = os.getenv("CTRADER_CLIENT_SECRET")
ACCESS_TOKEN = os.getenv("CTRADER_ACCESS_TOKEN")
ACCOUNT_ID = os.getenv("CTRADER_ACCOUNT_ID")

client = None


def on_connected(_client):
    req = OA.ProtoOAApplicationAuthReq()
    req.clientId = CLIENT_ID
    req.clientSecret = CLIENT_SECRET
    client.send(req)


def on_message(_client, message):
    try:
        payload = Protobuf.extract(message)

        if isinstance(payload, OA.ProtoOAApplicationAuthRes):
            req = OA.ProtoOAAccountAuthReq()
            req.ctidTraderAccountId = int(ACCOUNT_ID)
            req.accessToken = ACCESS_TOKEN
            client.send(req)

        elif isinstance(payload, OA.ProtoOAAccountAuthRes):
            req = OA.ProtoOASymbolByIdReq()
            req.ctidTraderAccountId = int(ACCOUNT_ID)
            req.symbolId.append(1310)
            client.send(req)

        elif isinstance(payload, OA.ProtoOASymbolByIdRes):
            print("\n===== BITCOIN DETAILS =====")

            for symbol in payload.symbol:
                print(symbol)

            print("===========================")
            reactor.stop()

        elif isinstance(payload, OA.ProtoOAErrorRes):
            print("[ERROR]", payload)
            reactor.stop()

    except Exception as error:
        print("[PROCESSING ERROR]", repr(error))
        reactor.stop()


def main():
    global client

    if not all([
        CLIENT_ID,
        CLIENT_SECRET,
        ACCESS_TOKEN,
        ACCOUNT_ID
    ]):
        raise ValueError("Missing GitHub Secrets")

    client = Client(
        EndPoints.PROTOBUF_DEMO_HOST,
        EndPoints.PROTOBUF_PORT,
        TcpProtocol
    )

    client.setConnectedCallback(on_connected)
    client.setMessageReceivedCallback(on_message)

    print("[STARTING] Checking Bitcoin symbol...")
    client.startService()
    reactor.run()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("[FATAL]", repr(error))
        sys.exit(1)
