import asyncio,sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from shared_recovery_quotes import RecoveryQuotes,validated_quote
def payload(symbol,at):
    return dict(success=True,result=dict(symbol=symbol,timestamp=at,quotes=dict(best_bid="100",best_ask="101",bid_size="5",ask_size="5")))
def test_shared_recovery_deduplicates_and_expires():
    async def run():
        clock=[100.];calls=[]
        async def fetch(s):
            calls.append(s);await asyncio.sleep(0);return payload(s,clock[0])
        c=RecoveryQuotes(fetch,wall=lambda:clock[0],mono=lambda:clock[0])
        assert not calls
        q=await asyncio.gather(*[c.quote("BTCUSD") for _ in range(20)])
        assert len(calls)==1 and all(x["signal_allowed"] is False for x in q)
        assert await c.quote("BTCUSD")==q[0] and len(calls)==1
        await c.quote("ETHUSD");assert len(calls)==2
        clock[0]+=3;assert not c.fresh(q[0])
        await c.quote("BTCUSD");assert len(calls)==3
        await c.close()
    asyncio.run(run())
def test_invalid_quote_rejected():
    for key,value in (("best_bid","nan"),("bid_size","0.1"),("best_ask","99")):
        p=payload("BTCUSD",100);p["result"]["quotes"][key]=value
        with pytest.raises(ValueError):validated_quote(p,"BTCUSD",100)
    with pytest.raises(ValueError):validated_quote(payload("BTCUSD",96),"BTCUSD",100)
    with pytest.raises(ValueError):validated_quote(payload("ETHUSD",100),"BTCUSD",100)
def test_429_backoff():
    async def run():
        class Limited(Exception):status=429
        calls=[]
        async def fetch(s):calls.append(s);raise Limited()
        c=RecoveryQuotes(fetch,wall=lambda:100,mono=lambda:100)
        assert await c.quote("BTCUSD") is None
        assert await c.quote("BTCUSD") is None and len(calls)==1
        assert c.next_at["BTCUSD"]==220
        await c.close()
    asyncio.run(run())
