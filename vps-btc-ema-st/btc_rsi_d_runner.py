"""Independent Version D public paper runner."""
import argparse
import os
import copy
import fcntl
import heapq
import json
import math
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from public_market import PublicMarket, _timestamp
from paper_quote_feed import PRODUCTION_WS
from rsi_version_c import Bar, EMA50, WilderRSI, VersionC, aggregate, PROFILE, PAPER_CONFIG
from eth_rsi import EthRSI, WilderATR, ETH_IDS
from btc_rsi import BtcRSI, BTC_IDS
from btc_rsi_d import VersionD, ID


def candle_rows(client, cutoff, resolution, seconds, count, symbol="BTCUSD"):
    start=(cutoff//seconds)*seconds-count*seconds
    end=cutoff//seconds*seconds
    raw=client.candles(start,end,symbol=symbol,resolution=resolution)
    rows={}
    for row in raw:
        ts=int(_timestamp(row["time"]))
        if start<=ts<end:
            if ts in rows:raise ValueError("duplicate history candle")
            rows[ts]=Bar(ts,*(float(row[k]) for k in ("open","high","low","close")))
    if sorted(rows)!=list(range(start,end,seconds)):
        raise ValueError("history gap or incomplete candle warmup")
    return [rows[k] for k in sorted(rows)]


class Indicators:
    def __init__(self, history15, history60, partial, asset="BTC", with_atr=False):
        self.rsi=WilderRSI();self.ema=EMA50();self.rsi_value=None
        for b in history15:self.rsi_value=self.rsi.update(b.c)
        self.ema_value=None
        for b in history60:self.ema_value=self.ema.update(b.c)
        self.atr=WilderATR()
        self.atr_value=None
        if self.atr:
            for b in history15:self.atr_value=self.atr.update(b)
        self.previous15=history15[-1]
        self.minutes=list(partial)
        self.ema4_value=None
        self.h4_seed=[]
        self.hour_buffer=[]
        for b in history60:self.add_hour(b)

    def add_hour(self,b):
        if b.ts%14400==0:self.hour_buffer=[]
        if self.hour_buffer or b.ts%14400==0:self.hour_buffer.append(b)
        if len(self.hour_buffer)==4:
            if self.ema4_value is None:
                self.h4_seed.append(b.c)
                if len(self.h4_seed)==50:self.ema4_value=sum(self.h4_seed)/50
            else:self.ema4_value+=(2/51)*(b.c-self.ema4_value)
            self.hour_buffer=[]

    def close(self,bar):
        if self.minutes and bar.ts!=self.minutes[-1].ts+60:
            raise ValueError("non-contiguous streamed minutes")
        self.minutes.append(bar)
        end=bar.ts+60
        b15=None;prev_rsi=self.rsi_value;prev15=self.previous15
        if end%3600==0:
            hour=aggregate(self.minutes[-60:],3600)
            self.ema_value=self.ema.update(hour.c)
            self.add_hour(hour)
        if end%900==0:
            b15=aggregate(self.minutes[-15:],900)
            self.rsi_value=self.rsi.update(b15.c)
            self.previous15=b15
            if self.atr:self.atr_value=self.atr.update(b15)
        self.minutes=self.minutes[-60:]
        out=dict(bar15=b15,rsi=self.rsi_value,previous_rsi=prev_rsi,
                    previous15=prev15,ema=self.ema_value,ema4=self.ema4_value)
        if self.atr:out["atr"]=self.atr_value
        return out


def seed(cutoff,asset="BTC",with_atr=False):
    client=PublicMarket()
    try:
        h15=candle_rows(client,cutoff,"15m",900,256,asset+"USD")
        h60=[]
        end=cutoff//3600*3600
        for k in (3,2,1,0):
            h60.extend(candle_rows(client,end-k*256*3600,"1h",3600,256,asset+"USD"))
        count=(cutoff%3600)//60
        part=candle_rows(client,cutoff,"1m",60,count,asset+"USD") if count else []
        return Indicators(h15,h60,part,asset,with_atr)
    finally:client.session.close()


from rsi_version_c_runner import Journal, TradeReorder, MAX_TRADE_AGE


from rsi_version_c_runner import MinuteStream as CommonMinuteStream

class MinuteStream(CommonMinuteStream):
    profile=ID
    def seed_spec(self):
        return seed,self.engine.asset,True

    def heartbeat(self,status):
        metrics=self.reorder.metrics() if self.reorder is not None else {}
        return dict(now=time.time(),profile=self.profile,tick_size=self.engine.tick,asset=self.engine.asset,symbol=self.engine.asset+"USD",variant=self.engine.variant,
                    paper=True,points_only=not self.engine.paper,trading_enabled=False,
                    paper_account=self.engine.paper_snapshot(self.current.c if self.current else None),
                    market_data_source="india_production_public_trades",
                    execution_transport="websocket",market_data_status=status,
                    position=self.engine.state.get("position"),current_atr=self.engine.state.get("current_atr"),ema4=self.ind.ema4_value if self.ind else None,last_trade_price=self.current.c if self.current else None,last_trade_at=self.last_ts,
                    setup=self.engine.state.get("setup"),
                    sizing_verified=self.engine.paper,funding_verified=False,liquidation_verified=False,
                    **metrics)


def main():
    import websocket
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state-dir",required=True,type=Path)
    args=p.parse_args()
    if args.state_dir.name!=ID or os.environ.get("TRADING_ENABLED","false").lower()!="false":raise RuntimeError("D paper-only lane")
    symbol="BTCUSD"
    client=PublicMarket()
    try:
        product=client.product(symbol)
        if product.get("symbol")!=symbol or product.get("contract_type")!="perpetual_futures":
            raise RuntimeError("Wrong market")
        tick=float(product["tick_size"])
        if not math.isclose(float(product["contract_value"]),PAPER_CONFIG["contract_value_btc"],rel_tol=0,abs_tol=1e-12):
            raise RuntimeError("Contract value mismatch; refuse fixed-lot paper execution")
    finally:client.session.close()
    journal=Journal(args.state_dir)
    engine=VersionD(tick,copy.deepcopy(journal.saved),paper=True)
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix="rsi-warmup") as pool:
        runner=MinuteStream(engine,journal,pool)
        runner.disconnect()  # no setup replay after downtime; retain open position and stop
        backoff=1
        try:
            while True:
                ws=None
                try:
                    ws=websocket.create_connection(PRODUCTION_WS,timeout=8)
                    ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                        {"name":"trades","symbols":[symbol]}]}}))
                    ws.settimeout(.25)
                    last_trade=time.monotonic()
                    runner.reorder=TradeReorder()
                    while True:
                        msg=None
                        try:
                            msg=json.loads(ws.recv())
                        except websocket.WebSocketTimeoutException:
                            pass
                        now=time.time()
                        if msg and msg.get("type")=="trades" and msg.get("sy")==symbol:
                            at=_timestamp(msg["t"])
                            result=runner.reorder.push(float(msg["p"]),at,now)
                            if result=="accepted":
                                last_trade=time.monotonic();backoff=1
                            elif result=="late":
                                runner.handle_late(now,at)
                            elif result=="overflow":
                                raise RuntimeError("trade reorder buffer overflow")
                        for price,at in runner.reorder.ready(now):
                            if not runner.trade(price,at,time.time()):
                                runner.handle_late(time.time(),at)
                        if time.monotonic()-last_trade>10:
                            raise RuntimeError("trade feed stale")
                except (KeyboardInterrupt,SystemExit):raise
                except Exception as exc:
                    engine.event("feed_interrupted",error_type=type(exc).__name__)
                    runner.disconnect()
                    time.sleep(backoff);backoff=min(30,backoff*2)
                finally:
                    if ws:
                        try:ws.close(timeout=1)
                        except Exception:pass
        finally:journal.close()


if __name__=="__main__":
    main()
