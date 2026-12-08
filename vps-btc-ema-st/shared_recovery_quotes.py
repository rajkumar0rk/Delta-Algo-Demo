"""Shared read-only emergency quote cache. One bounded in-flight GET per asset.
No background polling, no order APIs, no fabricated quotes. Consumers must
independently verify their requested depth and actual protection continuity.
"""
import asyncio,math,time
from aiohttp import ClientTimeout
SYMBOLS=frozenset(("BTCUSD","ETHUSD","XAUTUSD"))
BASE="https://api.india.delta.exchange/v2/tickers/"
MAX_AGE=2.0
def validated_quote(payload,symbol,now):
    if not isinstance(payload,dict) or payload.get("success") is not True:raise ValueError("invalid response")
    d=payload["result"]
    if d["symbol"]!=symbol:raise ValueError("symbol mismatch")
    stamp=float(d["timestamp"])
    if stamp>1e14:stamp/=1e6
    elif stamp>1e11:stamp/=1e3
    q=d["quotes"];bid,ask,bs,az=(float(q[k]) for k in ("best_bid","best_ask","bid_size","ask_size"))
    if not all(math.isfinite(x) for x in (stamp,bid,ask,bs,az)) or not 0<=now-stamp<=MAX_AGE or not 0<bid<ask or min(bs,az)<1:
        raise ValueError("stale or invalid quote")
    return dict(symbol=symbol,exchange_at=stamp,received_at=now,bid=bid,ask=ask,bid_size=bs,ask_size=az,source="public_rest_l1",signal_allowed=False,depth_verified_contracts=min(bs,az))
class RecoveryQuotes:
    def __init__(self,fetch,wall=time.time,mono=time.monotonic):
        self.fetch=fetch;self.wall=wall;self.mono=mono
        self.cache={};self.inflight={};self.next_at={};self.errors={};self.requests={}
    def fresh(self,q):
        n=self.wall()
        return q is not None and 0<=n-q["exchange_at"]<=MAX_AGE and 0<=n-q["received_at"]<=MAX_AGE
    async def refresh(self,symbol):
        self.requests[symbol]=self.requests.get(symbol,0)+1
        try:
            payload=await self.fetch(symbol)
            q=validated_quote(payload,symbol,self.wall())
            self.cache[symbol]=q;self.errors.pop(symbol,None)
            return q
        except Exception as e:
            self.cache.pop(symbol,None);self.errors[symbol]=type(e).__name__
            status=getattr(e,"status",None)
            if status in (403,429):self.next_at[symbol]=max(self.next_at[symbol],self.mono()+120)
            return None
        finally:self.inflight.pop(symbol,None)
    async def quote(self,symbol):
        if symbol not in SYMBOLS:raise ValueError("unsupported public symbol")
        task=self.inflight.get(symbol)
        if task is None:
            if self.mono()<self.next_at.get(symbol,0):
                q=self.cache.get(symbol)
                return dict(q) if self.fresh(q) else None
            self.next_at[symbol]=self.mono()+1
            task=asyncio.create_task(self.refresh(symbol));self.inflight[symbol]=task
        q=await asyncio.shield(task)
        return dict(q) if self.fresh(q) else None
    async def close(self):
        tasks=list(self.inflight.values())
        for task in tasks:task.cancel()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
async def fetch_ticker(session,symbol):
    if symbol not in SYMBOLS:raise ValueError("unsupported public symbol")
    async with session.get(BASE+symbol,timeout=ClientTimeout(total=2,connect=1),allow_redirects=False) as response:
        response.raise_for_status()
        return await response.json()
