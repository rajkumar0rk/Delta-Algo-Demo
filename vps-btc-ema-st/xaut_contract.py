"""Verified public contract data from workflow 46790782264, Dec 2 2026.
All strategies are paper-only. No private endpoints or credentials.
"""
import math,requests,time
from public_market import _timestamp
SYMBOL="XAUTUSD"
INDEX=".DEXAUTUSD"
LOT=.001
FEE=.0001*1.18
INTERVAL=14400
def get(path):
    with requests.Session() as s:
        r=s.get("https://api.india.delta.exchange/v2/"+path+"/"+SYMBOL,timeout=8);r.raise_for_status()
        x=r.json()
        if x.get("success") is not True or not isinstance(x.get("result"),dict):raise ValueError("public response invalid")
        return x["result"]
def product():
    p=get("products")
    assert p["symbol"]==SYMBOL and p["contract_type"]=="perpetual_futures" and p["trading_status"]=="operational" and p["is_quanto"] is False
    assert float(p["contract_value"])==LOT and float(p["tick_size"])==.01 and float(p["taker_commission_rate"])*1.18==FEE
    assert p["spot_index"]["symbol"]==INDEX and int(p["product_specs"]["rate_exchange_interval"])==INTERVAL
    return p
def poll_oi():
    q=get("tickers");t=time.time_ns()
    if q["symbol"]!=SYMBOL or not -1<=t/1e9-_timestamp(q["timestamp"])<=15:raise ValueError("stale/wrong ticker")
    oi=float(q["oi"])
    if not math.isfinite(oi) or oi<=0:raise ValueError("invalid OI")
    return t,oi
