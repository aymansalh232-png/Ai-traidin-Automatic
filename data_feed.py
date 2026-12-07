import os
import time
from twisted.internet import defer, reactor
from twisted.internet.task import LoopingCall
from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoHeartbeatEvent
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq, ProtoOAApplicationAuthReq,
    ProtoOAGetAccountListByAccessTokenReq, ProtoOAGetTrendbarsReq,
    ProtoOASubscribeSpotsReq, ProtoOASymbolsListReq,
    ProtoOATraderReq, ProtoOANewOrderReq, ProtoOAReconcileReq,
    ProtoOASymbolByIdReq, ProtoOAClosePositionReq, ProtoOAAmendPositionSLTPReq
)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAOrderType, ProtoOATradeSide

import config
from market_engine import is_market_closed

FATAL_WORDS = ("AUTH", "TOKEN", "CREDENTIAL", "UNAUTHORIZED")

def log(message=""):
    print(message, flush=True)

class CTraderFeed:
    def __init__(self, engine, on_ready, on_tick, on_fatal):
        self.engine = engine
        self.on_ready = on_ready
        self.on_tick = on_tick
        self.on_fatal = on_fatal

        self.client_id = os.environ.get("CTRADER_CLIENT_ID", "").strip()
        self.client_secret = os.environ.get("CTRADER_CLIENT_SECRET", "").strip()
        self.access_token = os.environ.get("CTRADER_ACCESS_TOKEN", "").strip()

        self.client = None
        self.gen = 0
        self.account_id = None
        self.symbol_id = None
        
        self.balance = 0.0
        self.position = None  # سنحفظ تفاصيل الصفقة المفتوحة هنا
        self.last_manage_time = 0

        # إعدادات اللوت الافتراضية
        self.min_volume = 1
        self.step_volume = 1
        self.max_volume = 10000

        self.setup_done = False
        self.setup_started = time.time()
        self.wait_first_tick = False
        self.sub_time = 0.0
        self.last_tick = 0.0
        self.last_reconnect = 0.0
        self.bid = None
        self.ask = None
        self.stopped = False
        self.loops = []

    def start(self):
        if not (self.client_id and self.client_secret and self.access_token):
            self.on_fatal("cTrader secrets missing")
            return
        for fn, secs in ((self._heartbeat, config.HEARTBEAT_SECONDS), (self._watchdog, 15)):
            lc = LoopingCall(fn)
            lc.start(secs, now=False)
            self.loops.append(lc)
        self._connect()

    def stop(self):
        self.stopped = True
        for lc in self.loops:
            try:
                if lc.running: lc.stop()
            except Exception: pass
        self._stop_client()

    def _stop_client(self):
        old = self.client
        self.client = None
        if old is not None:
            try:
                d = old.stopService()
                if isinstance(d, defer.Deferred): d.addErrback(lambda f: None)
            except Exception: pass

    def _connect(self):
        if self.stopped: return
        self.gen += 1
        gen = self.gen
        self.setup_done = False
        self.wait_first_tick = False
        self.bid = self.ask = None
        self.position = None
        self._stop_client()

        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        client.setConnectedCallback(lambda c: self._on_connected(gen))
        client.setDisconnectedCallback(lambda c, reason: self._on_disconnected(gen, reason))
        client.setMessageReceivedCallback(lambda c, m: self._on_message(gen, m))
        self.client = client
        self.setup_started = time.time()

        log("CONNECTING TO CTRADER DEMO...")
        try:
            client.startService()
        except Exception:
            self._force_reconnect("startService failed")

    def _force_reconnect(self, reason):
        if self.stopped: return
        now = time.time()
        if now - self.last_reconnect < config.MIN_SECONDS_BETWEEN_RECONNECTS: return
        self.last_reconnect = now
        self.setup_done = False
        self.gen += 1
        log("RECONNECTING (%s)..." % reason)
        reactor.callLater(config.RECONNECT_DELAY_SECONDS, self._connect)

    def _on_connected(self, gen):
        if gen != self.gen: return
        self.setup_done = False
        self.setup_started = time.time()
        log("CONNECTED")
        req = ProtoOAApplicationAuthReq()
        req.clientId = self.client_id
        req.clientSecret = self.client_secret
        self._send(gen, req, "app auth", self._on_app_auth_ok)

    def _on_disconnected(self, gen, reason):
        if gen != self.gen: return
        log("DISCONNECTED: %s" % (reason,))
        self.setup_done = False
        self.setup_started = time.time()

    def _send(self, gen, request, what, on_ok, on_error=None):
        def handle_response(response):
            if gen != self.gen: return
            try: message = Protobuf.extract(response)
            except Exception: return self._force_reconnect("bad response")

            name = type(message).__name__
            if "Error" in name:
                code = getattr(message, "errorCode", "?")
                log("ERROR: %s during %s: code=%s" % (name, what, code))
                if on_error: on_error(code, "")
                elif any(w in str(code).upper() for w in FATAL_WORDS): self.on_fatal("auth error")
                else: self._force_reconnect("%s failed" % what)
                return
            try: on_ok(message)
            except Exception as e: 
                log("Processing error: %s" % e)
                self._force_reconnect("processing error")

        def handle_failure(failure):
            if gen != self.gen: return
            if on_error: on_error("TIMEOUT", what)
            else: self._force_reconnect("%s failed" % what)

        try:
            d = self.client.send(request)
            d.addTimeout(config.REQUEST_TIMEOUT_SECONDS, reactor)
            d.addCallbacks(handle_response, handle_failure)
        except Exception:
            self._force_reconnect("send failed")

    def _on_app_auth_ok(self, message):
        gen = self.gen
        log("APPLICATION AUTHORIZED")
        req = ProtoOAGetAccountListByAccessTokenReq()
        req.accessToken = self.access_token
        self._send(gen, req, "account list", self._on_account_list)

    def _on_account_list(self, message):
        gen = self.gen
        demo = [a for a in message.ctidTraderAccount if not a.isLive]
        if not demo:
            self.on_fatal("no DEMO account found")
            return
        self.account_id = demo[0].ctidTraderAccountId
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = self.account_id
        req.accessToken = self.access_token
        self._send(gen, req, "account auth", self._on_account_auth_ok)

    def _on_account_auth_ok(self, message):
        gen = self.gen
        log("ACCOUNT AUTHORIZED")
        
        req_trader = ProtoOATraderReq()
        req_trader.ctidTraderAccountId = self.account_id
        self._send(gen, req_trader, "trader info", self._on_trader_info)
        
        req_sym = ProtoOASymbolsListReq()
        req_sym.ctidTraderAccountId = self.account_id
        self._send(gen, req_sym, "symbols list", self._on_symbols, on_error=lambda c, d: self.on_fatal("symbols failed"))

    def _on_trader_info(self, message):
        self.balance = message.trader.balance / 100.0
        log("ACCOUNT BALANCE: $%.2f" % self.balance)
        
        # قراءة الصفقات المفتوحة عند إعادة التشغيل
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = self.account_id
        self._send(self.gen, req, "reconcile", self._on_reconcile)

    def _on_reconcile(self, message):
        self.position = None
        if len(message.position) > 0:
            pos = message.position[0]
            self.position = {
                "id": pos.positionId,
                "entry": pos.tradeData.entryPrice,
                "volume": pos.tradeData.volume,
                "side": pos.tradeData.tradeSide, # 1=BUY, 2=SELL
                "sl": pos.stopLoss,
                "tp": pos.takeProfit,
                "open_time": pos.tradeData.openTimestamp
            }
            log("FOUND OPEN POSITION: ID=%s, Entry=%.2f, SL=%.2f, TP=%.2f, OpenTime=%d" % (
                self.position["id"], self.position["entry"], self.position["sl"], self.position["tp"], self.position["open_time"]))
        else:
            log("OPEN POSITIONS: 0")

    def _on_symbols(self, message):
        wanted = config.SYMBOL_NAME.upper().replace("/", "")
        found = None
        for s in message.symbol:
            norm = s.symbolName.upper().replace("/", "")
            if norm == wanted:
                found = s.symbolId
                log("SYMBOL FOUND: %s" % s.symbolName)
                break
        if not found:
            for s in message.symbol:
                if "XAU" in s.symbolName.upper():
                    found = s.symbolId
                    log("FUZZY MATCH FOUND: %s" % s.symbolName)
                    break
        
        if not found:
            self.on_fatal("Symbol XAUUSD not found")
            return
            
        self.symbol_id = found
        
        req = ProtoOASymbolByIdReq()
        req.ctidTraderAccountId = self.account_id
        req.symbolId.append(self.symbol_id)
        self._send(self.gen, req, "symbol details", self._on_symbol_details)

    def _on_symbol_details(self, message):
        if len(message.symbol) > 0:
            s = message.symbol[0]
            self.min_volume = s.minVolume
            self.step_volume = s.stepVolume
            self.max_volume = s.maxVolume
            log("SYMBOL SPECS: minVol=%d, stepVol=%d, maxVol=%d" % (self.min_volume, self.step_volume, self.max_volume))
        
        if not self.setup_done:
            self._start_history()

    def _start_history(self):
        log("REQUESTING HISTORICAL DATA...")
        self._history_step(self.gen, 0)

    def _history_step(self, gen, idx):
        if gen != self.gen: return
        if idx >= len(config.TIMEFRAMES):
            self._subscribe(gen)
            return
        tf = config.TIMEFRAMES[idx]
        self._fetch_tf(gen, tf, 0, lambda: self._history_step(gen, idx + 1))

    def _fetch_tf(self, gen, tf, attempt, done):
        if gen != self.gen: return
        hours_list = config.HISTORY_LOOKBACK_HOURS[tf]
        hours = hours_list[min(attempt, len(hours_list) - 1)]
        last_attempt = attempt >= len(hours_list) - 1

        to_ms = int(time.time() * 1000)
        from_ms = to_ms - int(hours * 3600 * 1000)
        
        req = ProtoOAGetTrendbarsReq()
        req.ctidTraderAccountId = self.account_id
        req.symbolId = self.symbol_id
        req.period = config.TF_PERIOD[tf]
        req.fromTimestamp = from_ms
        req.toTimestamp = to_ms

        def ok(message):
            bars = self._convert_bars(message)
            if len(bars) >= config.HISTORY_MIN_CANDLES or last_attempt:
                if bars: self.engine.set_history(tf, bars)
                log("%s READY (%d candles)" % (tf, len(bars)))
                done()
            else:
                self._fetch_tf(gen, tf, attempt + 1, done)

        self._send(gen, req, "%s history" % tf, ok, on_error=lambda c, d: done())

    def _convert_bars(self, message):
        s = config.PRICE_SCALE
        bars = []
        for tb in message.trendbar:
            low = tb.low
            o = low + getattr(tb, "deltaOpen", 0)
            h = low + getattr(tb, "deltaHigh", 0)
            c = low + getattr(tb, "deltaClose", 0)
            bars.append({"t": tb.utcTimestampInMinutes * 60, "o": o / s, "h": h / s, "l": low / s, "c": c / s})
        bars.sort(key=lambda b: b["t"])
        return bars

    def _subscribe(self, gen):
        log("SUBSCRIBING TO %s..." % config.SYMBOL_LABEL)
        req = ProtoOASubscribeSpotsReq()
        req.ctidTraderAccountId = self.account_id
        req.symbolId.append(self.symbol_id)
        self._send(gen, req, "spot subscription", self._on_subscribed)

    def _on_subscribed(self, message):
        log("SUBSCRIBED")
        self.setup_done = True
        self.sub_time = time.time()
        self.wait_first_tick = True

    def _on_message(self, gen, message):
        if gen != self.gen: return
        try: msg = Protobuf.extract(message)
        except Exception: return
        name = type(msg).__name__
        if name == "ProtoOASpotEvent": self._on_spot(msg)
        elif name == "ProtoOAExecutionEvent": self._on_execution(msg)
        elif name in ("ProtoOAAccountDisconnectEvent", "ProtoOAClientDisconnectEvent"):
            self._force_reconnect(name)

    def _on_spot(self, msg):
        if msg.symbolId != self.symbol_id: return
        s = config.PRICE_SCALE
        if msg.HasField("bid"): self.bid = msg.bid / s
        if msg.HasField("ask"): self.ask = msg.ask / s
        if self.bid is None or self.ask is None: return
        if not (self.bid > 0 and self.ask > 0 and self.ask >= self.bid and (self.ask - self.bid) < config.MAX_VALID_SPREAD):
            return

        now = time.time()
        self.last_tick = now
        if self.wait_first_tick:
            self.wait_first_tick = False
            log("LIVE PRICE: Bid=%.2f Ask=%.2f Spread=%.2f" % (self.bid, self.ask, (self.ask - self.bid)))
            self.on_ready()
        
        self.on_tick(self.bid, self.ask, now)
        
        # إدارة الصفقة المفتوحة (يتم استدعاؤها كل 5 ثوانٍ لتجنب إرهاق السيرفر)
        if self.position and (now - self.last_manage_time > 5):
            self.last_manage_time = now
            self._manage_position()

    def _on_execution(self, msg):
        if msg.executionType == 2: # ORDER_FILLED
            log(">>> TRADE OPENED: volume=%s @ %.2f" % (msg.order.volume, msg.order.executionPrice))
            # جلب بيانات الصفقة الجديدة فوراً
            req = ProtoOAReconcileReq()
            req.ctidTraderAccountId = self.account_id
            self._send(self.gen, req, "reconcile", self._on_reconcile)
        elif msg.executionType == 3: # ORDER_REJECTED
            log(">>> TRADE REJECTED: %s" % msg.errorCode)
        elif msg.executionType == 5: # POSITION_CLOSED
            log(">>> TRADE CLOSED")
            self.position = None

    def _manage_position(self):
        """إدارة الصفقة: مراقبة الوقت (18 ساعة) ونقل الوقف (Breakeven)"""
        pos = self.position
        if not pos: return

        now_ms = int(time.time() * 1000)
        hours_open = (now_ms - pos["open_time"]) / (1000 * 3600)

        # 1. مراقبة الوقت (إذا مرت 18 ساعة، أغلق الصفقة)
        if hours_open >= 18:
            log(">>> TIMEOUT: Position open for %.1f hours. Closing..." % hours_open)
            self._close_position(pos["id"], pos["volume"])
            return

        # 2. مراقبة الهدف الأول (TP1) ونقل الوقف
        # نستنتج مسافة الخطر R من خلال الهدف الثاني (TP2 = Entry + 4R)
        if pos["tp"] > 0 and pos["entry"] > 0:
            risk = abs(pos["tp"] - pos["entry"]) / 4.0
            if risk <= 0: return
            
            if pos["side"] == 1: # BUY
                tp1 = pos["entry"] + (risk * 2)
                # إذا وصل السعر للهدف الأول ولم يتم نقل الوقف بعد
                if self.bid >= tp1 and abs(pos["sl"] - pos["entry"]) > 0.1:
                    log(">>> TP1 HIT (BUY): Partial closing 50%% and moving SL to Breakeven")
                    self._close_position(pos["id"], pos["volume"] // 2)
                    self._amend_sl(pos["id"], pos["entry"], pos["tp"])
                    
            elif pos["side"] == 2: # SELL
                tp1 = pos["entry"] - (risk * 2)
                if self.ask <= tp1 and abs(pos["sl"] - pos["entry"]) > 0.1:
                    log(">>> TP1 HIT (SELL): Partial closing 50%% and moving SL to Breakeven")
                    self._close_position(pos["id"], pos["volume"] // 2)
                    self._amend_sl(pos["id"], pos["entry"], pos["tp"])

    def _close_position(self, position_id, volume):
        if volume <= 0: return
        req = ProtoOAClosePositionReq()
        req.ctidTraderAccountId = self.account_id
        req.positionId = position_id
        req.volume = volume
        self._send(self.gen, req, "close position", lambda m: log("Position closed successfully"))

    def _amend_sl(self, position_id, new_sl, current_tp):
        req = ProtoOAAmendPositionSLTPReq()
        req.ctidTraderAccountId = self.account_id
        req.positionId = position_id
        req.stopLoss = new_sl
        req.takeProfit = current_tp
        self._send(self.gen, req, "amend sl", lambda m: log("SL moved to Breakeven successfully"))

    def send_market_order(self, signal_data):
        if self.position is not None:
            log("Trade blocked: Position already open")
            return

        if self.balance <= 0:
            log("Trade blocked: Balance not loaded yet")
            return

        risk_usd = self.balance * (config.RISK_PERCENT / 100.0)
        sl_dist = abs(signal_data["entry"] - signal_data["sl"])
        if sl_dist <= 0: return

        lots = risk_usd / (sl_dist * 100.0)
        volume = int(round(lots * 100)) 

        if volume < self.min_volume:
            log("WARNING: Calculated volume %d is below broker minimum %d. Using minimum." % (volume, self.min_volume))
            volume = self.min_volume
            
        if self.step_volume > 1:
            volume = (volume // self.step_volume) * self.step_volume
            
        if volume > self.max_volume:
            volume = self.max_volume

        log("CALCULATED VOLUME: %d (%.2f lots) for risk $%.2f" % (volume, volume/100.0, risk_usd))

        req = ProtoOANewOrderReq()
        req.ctidTraderAccountId = self.account_id
        req.symbolId = self.symbol_id
        req.orderType = ProtoOAOrderType.MARKET
        req.tradeSide = ProtoOATradeSide.BUY if signal_data["signal"] == "BUY" else ProtoOATradeSide.SELL
        req.volume = volume
        
        # هام جداً: نضع الوقف ونضع الهدف الثاني (TP2) في السيرفر.
        # البوت سيتولى إغلاق النصف الأول ونقل الوقف بنفسه.
        req.stopLoss = signal_data["sl"]
        req.takeProfit = signal_data["tp2"]
        
        log("SENDING MARKET ORDER: %s %d (Server TP set to TP2)" % (signal_data["signal"], volume))
        self._send(self.gen, req, "new order", lambda m: log("Order sent successfully"))

    def _heartbeat(self):
        if self.stopped or not self.setup_done or self.client is None: return
        try:
            d = self.client.send(ProtoHeartbeatEvent())
            if isinstance(d, defer.Deferred): d.addErrback(lambda f: None)
        except Exception: pass

    def _watchdog(self):
        if self.stopped or self.client is None: return
        now = time.time()
        if not self.setup_done:
            if now - self.setup_started > config.SETUP_TIMEOUT_SECONDS:
                self._force_reconnect("setup timeout")
            return
        if is_market_closed(now): return
        age = now - max(self.last_tick, self.sub_time)
        if age > config.STALL_RECONNECT_SECONDS:
            self._force_reconnect("feed stalled")
