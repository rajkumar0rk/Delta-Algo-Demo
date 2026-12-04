"""Loopback-only shared Delta public L2 relay. No private API or orders.
One upstream subscription, verified sequence/CRC; explicit disconnect on gaps.
Never route around HTTP 403/429; wait before retrying the same official endpoint.
"""
import asyncio,json,time
from aiohttp import web,ClientSession,ClientTimeout,WSMsgType,WSServerHandshakeError
from oi_book import BadBook
from optimized_oi_book import IndexedBook, BadBook as IndexedBadBook

class DeltaBook(IndexedBook):
    def update(self, message):
        try:return super().update(message)
        except IndexedBadBook as exc:raise BadBook(str(exc)) from exc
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
        self.book_ts={};self.clients=set();self.connected=False;self.error=None;self.generation=0;self.gaps=0
    def disconnect(self,client):
        _,q=client
        self.clients.discard(client)
        while not q.empty():q.get_nowait()
        q.put_nowait(None)
    def reset(self):
        self.connected=False;self.books={s:DeltaBook(s) for s in SYMBOLS};self.last={};self.book_ts={}
        for c in tuple(self.clients):self.disconnect(c)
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
        if not self.connected or symbol not in SYMBOLS or now-self.last.get((symbol,"ob_updates"),0)>MAX_AGE:raise BadBook("book not fresh")
        q=asyncio.Queue(MAX_QUEUE);c=(symbol,q)
        q.put_nowait((self.last[(symbol,"ob_updates")],snapshot(self.books[symbol],self.book_ts.get(symbol))))
        self.clients.add(c);return c
    def status(self,now):
        return dict(connected=self.connected,error=self.error,generation=self.generation,gaps=self.gaps,clients=len(self.clients),
            symbols={s:dict(book_verified=self.books[s].seq is not None and now-self.last.get((s,"ob_updates"),0)<=MAX_AGE,
                ages={k:round(now-self.last[(s,k)],3) if (s,k) in self.last else None for k in ("ob_updates","trades","funding_rate","spot_price")}) for s in SYMBOLS})
    async def upstream(self,session):
        delay=1.
        while True:
            try:
                async with session.ws_connect(WS,heartbeat=15,receive_timeout=12,max_msg_size=2**20) as ws:
                    await ws.send_json({"type":"subscribe","payload":{"channels":CHANNELS}})
                    await ws.send_json({"type":"enable_heartbeat"})
                    self.connected=True;self.error=None;self.generation+=1
                    started=time.monotonic()
                    while True:
                        try:event=await asyncio.wait_for(ws.receive(),1)
                        except asyncio.TimeoutError:event=None
                        now=time.monotonic()
                        if event is not None:
                            if event.type!=WSMsgType.TEXT:raise BadBook("upstream_closed")
                            msg=json.loads(event.data)
                            if isinstance(msg,dict):self.accept(msg,now)
                        if now-started>10 and any(now-self.last.get((s,"ob_updates"),0)>5 for s in SYMBOLS):
                            raise BadBook("upstream_book_silence")
                        if all(self.books[s].seq is not None for s in SYMBOLS):delay=1.
            except asyncio.CancelledError:raise
            except WSServerHandshakeError as exc:
                self.error="HTTP_"+str(exc.status)
                if exc.status in (403,429):delay=max(delay,120.)
            except Exception as exc:self.error=type(exc).__name__+(":"+str(exc)[:100] if isinstance(exc,BadBook) else "")
            finally:self.gaps+=1;self.reset()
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
                try:
                    async for msg in ws:
                        if msg.type!=WSMsgType.TEXT:break
                        if json.loads(msg.data)!={"type":"enable_heartbeat"}:break
                finally:
                    self.disconnect(client)
            reader=asyncio.create_task(read())
            q=client[1]
            while not ws.closed and not reader.done():
                item=await q.get()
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
            task=asyncio.create_task(relay.upstream(session))
            yield
            task.cancel();await asyncio.gather(task,return_exceptions=True)
    async def health(request):return web.json_response(relay.status(time.monotonic()))
    app.cleanup_ctx.append(lifecycle);app.router.add_get("/health",health);app.router.add_get("/ws",relay.subscribe)
    return app
if __name__=="__main__":web.run_app(create_app(),host="127.0.0.1",port=8776,access_log=None)
