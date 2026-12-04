"""Loopback-only shared Delta public L2 relay. No private API or orders.
One upstream subscription, verified sequence/CRC; explicit disconnect on gaps.
Never route around HTTP 403/429; wait before retrying the same official endpoint.
"""
import asyncio,json,time
from shared_recovery_quotes import RecoveryQuotes,fetch_ticker
from aiohttp import web,ClientSession,ClientTimeout,WSMsgType,WSServerHandshakeError
from optimized_oi_book import DeltaBook,BadBook
WS="wss://public-socket.india.delta.exchange"
SYMBOLS=("BTCUSD","ETHUSD")
INDEX={"BTCUSD":".DEXBTUSD","ETHUSD":".DEETHUSD"}
CHANNELS=[dict(name=k,symbols=list(SYMBOLS)) for k in ("ob_updates","trades","funding_rate")]+[dict(name="spot_price",symbols=list(INDEX.values()))]
MAX_QUEUE=1024
MAX_AGE=2.
def snapshot(book,ts=None):
    if book.seq is None:raise BadBook("uninitialized snapshot")
    return dict(type="ob_updates",sy=book.symbol,action="snapshot",seq=book.seq,
                a=[[p,q] for p,q in book.asks.items()],b=[[p,q] for p,q in book.bids.items()],cs=book.checksum(),ts=ts)
