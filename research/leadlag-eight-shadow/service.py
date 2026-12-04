#!/usr/bin/env python3
"""Eight independent Delta paper lanes; public observations only, no exchange orders."""
from __future__ import annotations
import argparse, asyncio, json, math, os, signal, time
from collections import deque
from pathlib import Path
from dataclasses import dataclass, asdict

NAMES=('bidask','momentum','unusual_gap','btc_eth','trade_imbalance','book_imbalance','spot_futures','multi_exchange')
SOURCES=('bperp','bspot','okx','delta_btc','delta_eth','fx')
ROUND_FEE=.000236
SIZES={'delta_btc':.005,'delta_eth':.05}
LIMIT_CONTRACTS=5
ORDER_DELAY=.250
TTL=15.
EXIT_ATTEMPT_AGE=25*60
PERIOD=.25

class State:
    def __init__(self):
        self.books={k:deque(maxlen=15000 if k in ('bperp','delta_btc','fx') else 1500) for k in SOURCES}
        self.trades={k:deque(maxlen=16000 if k=='bperp' else 512) for k in SOURCES}
        self.depth={k:deque(maxlen=500) for k in SOURCES}
        self.generation={k:0 for k in SOURCES}
        self.prints={k:deque(maxlen=512) for k in SIZES}
        self.print_seq=0
        self.updates={k:0 for k in SOURCES}
    @staticmethod
    def _num(*a):return all(isinstance(v,(int,float)) and math.isfinite(v) for v in a)
    @staticmethod
    def _add(q,r,step=None):
        if q and r[0]<q[-1][0]:return False
        if step and q and int(r[0]/step)==int(q[-1][0]/step):q[-1]=r
        else:q.append(r)
        return True
    def invalidate(self,k):
        if k not in self.books:return
        self.books[k].clear();self.trades[k].clear();self.depth[k].clear()
        self.generation[k]+=1
        if k in self.prints:self.prints[k].clear()
    def book(self,k,bid,ask,bid_size=1.,ask_size=1.,stamp=None):
        t=time.time() if stamp is None else stamp
        if k not in self.books or not self._num(t,bid,ask,bid_size,ask_size):return
        if not (0<bid<=ask and bid_size>0 and ask_size>0):return
        if self._add(self.books[k],(t,bid,ask,bid_size,ask_size),PERIOD):self.updates[k]+=1
    def trade(self,k,price,quantity,side,stamp=None,event_stamp=None):
        t=time.time() if stamp is None else stamp
        if k not in self.trades or not self._num(t,price,quantity) or min(price,quantity)<=0:return
        if side not in (-1,1) and not(k in self.prints and side==0):return
        if self._add(self.trades[k],(t,price,quantity,side)):
            if k in self.prints and self._num(event_stamp) and 0<=t-event_stamp<=2:
                self.print_seq+=1
                self.prints[k].append((self.print_seq,t,event_stamp,price,quantity,self.generation[k]))
    def depth_update(self,k,bid_total,ask_total,stamp=None):
        t=time.time() if stamp is None else stamp
        if k in self.depth and self._num(t,bid_total,ask_total) and min(bid_total,ask_total)>0:
            self._add(self.depth[k],(t,bid_total,ask_total),PERIOD)

@dataclass
class Order:
    side:int
    limit:float
    send_at:float
    gen:int
    exiting:bool
    posted_at:float|None=None

@dataclass
class Position:
    side:int
    entry:float
    opened_at:float
    target:float

