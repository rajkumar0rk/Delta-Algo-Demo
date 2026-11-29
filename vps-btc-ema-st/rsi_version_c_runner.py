"""Read-only production stream runner for Version C. Fixed-lot isolated paper demo.

Run with python rsi_version_c_runner.py --state-dir /unique/path.
No credentials or exchange order methods are used. USD accounting is simulated.
"""
import argparse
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
        self.atr=WilderATR() if asset=="ETH" or with_atr else None
        self.atr_value=None
        if self.atr:
            for b in history15:self.atr_value=self.atr.update(b)
        self.previous15=history15[-1]
        self.minutes=list(partial)

    def close(self,bar):
        if self.minutes and bar.ts!=self.minutes[-1].ts+60:
            raise ValueError("non-contiguous streamed minutes")
        self.minutes.append(bar)
        end=bar.ts+60
        b15=None;prev_rsi=self.rsi_value;prev15=self.previous15
        if end%3600==0:
            self.ema_value=self.ema.update(aggregate(self.minutes[-60:],3600).c)
        if end%900==0:
            b15=aggregate(self.minutes[-15:],900)
            self.rsi_value=self.rsi.update(b15.c)
            self.previous15=b15
            if self.atr:self.atr_value=self.atr.update(b15)
        self.minutes=self.minutes[-60:]
        out=dict(bar15=b15,rsi=self.rsi_value,previous_rsi=prev_rsi,
                    previous15=prev15,ema=self.ema_value)
        if self.atr:out["atr"]=self.atr_value
        return out


def seed(cutoff,asset="BTC",with_atr=False):
    client=PublicMarket()
    try:
        h15=candle_rows(client,cutoff,"15m",900,256,asset+"USD")
        h60=candle_rows(client,cutoff,"1h",3600,256,asset+"USD")
        count=(cutoff%3600)//60
        part=candle_rows(client,cutoff,"1m",60,count,asset+"USD") if count else []
        return Indicators(h15,h60,part,asset,with_atr)
    finally:client.session.close()


