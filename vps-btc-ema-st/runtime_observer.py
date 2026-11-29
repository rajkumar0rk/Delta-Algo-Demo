"""Read-only local operational dashboard and candle/indicator shadow worker.
No order submission, no exchange secrets, no risk-control writes.
"""
import asyncio,json,time,shutil,os
from dataclasses import asdict
from pathlib import Path
from aiohttp import web,ClientSession,ClientTimeout,WSMsgType
from rsi_version_c_runner import candle_rows,TradeReorder
from shared_indicator_engine import SharedIndicators
from public_market import PublicMarket
from resilient_public_client import PublicSession

def resources():
    mem={}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key,value=line.split(":",1)
            if key in ("MemTotal","MemAvailable","SwapTotal","SwapFree"):mem[key]=int(value.split()[0])*1024
    except (OSError,ValueError):pass
    disk=shutil.disk_usage(Path.home())
    return dict(memory_bytes=mem,load_average=os.getloadavg(),disk_free_bytes=disk.free)

def portfolio(data):
    paper=[x for x in data.get("lanes",[]) if x.get("paper")]
    exchange=[x for x in data.get("lanes",[]) if x.get("order_writes")]
    incomplete=[x["id"] for x in paper if x.get("paper_equity_bid_usd") is None or x.get("state")!="healthy"]
    total=sum(x.get("paper_equity_bid_usd") or 0 for x in paper) if not incomplete else None
    return dict(paper_lanes=len(paper),paper_equity_usd=total,
                paper_open_positions=sum(bool(x.get("position")) for x in paper),
                exchange_open_journal_positions=sum(bool(x.get("position")) for x in exchange),
                unhealthy=[x["id"] for x in data.get("lanes",[]) if x.get("state")!="healthy"],
                incomplete_equity_lanes=incomplete,
                exchange_equity_usd=None,exchange_ownership_verified=False,
                note="Independent hypothetical paper wallets; exchange portfolio not aggregated or certified.",
                enforcement="alert_only")

def warmup(asset,cutoff):
    c=PublicMarket();c.session.close();c.session=PublicSession()
    try:
        h15=candle_rows(c,cutoff,"15m",900,256,asset+"USD")
        h60=[];end=cutoff//3600*3600
        for k in (3,2,1,0):h60.extend(candle_rows(c,end-k*256*3600,"1h",3600,256,asset+"USD"))
        count=(cutoff%3600)//60
        partial=candle_rows(c,cutoff,"1m",60,count,asset+"USD") if count else []
        return SharedIndicators(asset,h15,h60,partial,cutoff=cutoff)
    finally:c.session.close()

class Observer:
    def __init__(self):
        self.assets={a:dict(status="warming") for a in ("BTC","ETH")}
        self.risk={};self.metrics={};self.session=None
    async def observe(self,asset):
        from public_market import _timestamp
        while True:
            self.assets[asset]=dict(status="warming")
            try:
                async with self.session.ws_connect("ws://127.0.0.1:8771/ws",heartbeat=15) as ws:
                    await ws.send_json({"type":"subscribe","payload":{"channels":[{"name":"trades","symbols":[asset+"USD"]}]}})
                    first=None;cutoff=None;task=None;pipeline=None;backlog=[];order=TradeReorder()
                    while True:
                        try:msg=await ws.receive(timeout=.25)
                        except asyncio.TimeoutError:msg=None
                        now=time.time()
                        if msg is not None:
                            if msg.type!=WSMsgType.TEXT:raise RuntimeError("stream ended")
                            obj=json.loads(msg.data)
                            if obj.get("type")=="trades" and obj.get("sy")==asset+"USD":
                                at=_timestamp(obj["t"]);price=float(obj["p"])
                                status=order.push(price,at,now)
                                if status in ("late","overflow"):raise RuntimeError("shadow continuity lost")
                        if task and task.done():
                            pipeline=task.result();task=None
                            for p,t in backlog:pipeline.trade(p,t)
                            backlog=[]
                        for price,at in order.ready(now):
                            minute=int(at//60)*60
                            if first is None:first=minute
                            if cutoff is None and minute>first:
                                cutoff=minute;task=asyncio.create_task(asyncio.to_thread(warmup,asset,cutoff))
                            if cutoff is None:continue
                            if pipeline:
                                pipeline.trade(price,at)
                                if not pipeline.valid:raise RuntimeError("shadow candle gap")
                                if pipeline.snapshot:self.assets[asset]=dict(status="shadow_ready",snapshot=pipeline.snapshot,received_at=now)
                            else:
                                backlog.append((price,at))
                                if len(backlog)>16000:raise RuntimeError("warmup backlog overflow")
                        if order.latest_received and now-order.latest_received>10:raise RuntimeError("shadow stale")
            except asyncio.CancelledError:raise
            except Exception as exc:
                self.assets[asset]=dict(status="degraded",error=type(exc).__name__)
                if 'task' in locals() and task:task.cancel()
                await asyncio.sleep(2)
    async def sample(self):
        while True:
            try:
                async with self.session.get("http://127.0.0.1:8765/api/dashboard") as response:
                    response.raise_for_status();self.risk=portfolio(await response.json())
                hubs={}
                for port in (8770,8771):
                    try:
                        async with self.session.get(f"http://127.0.0.1:{port}/health") as response:
                            response.raise_for_status();hubs[str(port)]=await response.json()
                    except Exception:hubs[str(port)]={"connected":False}
                self.metrics=dict(at=time.time(),resources=resources(),hubs=hubs)
            except asyncio.CancelledError:raise
            except Exception as exc:self.metrics=dict(at=time.time(),error=type(exc).__name__)
            await asyncio.sleep(15)
    async def report(self,request):return web.json_response(dict(metrics=self.metrics,risk=self.risk,indicators=self.assets))

async def lifecycle(app):
    o=app["observer"];o.session=ClientSession(timeout=ClientTimeout(total=8))
    tasks=[asyncio.create_task(o.sample())]+[asyncio.create_task(o.observe(a)) for a in ("BTC","ETH")]
    yield
    for t in tasks:t.cancel()
    await asyncio.gather(*tasks,return_exceptions=True);await o.session.close()
def create_app():
    app=web.Application();o=Observer();app["observer"]=o;app.cleanup_ctx.append(lifecycle);app.router.add_get("/health",o.report);return app
if __name__=="__main__":web.run_app(create_app(),host="127.0.0.1",port=8772,access_log=None)