class PaperLane:
    def __init__(self,name):
        self.asset='delta_eth' if name=='btc_eth' else 'delta_btc'
        self.delta_quantity=SIZES[self.asset]
        self.name=name
        self.pending=None;self.position=None;self.last_seq=0;self.wait_signal_reset=False
        self.started=self.entered=self.closed=self.wins=self.rejected=self.expired=self.gap_cancels=self.qualified=0
        self.realized=self.realized_no_offer=0.0;self.peak=100.;self.drawdown=0.;self.current_equity=100.
    def _match(self,now,state,quote):
        p=self.pending
        if not p or quote is None:return
        if p.gen!=state.generation[self.asset]:
            self.pending=None;self.gap_cancels+=1;return
        if p.posted_at is None:
            if now<p.send_at:return
            if (p.side==1 and p.limit>=quote[2]) or (p.side==-1 and p.limit<=quote[1]):
                self.pending=None;self.rejected+=1;return
            p.posted_at=now
        hit=None
        for seq,recv,venue,price,qty,gen in state.prints[self.asset]:
            if seq<=self.last_seq:continue
            self.last_seq=seq
            if gen!=p.gen or not p.posted_at<venue<=recv<=now or venue>p.posted_at+TTL:continue
            if qty>=LIMIT_CONTRACTS and p.side*(price-p.limit)<0:
                hit=venue;break
        if hit is None:
            if now-p.posted_at>=TTL:self.pending=None;self.expired+=1
            return
        q=self.delta_quantity
        if not p.exiting:
            # Starter paper parameters, not optimized and not actual maker fills.
            target=p.limit+p.side*(100 if self.asset=='delta_btc' else 5)
            self.position=Position(p.side,p.limit,hit,target);self.entered+=1
        else:
            old=self.position
            if old is None or old.side==p.side:raise RuntimeError('paper position/order mismatch')
            offer=hit-old.opened_at<=1800
            gross=old.side*q*(p.limit-old.entry)
            regular=gross-ROUND_FEE*q*(old.entry+p.limit)
            net=regular+(ROUND_FEE*q*p.limit if offer else 0)
            self.realized+=net;self.realized_no_offer+=regular
            self.closed+=1;self.wins+=net>0;self.qualified+=offer;self.position=None
        self.pending=None
    def step(self,now,state,signal):
        b=state.books[self.asset]
        q=b[-1] if b and 0<=now-b[-1][0]<=2 else None
        if not signal:self.wait_signal_reset=False
        if self.pending and (q is None or self.pending.gen!=state.generation[self.asset]):
            self.pending=None;self.gap_cancels+=1
        self._match(now,state,q)
        p=self.position
        if q:
            self.current_equity=100+self.realized
            if p:
                exit_mark=q[1] if p.side==1 else q[2]
                self.current_equity+=self.delta_quantity*(p.side*(exit_mark-p.entry)-ROUND_FEE*(exit_mark+p.entry))
            self.peak=max(self.peak,self.current_equity);self.drawdown=max(self.drawdown,self.peak-self.current_equity)
        if self.pending or q is None:return
        if p:
            side=-p.side
            # An attempted passive exit isn't a hard stop and can remain unresolved.
            limit=(q[1] if side==1 else q[2]) if now-p.opened_at>=EXIT_ATTEMPT_AGE else p.target
            if (side==1 and limit>=q[2]) or (side==-1 and limit<=q[1]):return
            self.pending=Order(side,limit,now+ORDER_DELAY,state.generation[self.asset],True);return
        if signal in (-1,1) and not self.wait_signal_reset and self.current_equity>=20:
            self.wait_signal_reset=True;self.started+=1
            limit=q[1] if signal==1 else q[2]
            self.pending=Order(signal,limit,now+ORDER_DELAY,state.generation[self.asset],False)
    def status(self,now):
        p=self.position
        return {'asset':self.asset,'entry_requests':self.started,'entries':self.entered,'closed':self.closed,'wins':self.wins,
                'rejects':self.rejected,'expired':self.expired,'data_gap_cancellations':self.gap_cancels,'offer_closes':self.qualified,
                'net_with_offer_excluding_funding':round(self.realized,8),'net_without_offer_excluding_funding':round(self.realized_no_offer,8),
                'max_marked_drawdown_usd':round(self.drawdown,8),'simulated_open':asdict(p) if p else None,
                'open_more_than_30m':bool(p and now-p.opened_at>1800)}

def write_health(dest,state,lanes,ticks,sig,skips,stopped=False):
    now=time.time()
    d={'mode':'isolated_paper_public_only','live_order_endpoints':False,'capture_raw_quotes':False,'stopped':stopped,'delta_source':'existing_local_relay' if os.environ.get('LL8_DELTA_REUSE_ONLY')=='1' else 'public_direct_smoke','updated_epoch':now,'ticks':ticks,
       'late_loops':skips,'feeds':{k:{'age_seconds':round(now-b[-1][0],3) if b else None,'updates':state.updates[k]} for k,b in state.books.items()},
       'signals':sig,'paper':{k:v.status(now) for k,v in lanes.items()},
       'depth_samples_retained':{k:len(v) for k,v in state.depth.items()},
       'trade_samples_retained':{k:len(v) for k,v in state.trades.items()},
       'basis_history_seconds':round(min((now-state.books[k][0][0] if state.books[k] else 0.) for k in ('bperp','delta_btc')),1)}
    p=dest/'health.json.part';p.write_text(json.dumps(d,sort_keys=True)+'\n')
    p.replace(dest/'health.json')

async def serve(dest,duration):
    from feeds import feed_tasks
    from signals_a import evaluate_a
    from signals_b import evaluate_b
    state=State();lanes={k:PaperLane(k) for k in NAMES};stop=asyncio.Event()
    loop=asyncio.get_running_loop()
    for s in (signal.SIGINT,signal.SIGTERM):loop.add_signal_handler(s,stop.set)
    feeds=asyncio.create_task(feed_tasks(state))
    ticks=late=0;last=0.;last_health=-1.;sig={k:0 for k in NAMES};started=loop.time()
    try:
        while not stop.is_set() and (not duration or loop.time()-started<duration):
            if feeds.done():
                e=feeds.exception()
                raise RuntimeError('public feed controller exited') from e
            now=time.time()
            if last and now-last>.75:late+=1
            sig={**evaluate_a(state,now),**evaluate_b(state,now)}
            if set(sig)!=set(NAMES):raise RuntimeError('strategy registry mismatch')
            for k,v in sig.items():lanes[k].step(now,state,v)
            ticks+=1;last=now
            if now-last_health>=5:
                write_health(dest,state,lanes,ticks,sig,late);last_health=now
            try:await asyncio.wait_for(stop.wait(),PERIOD)
            except TimeoutError:pass
    finally:
        try:write_health(dest,state,lanes,ticks,sig,late,stopped=True)
        finally:
            feeds.cancel();await asyncio.gather(feeds,return_exceptions=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('--state-dir',type=Path,required=True);p.add_argument('--duration',type=int,default=0)
    a=p.parse_args();a.state_dir.mkdir(parents=True,exist_ok=True)
    asyncio.run(serve(a.state_dir,a.duration))
if __name__=='__main__':main()
