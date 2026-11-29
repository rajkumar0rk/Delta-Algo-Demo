"""Actual localhost sockets, actual Hub code, synthetic upstream only."""
import asyncio,json,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from aiohttp import web,ClientSession,WSMsgType
from aiohttp.test_utils import TestServer
import resilient_market_data as hub

async def wait_for(fn,seconds=5):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        if fn():return
        await asyncio.sleep(.025)
    raise AssertionError("condition timeout")

def test_primary_disconnect_backup_and_restart():
    async def run():
        sockets={"primary":set(),"backup":set()}
        enabled={"primary":True,"backup":True}
        generation=[0]
        async def upstream(request):
            name=request.app["name"]
            if not enabled[name]:return web.Response(status=503)
            ws=web.WebSocketResponse();await ws.prepare(request);sockets[name].add(ws)
            try:
                sub=await ws.receive_json()
                while not ws.closed and enabled[name]:
                    for c in sub["payload"]["channels"]:
                        if c["name"]=="ticker":
                            await ws.send_json(dict(type="ticker",d=[dict(s=s) for s in c["symbols"]],ts=time.time()))
                        else:
                            for s in c["symbols"]:
                                await ws.send_json(dict(type=c["name"],sy=s,p=str(60000+generation[0]),t=time.time(),ts=time.time()))
                    await asyncio.sleep(.03)
            except (ConnectionError,RuntimeError,asyncio.CancelledError):pass
            finally:
                sockets[name].discard(ws)
                await ws.close()
            return ws
        class LocalSession:
            def __init__(self,session,url):self.session=session;self.url=url
            def ws_connect(self,_url,**kw):return self.session.ws_connect(self.url,**kw)
            async def close(self):await self.session.close()
        async def make_hub(url):
            app=hub.create_app();app.cleanup_ctx.clear()
            async def life(app):
                h=app["hub"];h.upstream=LocalSession(ClientSession(),url)
                jobs=[asyncio.create_task(h.upstream_loop(k)) for k in hub.CHANNELS]
                yield
                for j in jobs:j.cancel()
                await asyncio.gather(*jobs,return_exceptions=True);await h.upstream.close()
            app.cleanup_ctx.append(life)
            server=TestServer(app);await server.start_server()
            await wait_for(lambda:all(v["connected"] for v in app["hub"].health.values()))
            return server,app["hub"]
        async def sub(client,server,kind,sy):
            ws=await client.ws_connect(server.make_url("/ws"))
            await ws.send_json(dict(type="subscribe",payload=dict(channels=[dict(name=kind,symbols=[sy])])))
            return ws
        async def read(ws):
            msg=await ws.receive(timeout=4);assert msg.type==WSMsgType.TEXT
            return json.loads(msg.data)
        async def closed(ws):
            for _ in range(100):
                msg=await ws.receive(timeout=4)
                if msg.type in (WSMsgType.CLOSE,WSMsgType.CLOSED,WSMsgType.CLOSING,WSMsgType.ERROR):return
            raise AssertionError("subscriber not disconnected")
        a1=web.Application();a1["name"]="primary";a1.router.add_get("/ws",upstream)
        a2=web.Application();a2["name"]="backup";a2.router.add_get("/ws",upstream)
        async with TestServer(a1) as u1,TestServer(a2) as u2,ClientSession() as client:
            p,h1=await make_hub(u1.make_url("/ws"));b,h2=await make_hub(u2.make_url("/ws"))
            try:
                t=await sub(client,p,"trades","BTCUSD");q=await sub(client,p,"ob_l1","ETHUSD")
                assert (await read(t))["sy"]=="BTCUSD" and (await read(q))["sy"]=="ETHUSD"
                enabled["primary"]=False
                await asyncio.gather(closed(t),closed(q))
                await wait_for(lambda:not any(v["connected"] for v in h1.health.values()))
                assert all(v["connected"] for v in h2.health.values())
                generation[0]=1
                z=await sub(client,b,"trades","BTCUSD")
                assert (await read(z))["p"]=="60001"
                async with client.get(b.make_url("/v2/orders")) as res:assert res.status==403
                enabled["primary"]=True
                await wait_for(lambda:all(v["connected"] and v["generation"]>=2 for v in h1.health.values()),10)
                fresh=await sub(client,p,"trades","BTCUSD")
                assert (await read(fresh))["p"]=="60001"
                await fresh.close();await z.close();await t.close();await q.close()
            finally:
                await p.close();await b.close()
                enabled["primary"]=enabled["backup"]=False
                await asyncio.gather(*(ws.close() for rows in sockets.values() for ws in list(rows)),return_exceptions=True)
    asyncio.run(run())
