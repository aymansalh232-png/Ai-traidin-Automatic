import os
import sys

from twisted.internet import reactor
from ctrader_open_api import Client, TcpProtocol, Protobuf, EndPoints
from ctrader_open_api.messages import OpenApiMessages_pb2 as OA

CLIENT_ID = os.getenv("CTRADER_CLIENT_ID")
CLIENT_SECRET = os.getenv("CTRADER_CLIENT_SECRET")
ACCESS_TOKEN = os.getenv("CTRADER_ACCESS_TOKEN")

client = None


def send(message):
    client.send(message)


def on_connected(_client):
    print("[CONNECTED] cTrader Demo")

    req = OA.ProtoOAApplicationAuthReq()
    req.clientId = CLIENT_ID
    req.clientSecret = CLIENT_SECRET

    send(req)


def on_message(_client, message):
    try:
        payload = Protobuf.extract(message)

        if isinstance(payload, OA.ProtoOAApplicationAuthRes):
            print("[OK] Application authorized")

            req = OA.ProtoOAGetAccountListByAccessTokenReq()
            req.accessToken = ACCESS_TOKEN

            send(req)

        elif isinstance(payload, OA.ProtoOAGetAccountListByAccessTokenRes):

            print("\n========== ACCOUNTS ==========")

            accounts = payload.ctidTraderAccount

            for account in accounts:
                print("Account ID:", account.ctidTraderAccountId)
                print("Live:", account.isLive)
                print("------------------------------")

            if not accounts:
                print("No authorized accounts found.")

            print("==============================")

            reactor.stop()

        elif isinstance(payload, OA.ProtoOAErrorRes):
            print("[CTRADER ERROR]", payload)
            reactor.stop()

    except Exception as error:
        print("[PROCESSING ERROR]", repr(error))
        reactor.stop()


def main():
    global client

    if not all([CLIENT_ID, CLIENT_SECRET, ACCESS_TOKEN]):
        raise ValueError("Missing cTrader GitHub Secrets")

    client = Client(
        EndPoints.PROTOBUF_DEMO_HOST,
        EndPoints.PROTOBUF_PORT,
        TcpProtocol
    )

    client.setConnectedCallback(on_connected)
    client.setMessageReceivedCallback(on_message)

    print("[STARTING] Connecting...")

    client.startService()
    reactor.run()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("[FATAL]", repr(error))
        sys.exit(1)
