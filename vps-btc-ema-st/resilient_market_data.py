"""Local-only shared public feed: separate upstream trades and quotes connections.
No credentials, order endpoints, private data or synthetic price events.
Slow/disconnected subscribers are closed, never silently skip trades.
"""
import asyncio,json,time,os
from runtime_safety import RequestBudget
from collections import Counter
from host_public_budget import configured_budget
from aiohttp import web,ClientSession,ClientTimeout,WSMsgType

HOST="https://api.india.delta.exchange"
WS="wss://public-socket.india.delta.exchange"
SYMBOLS=("BTCUSD","ETHUSD")
CHANNELS={
    "trades":[{"name":"trades","symbols":list(SYMBOLS)}],
    "quotes":[{"name":"mark_price","symbols":["MARK:"+s for s in SYMBOLS]},
              {"name":"ob_l1","symbols":list(SYMBOLS)},{"name":"ticker","symbols":list(SYMBOLS)}],
}
MAX_QUEUE=2048
MAX_CACHE=64

def allowed(path,params):
    if path in ["/v2/products/"+s for s in SYMBOLS]+["/v2/tickers/"+s for s in SYMBOLS]:
        return not params
    if path!="/v2/history/candles" or set(params)!={"symbol","resolution","start","end"}:return False
    try:
        return params["symbol"] in SYMBOLS and params["resolution"] in ("1m","15m","1h") and 0<int(params["start"])<int(params["end"]) and int(params["end"])-int(params["start"])<=4000000
    except (TypeError,ValueError):return False

def matches(msg,subscriptions):
    kind=msg.get("type");symbols=dict(subscriptions).get(kind,())
    if kind=="ticker":
        rows=[v for v in msg.get("d",[]) if v.get("s") in symbols]
        return dict(msg,d=rows) if rows else None
    return msg if msg.get("sy") in symbols else None