class Journal:
    """Atomic state and event writes; points are deliberately not USD ledger rows."""
    def __init__(self,path):
        path=Path(path);path.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.lock=open(path/"runner.lock","a")
        fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.db=sqlite3.connect(path/"version_c.sqlite3",timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY CHECK(id=1),
                payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at REAL NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY CHECK(id=1),
                payload TEXT NOT NULL);
        """)
        self.db.commit()
        row=self.db.execute("SELECT payload FROM state WHERE id=1").fetchone()
        self.saved=json.loads(row[0]) if row else None

    def save(self,engine,heartbeat=None):
        if self.saved==engine.state and not engine.events and heartbeat is None:return
        with self.db:
            if self.saved!=engine.state:
                self.db.execute("INSERT INTO state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                                (json.dumps(engine.state,allow_nan=False),))
            for e in engine.events:
                self.db.execute("INSERT INTO events(observed_at,kind,payload) VALUES(?,?,?)",
                                (time.time(),e["kind"],json.dumps(e,allow_nan=False)))
            if heartbeat is not None:
                self.db.execute("INSERT INTO heartbeat VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                                (json.dumps(heartbeat,allow_nan=False),))
        self.saved=copy.deepcopy(engine.state);engine.events.clear()

    def close(self):
        self.db.close();self.lock.close()


# Bounded event-time ordering for normal transport reordering.
REORDER_SECONDS = 2.0
MAX_TRADE_AGE = 5.0
MAX_BUFFERED_TRADES = 16384


class TradeReorder:
    def __init__(self, window=REORDER_SECONDS):
        self.window=window
        self.heap=[]
        self.counter=0
        self.last_emitted=0.
        self.latest_received=0.
        self.reordered=0
        self.late=0
        self.max_reorder_s=0.
        self.max_emission_age_s=0.

    def push(self,price,at,now):
        if not all(math.isfinite(v) for v in (price,at,now)) or price<=0:
            return "invalid"
        if at>now or now-at>MAX_TRADE_AGE or at<self.last_emitted:
            self.late+=1
            return "late"
        if len(self.heap)>=MAX_BUFFERED_TRADES:
            return "overflow"
        if at<self.latest_received:
            self.reordered+=1
            self.max_reorder_s=max(self.max_reorder_s,self.latest_received-at)
        self.latest_received=max(self.latest_received,at)
        self.counter+=1
        heapq.heappush(self.heap,(at,self.counter,price))
        return "accepted"

    def ready(self,now):
        while self.heap and self.heap[0][0]<=now-self.window:
            at,_,price=heapq.heappop(self.heap)
            if at<self.last_emitted:
                self.late+=1
                continue
            self.last_emitted=at
            self.max_emission_age_s=max(self.max_emission_age_s,now-at)
            yield price,at

    def metrics(self):
        return dict(reorder_window_s=self.window,reordered_trades=self.reordered,
            late_trades=self.late,max_reorder_s=round(self.max_reorder_s,6),
            max_emission_age_s=round(self.max_emission_age_s,6),
            buffered_trades=len(self.heap))


class MinuteStream:
    def __init__(self,engine,journal,pool):
        self.engine=engine;self.journal=journal;self.pool=pool
        self.current=None;self.full=False;self.busy=False
        self.ind=None;self.future=None;self.backlog=[]
        self.last_ts=0;self.last_heartbeat=0;self.cutoff=None
        self.reorder=None;self.last_late_notice=0.

    def disconnect(self):
        self.engine.gap()
        self.current=None;self.full=False;self.ind=None;self.backlog=[]
        if self.future is not None:self.future.cancel()
        self.future=None;self.cutoff=None
        self.journal.save(self.engine,self.heartbeat("degraded"))

    def heartbeat(self,status):
        metrics=self.reorder.metrics() if self.reorder is not None else {}
        return dict(now=time.time(),profile=(BTC_IDS.get(self.engine.variant,PROFILE) if self.engine.asset=="BTC" else ETH_IDS[self.engine.variant]),asset=self.engine.asset,symbol=self.engine.asset+"USD",variant=self.engine.variant,
                    paper=True,points_only=not self.engine.paper,trading_enabled=False,
                    paper_account=self.engine.paper_snapshot(self.current.c if self.current else None),
                    market_data_source="india_production_public_trades",
                    execution_transport="websocket",market_data_status=status,
                    position=self.engine.state.get("position"),current_atr=self.engine.state.get("current_atr"),last_trade_price=self.current.c if self.current else None,last_trade_at=self.last_ts,
                    setup=self.engine.state.get("setup"),
                    sizing_verified=self.engine.paper,funding_verified=False,liquidation_verified=False,
                    **metrics)

    def finish_seed(self):
        if self.future is None or not self.future.done():return
        try:
            self.ind=self.future.result()
            for bar in self.backlog:
                # Catch-up updates indicators only. No retroactive signals, fills or exits.
                self.ind.close(bar)
                self.engine.state["last_close"]=bar.ts+60
            if hasattr(self.engine,"refresh_atr"):self.engine.refresh_atr(self.ind.atr_value)
            self.engine.event("indicator_warmup_completed",cutoff=self.cutoff)
        except Exception as exc:
            self.ind=None
            self.engine.event("indicator_warmup_failed",error_type=type(exc).__name__,
                              detail=str(exc)[:160] if isinstance(exc,ValueError) else "public_history_unavailable")
        finally:
            self.future=None;self.backlog=[]

    def handle_late(self,now,at):
        # Do not retroactively execute a late trade. Invalidate pending setups
        # and reacquire history while preserving an existing position and stop.
        if self.ind is not None or self.future is not None or self.full:
            self.disconnect()
        if now-self.last_late_notice>=10:
            self.engine.event("trade_beyond_reorder_window",age_s=round(now-at,6),
                reorder=self.reorder.metrics() if self.reorder else {})
            self.last_late_notice=now
            self.journal.save(self.engine,self.heartbeat("degraded"))

    def seed_spec(self):
        return seed,self.engine.asset,isinstance(self.engine,BtcRSI)

    def trade(self,price,at,now=None):
        now=time.time() if now is None else now
        if not math.isfinite(price) or price<=0 or not 0<=now-at<=MAX_TRADE_AGE:
            return False
        if at<self.last_ts:
            return False
        self.last_ts=at
        minute=int(at//60)*60
        self.finish_seed()
        first=self.current is None or minute!=self.current.ts
        if first:
            old=self.current
            if old is not None and minute!=old.ts+60:
                self.disconnect();old=None
            if old is not None and self.full:
                if self.ind is not None:
                    try:
                        values=self.ind.close(old)
                        self.engine.completed_minute(old,busy=self.busy,**values)
                    except ValueError:
                        self.disconnect();old=None
                elif self.future is not None:
                    self.backlog.append(old)
                    if len(self.backlog)>120:
                        self.disconnect();old=None
            # Initial partial minute is discarded. Start first complete minute
            # at the next actual boundary; warmup is independent of risk checks.
            self.full=old is not None
            if self.full and self.ind is None and self.future is None:
                self.cutoff=minute
                fn,asset,with_atr=self.seed_spec()
                self.future=self.pool.submit(fn,minute,asset,with_atr)
                self.backlog=[]
            self.current=Bar(minute,price,price,price,price)
            self.busy=self.engine.state.get("position") is not None
            self.engine.price(price,at,minute_open=self.full,
                              allow_entry=self.ind is not None and self.full)
        else:
            b=self.current
            self.current=Bar(minute,b.o,max(b.h,price),min(b.l,price),price)
            self.engine.price(price,at)
        self.busy=self.busy or self.engine.state.get("position") is not None
        hb=None
        if now-self.last_heartbeat>=2:
            hb=self.heartbeat("healthy" if self.ind is not None else "warming")
            self.last_heartbeat=now
        self.journal.save(self.engine,hb)
        return True


def main():
    import websocket
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state-dir",required=True,type=Path)
    variants=p.add_mutually_exclusive_group()
    variants.add_argument("--eth-variant",choices=tuple(ETH_IDS))
    variants.add_argument("--btc-variant",choices=tuple(BTC_IDS))
    args=p.parse_args()
    asset="ETH" if args.eth_variant else "BTC"
    symbol=asset+"USD"
    if args.eth_variant and args.state_dir.name!=ETH_IDS[args.eth_variant]:raise ValueError("ETH state path must match variant")
    if args.btc_variant and args.state_dir.name!=BTC_IDS[args.btc_variant]:raise ValueError("BTC state path must match variant")
    client=PublicMarket()
    try:
        product=client.product(symbol)
        if product.get("symbol")!=symbol or product.get("contract_type")!="perpetual_futures":
            raise RuntimeError("Wrong market")
        tick=float(product["tick_size"])
        if not math.isclose(float(product["contract_value"]),(.01 if args.eth_variant else PAPER_CONFIG["contract_value_btc"]),rel_tol=0,abs_tol=1e-12):
            raise RuntimeError("Contract value mismatch; refuse fixed-lot paper execution")
    finally:client.session.close()
    journal=Journal(args.state_dir)
    engine=EthRSI(tick,args.eth_variant,copy.deepcopy(journal.saved)) if args.eth_variant else BtcRSI(tick,args.btc_variant,copy.deepcopy(journal.saved)) if args.btc_variant else VersionC(tick,copy.deepcopy(journal.saved),paper=True)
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