class Relay:
    def __init__(self):
        self.books={s:DeltaBook(s) for s in SYMBOLS};self.last={}
        self.book_ts={};self.clients=set();self.connected_symbols=set();self.errors={};self.generation=0;self.gaps=0
        self.symbol_gaps={s:0 for s in SYMBOLS};self.symbol_generation={s:0 for s in SYMBOLS}
    @property
    def connected(self):return all(s in self.connected_symbols for s in SYMBOLS)
    @property
    def error(self):return next(iter(self.errors.values()),None)
    def disconnect(self,client):
        _,q=client
        self.clients.discard(client)
        while not q.empty():q.get_nowait()
        q.put_nowait(None)
    def reset_symbol(self,symbol):
        self.connected_symbols.discard(symbol);self.books[symbol]=DeltaBook(symbol);self.book_ts.pop(symbol,None)
        for key in tuple(self.last):
            if key[0]==symbol:self.last.pop(key,None)
        for c in tuple(self.clients):
            if c[0]==symbol:self.disconnect(c)
    def reset(self):
        for symbol in SYMBOLS:self.reset_symbol(symbol)
    def accept(self,m,now):
        kind=m.get("type");sym=m.get("sy")
        if kind=="spot_price":
            sym=next((s for s,idx in INDEX.items() if idx==sym),None)
        if sym not in SYMBOLS or kind not in ("ob_updates","trades","funding_rate","spot_price"):return
        if kind=="ob_updates":
            book=self.books[sym]
            if m.get("action")=="snapshot" and book.seq is not None:
                for c in tuple(self.clients):
                    if c[0]==sym:self.disconnect(c)
            book.update(m);self.book_ts[sym]=m.get("ts")
        self.last[(sym,kind)]=now
        for c in tuple(self.clients):
            s,q=c
            if s!=sym:continue
            try:q.put_nowait((now,m))
            except asyncio.QueueFull:self.disconnect(c)
    def attach(self,symbol,now):
        if symbol not in self.connected_symbols or now-self.last.get((symbol,"ob_updates"),0)>MAX_AGE:raise BadBook("book not fresh")
        q=asyncio.Queue(MAX_QUEUE);c=(symbol,q)
        q.put_nowait((self.last[(symbol,"ob_updates")],snapshot(self.books[symbol],self.book_ts.get(symbol))))
        self.clients.add(c);return c
    def status(self,now):
        return dict(connected=self.connected,error=self.error,generation=self.generation,gaps=self.gaps,clients=len(self.clients),
            symbols={s:dict(connected=s in self.connected_symbols,error=self.errors.get(s),generation=self.symbol_generation[s],gaps=self.symbol_gaps[s],book_verified=s in self.connected_symbols and self.books[s].seq is not None and now-self.last.get((s,"ob_updates"),0)<=MAX_AGE,
                ages={k:round(now-self.last[(s,k)],3) if (s,k) in self.last else None for k in ("ob_updates","trades","funding_rate","spot_price")}) for s in SYMBOLS})
    async def upstream(self,session,symbol):
        """Independent failure domain and backoff per asset; one public L2 connection per asset."""
        delay=1.
        channels=[dict(name=k,symbols=[symbol]) for k in ("ob_updates","trades","funding_rate")]+[dict(name="spot_price",symbols=[INDEX[symbol]])]
        while True:
            cancelled=False
            try:
                async with session.ws_connect(WS,heartbeat=15,receive_timeout=12,max_msg_size=2**20) as ws:
                    await ws.send_json({"type":"subscribe","payload":{"channels":channels}})
                    await ws.send_json({"type":"enable_heartbeat"})
                    self.connected_symbols.add(symbol);self.errors.pop(symbol,None);self.generation+=1;self.symbol_generation[symbol]+=1
                    started=time.monotonic()
                    while True:
                        try:event=await asyncio.wait_for(ws.receive(),1)
                        except asyncio.TimeoutError:event=None
                        now=time.monotonic()
                        if event is not None:
                            if event.type!=WSMsgType.TEXT:raise BadBook("upstream_closed")
                            msg=json.loads(event.data)
                            if isinstance(msg,dict):
                                sy=msg.get("sy")
                                if sy in (symbol,INDEX[symbol]):self.accept(msg,now)
                        if now-started>10 and now-self.last.get((symbol,"ob_updates"),0)>5:
                            raise BadBook("upstream_book_silence")
                        if self.books[symbol].seq is not None:delay=1.
            except asyncio.CancelledError:
                cancelled=True;raise
            except WSServerHandshakeError as exc:
                self.errors[symbol]="HTTP_"+str(exc.status)
                if exc.status in (403,429):delay=max(delay,120.)
            except Exception as exc:
                self.errors[symbol]=type(exc).__name__+(":"+str(exc)[:100] if isinstance(exc,BadBook) else "")
            finally:
                if not cancelled:self.gaps+=1;self.symbol_gaps[symbol]+=1
                self.reset_symbol(symbol)
            await asyncio.sleep(delay);delay=min(300.,delay*2)
    async def subscribe(self,request):
        ws=web.WebSocketResponse(heartbeat=15,max_msg_size=8192);await ws.prepare(request)
        client=None;reader=None
        try:
            m=await asyncio.wait_for(ws.receive_json(),5)
            channels=m["payload"]["channels"]
            sub={c["name"]:c["symbols"] for c in channels}
            sym=sub["ob_updates"][0]
            if m["type"]!="subscribe" or len(channels)!=4 or sub!={"ob_updates":[sym],"trades":[sym],"funding_rate":[sym],"spot_price":[INDEX[sym]]}:raise ValueError("unsupported subscription")
            client=self.attach(sym,time.monotonic())
            async def read():
                async for msg in ws:
                    if msg.type!=WSMsgType.TEXT:break
                    if json.loads(msg.data)!={"type":"enable_heartbeat"}:break
            reader=asyncio.create_task(read())
            q=client[1]
            while not ws.closed and not reader.done():
                task=asyncio.create_task(q.get())
                done,_=await asyncio.wait((task,reader),return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    task.cancel();await asyncio.gather(task,return_exceptions=True);break
                item=task.result()
                if item is None:break
                at,msg=item
                if time.monotonic()-at>MAX_AGE:break
                await asyncio.wait_for(ws.send_json(msg),1)
        except (ValueError,KeyError,IndexError,BadBook,asyncio.TimeoutError,OSError):pass
        finally:
            if client:self.clients.discard(client)
            if reader:reader.cancel();await asyncio.gather(reader,return_exceptions=True)
            await ws.close()
        return ws
def create_app():
    app=web.Application();relay=Relay()
    async def lifecycle(app):
        async with ClientSession(timeout=ClientTimeout(total=15,connect=8)) as session:
            app['recovery_quotes']=RecoveryQuotes(lambda s:fetch_ticker(session,s))
            tasks=[asyncio.create_task(relay.upstream(session,s)) for s in SYMBOLS]
            try:yield
            finally:
                for task in tasks:task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
                await app['recovery_quotes'].close()
    async def health(request):return web.json_response(relay.status(time.monotonic()))
    async def risk_quote(request):
        symbol=request.match_info["symbol"]
        if symbol not in ("BTCUSD","ETHUSD","XAUTUSD"):raise web.HTTPNotFound()
        # REST is only on explicit demand; do not poll when verified L2 is fresh.
        if symbol in SYMBOLS and relay.status(time.monotonic())["symbols"][symbol]["book_verified"]:
            return web.json_response(dict(source="primary_l2",rest_needed=False),status=409)
        q=await request.app["recovery_quotes"].quote(symbol)
        if q is None:return web.json_response(dict(error="no_fresh_executable_quote"),status=503)
        return web.json_response(q,headers={"Cache-Control":"no-store"})
    app.cleanup_ctx.append(lifecycle);app.router.add_get("/health",health);app.router.add_get("/ws",relay.subscribe);app.router.add_get("/risk-quote/{symbol}",risk_quote)
    return app
if __name__=="__main__":web.run_app(create_app(),host="127.0.0.1",port=8776,access_log=None)