class Hub:
    def __init__(self):
        self.clients=set();self.health={k:dict(connected=False,last=0.,generation=0) for k in CHANNELS}
        self.last_by_symbol={};self.count=Counter();self.cache={};self.locks={};self.upstream=None
        self.host_budget=configured_budget()
        self.budget=RequestBudget(limit=20,period=1)
        self.concurrent=asyncio.Semaphore(4)
    async def upstream_loop(self,key):
        delay=1
        while True:
            watch=None
            try:
                async with self.upstream.ws_connect(WS,heartbeat=15,receive_timeout=12,max_msg_size=2**20) as ws:
                    await ws.send_json({"type":"subscribe","payload":{"channels":CHANNELS[key]}})
                    self.health[key].update(connected=True,last=0.,generation=self.health[key]["generation"]+1)
                    for c in CHANNELS[key]:
                        for symbol in c["symbols"]:self.last_by_symbol.pop(c["name"]+":"+symbol,None)
                    self.count["upstream_connections"]+=1
                    async def watchdog():
                        started=time.monotonic()
                        while not ws.closed:
                            await asyncio.sleep(1)
                            if time.monotonic()-started<15:continue
                            now=time.time()
                            if any(now-self.last_by_symbol.get(c["name"]+":"+symbol,0)>15 for c in CHANNELS[key] for symbol in c["symbols"]):
                                self.count["stale_channel_reconnects"]+=1
                                await ws.close();return
                    watch=asyncio.create_task(watchdog())
                    async for event in ws:
                        if event.type!=WSMsgType.TEXT:break
                        try:msg=json.loads(event.data)
                        except ValueError:continue
                        if not isinstance(msg,dict) or msg.get("type") not in {c["name"] for c in CHANNELS[key]}:continue
                        self.health[key]["last"]=time.time();delay=1
                        kind=msg["type"];self.count["messages_"+kind]+=1
                        symbols=[x.get("s") for x in msg.get("d",[])] if kind=="ticker" else [msg.get("sy")]
                        for symbol in symbols:self.last_by_symbol[kind+":"+str(symbol)]=time.time()
                        self.fanout(msg)
            except asyncio.CancelledError:raise
            except Exception as ex:self.count["upstream_errors_"+key]+=1
            finally:
                if watch:watch.cancel();await asyncio.gather(watch,return_exceptions=True)
                self.health[key]["connected"]=False
                for sub,q in tuple(self.clients):
                    if any(c["name"] in dict(sub) for c in CHANNELS[key]):
                        while not q.empty():q.get_nowait()
                        q.put_nowait(None);self.clients.discard((sub,q))
            await asyncio.sleep(delay);delay=min(delay*2,30)

    def fanout(self,msg):
        """A slow consumer must not delay or lose events for a healthy peer."""
        for sub,queue in tuple(self.clients):
            if (sub,queue) not in self.clients:continue
            out=matches(msg,sub)
            if out is None:continue
            try:queue.put_nowait(out)
            except asyncio.QueueFull:
                self.count["slow_consumer_disconnects"]+=1
                while not queue.empty():queue.get_nowait()
                queue.put_nowait(None);self.clients.discard((sub,queue))

    async def subscribe(self,request):
        ws=web.WebSocketResponse(heartbeat=15,max_msg_size=8192);await ws.prepare(request)
        client=None;reader=None
        try:
            msg=await asyncio.wait_for(ws.receive_json(),5)
            channels=msg["payload"]["channels"]
            supported={c["name"]:set(c["symbols"]) for group in CHANNELS.values() for c in group}
            sub={}
            if msg["type"]!="subscribe" or not channels:raise ValueError("subscription")
            for c in channels:
                if c["name"] not in supported or not set(c["symbols"])<=supported[c["name"]]:raise ValueError("unsupported subscription")
                sub[c["name"]]=frozenset(c["symbols"])
            required=[k for k,g in CHANNELS.items() if any(c["name"] in sub for c in g)]
            if not all(self.health[k]["connected"] for k in required):return ws
            q=asyncio.Queue(MAX_QUEUE);client=(tuple(sorted(sub.items())),q)
            # Store hashable subscription tuples; translate for routing.
            self.clients.add(client)
            self.count["local_subscriptions"]+=1
            async def receive_until_closed():
                async for incoming in ws:
                    # No additional subscriptions or other operations allowed.
                    if incoming.type==WSMsgType.TEXT:break
            reader=asyncio.create_task(receive_until_closed())
            while not ws.closed and not reader.done():
                get=asyncio.create_task(q.get())
                done,_=await asyncio.wait((get,reader),return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    get.cancel();await asyncio.gather(get,return_exceptions=True);break
                item=get.result()
                if item is None:break
                await asyncio.wait_for(ws.send_json(item),2)
        except (Exception,asyncio.CancelledError):pass
        finally:
            if client:self.clients.discard(client)
            if reader:reader.cancel();await asyncio.gather(reader,return_exceptions=True)
            await ws.close()
        return ws

    async def rest(self,request):
        path=request.path;params=dict(request.query)
        if request.method!="GET" or not allowed(path,params):raise web.HTTPForbidden()
        # Same completed boundary shared across concurrent 1H / 15M callers.
        # Keep original request bounds; never return other ranges or partials.
        k=(path,tuple(sorted(params.items())))
        ttl=300 if path.startswith("/v2/products/") else .5 if path.startswith("/v2/tickers/") else (60 if int(params["end"])<=int(time.time())//{"1m":60,"15m":900,"1h":3600}[params["resolution"]]*{"1m":60,"15m":900,"1h":3600}[params["resolution"]]-{"1m":60,"15m":900,"1h":3600}[params["resolution"]] else 2)
        self.count["rest_requests"]+=1
        if k not in self.locks and len(self.locks)>=MAX_CACHE:
            # Bound in-flight key count as well as cache memory.
            for key in list(self.locks):
                if not self.locks[key].locked():
                    self.locks.pop(key);self.cache.pop(key,None)
                    if len(self.locks)<MAX_CACHE:break
            if len(self.locks)>=MAX_CACHE:raise web.HTTPServiceUnavailable()
        lock=self.locks.setdefault(k,asyncio.Lock())
        async with lock:
            old=self.cache.get(k)
            if old and time.monotonic()-old[0]<=ttl:
                self.count["rest_hits"]+=1;return web.json_response(old[1])
            try:
                async with self.concurrent:
                    if not self.budget.admit() or (self.host_budget is not None and not self.host_budget.admit()):
                        self.count["rest_budget_rejected"]+=1
                        return web.Response(status=429,headers={"Retry-After":"1"})
                    self.count["rest_upstream_requests"]+=1
                    async with self.upstream.get(HOST+path,params=params,allow_redirects=False) as response:
                        if response.status!=200:return web.Response(status=response.status)
                        obj=await response.json()
                        if not isinstance(obj,dict) or obj.get("success") is not True:raise ValueError("invalid public result")
            except Exception:raise web.HTTPBadGateway()
            self.cache[k]=(time.monotonic(),obj)
            return web.json_response(obj)

    async def status(self,request):
        now=time.time()
        return web.json_response(dict(upstream=self.health,local_clients=len(self.clients),counts=dict(self.count),
            ages={k:round(now-v,3) for k,v in self.last_by_symbol.items()},cache_keys=len(self.cache),host_budget_enabled=self.host_budget is not None,request_budget_per_second=self.budget.limit,role="resilient"))

async def lifecycle(app):
    hub=app["hub"];hub.upstream=ClientSession(timeout=ClientTimeout(total=12,connect=4))
    tasks=[asyncio.create_task(hub.upstream_loop(k)) for k in CHANNELS]
    yield
    for t in tasks:t.cancel()
    await asyncio.gather(*tasks,return_exceptions=True);await hub.upstream.close()

def create_app():
    app=web.Application();hub=Hub();app["hub"]=hub
    app.cleanup_ctx.append(lifecycle)
    app.router.add_get("/health",hub.status);app.router.add_get("/ws",hub.subscribe)
    app.router.add_get("/v2/{tail:.*}",hub.rest)
    return app
if __name__=="__main__":web.run_app(create_app(),host="127.0.0.1",port=int(os.environ.get("DELTA_HUB_PORT","8771")),access_log=None)
