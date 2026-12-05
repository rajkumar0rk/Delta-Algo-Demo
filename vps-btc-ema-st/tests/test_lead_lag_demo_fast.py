import time,threading
from types import SimpleNamespace
import pytest
from lead_lag_demo_fast import ProductionSignals,ReadCache,WalletBudget,FastLane,raw_action
from lead_lag_demo_service import Quotes
from lead_lag_demo_orders import decision

class Trace:
    def __init__(self):self.items=[]
    def state(self,*a):pass
    def record(self,*a,**kw):self.items.append((a,kw))

def feed(signals,now,asset="BTC",delta=51398.,b=51548.1):
    assert signals.accept("delta",dict(type="ob_l1",sy=asset+"USD",ts=now-.05,bp=delta-.5,ap=delta,bs=100,**{"as":100}),now)
    assert signals.accept("binance",dict(e="bookTicker",s=asset+"USDT",T=(now-.025)*1000,b=b,a=b+.2,B=100,A=100),now,asset)

class FakeLane:
    def __init__(self,asset="BTC"):
        self.asset=asset;self.product={"maintenance_margin":".005"};self.tick=.5
        self.blocked=None;self.error=None;self.status="starting";self.calls=[];self.reconciles=0;self.intent=False
    def get(self,k):return None
    def pending(self):return self.intent
    def reconcile(self,p,o,now):self.reconciles+=1;return not self.intent and p["size"]==0 and not o
    def submit(self,action,size,extra=None):
        assert not self.intent
        self.calls.append((action,size,extra));self.intent=True

def env(monkeypatch):
    clock=[100.0];monkeypatch.setattr(time,"time",lambda:clock[0])
    stop=threading.Event();trace=Trace();signals=ProductionSignals(stop,trace);quotes=Quotes()
    account=ReadCache();wallet=ReadCache();budget=WalletBudget(wallet)
    account.publish(99.8,99.9,({"size":0},[]));wallet.publish(99.8,99.9,100.)
    l=FakeLane();w=FastLane(l,account,budget,signals,quotes,trace,stop)
    def demo(now,depth=100):
        quotes.accept(dict(type="ob_l1",sy="BTCUSD",ts=now-.01,bp=51500.,ap=51501.,bs=depth,**{"as":depth}),now)
        quotes.accept(dict(type="mark_price",sy="MARK:BTCUSD",ts=now-.01,p=51500.),now)
    return clock,signals,quotes,account,wallet,budget,l,w,demo

def test_618ms_entry_no_rest_wait_and_no_duplicate(monkeypatch):
    clock,s,q,account,wallet,budget,l,w,demo=env(monkeypatch)
    feed(s,clock[0],b=51398.);demo(clock[0]);w.tick()
    assert l.reconciles==1 and not l.calls
    clock[0]=100.1;feed(s,clock[0]);demo(clock[0]);w.tick()
    assert l.calls[0][0]=="OPEN_LONG" and l.calls[0][2]["bracket_stop_trigger_method"]=="mark_price"
    assert l.reconciles==1 and w.pending
    clock[0]=100.2;w.tick();assert len(l.calls)==1
    clock[0]=100.718;feed(s,clock[0],delta=51551.5,b=51531.6);w.tick()
    assert len(l.calls)==1

def test_199ms_signal_detected_without_account_refresh(monkeypatch):
    clock,s,q,account,wallet,budget,l,w,demo=env(monkeypatch)
    feed(s,clock[0],delta=50854.5,b=50854.);demo(clock[0]);w.tick()
    clock[0]=100.05;feed(s,clock[0],delta=50854.5,b=50975.9);demo(clock[0]);w.tick()
    assert len(l.calls)==1 and l.reconciles==1
    clock[0]=100.249;feed(s,clock[0],delta=50976.5,b=50991.4);w.tick()
    assert len(l.calls)==1

def test_stale_read_cannot_submit_and_convergence_not_replayed(monkeypatch):
    clock,s,q,account,wallet,budget,l,w,demo=env(monkeypatch)
    clock[0]=102.1;feed(s,clock[0]);demo(clock[0]);w.tick()
    assert l.status=="account_snapshot_stale" and not l.calls
    clock[0]=102.3;feed(s,clock[0],delta=51551.5,b=51531.6)
    account.publish(102.2,102.25,({"size":0},[]));wallet.publish(102.2,102.25,100.)
    demo(clock[0]);w.tick()
    assert not l.calls

def test_demo_depth_and_wallet_rejection(monkeypatch):
    clock,s,q,account,wallet,budget,l,w,demo=env(monkeypatch)
    feed(s,clock[0]);demo(clock[0],depth=4);w.tick()
    assert l.status=="insufficient_demo_depth" and not l.calls
    clock[0]=100.1;demo(clock[0]);wallet.invalidate("timeout");w.tick()
    assert l.status=="wallet_snapshot_stale" and not l.calls

def test_reservations_are_atomic_and_release_requires_fresh_wallet():
    cache=ReadCache();cache.publish(99.8,99.9,100.)
    b=WalletBudget(cache);results=[]
    ts=[threading.Thread(target=lambda a=a:results.append(b.reserve(a,70,100))) for a in ("BTC","ETH")]
    for t in ts:t.start()
    for t in ts:t.join()
    assert results.count(None)==1 and results.count("insufficient_available_margin")==1
    owner=next(iter(b.reserved));b.release(owner,100.)
    assert b.reserve(owner,20,100.1)=="wallet_snapshot_stale"
    cache.publish(100.01,100.05,100.)
    assert b.reserve(owner,20,100.1) is None

def test_read_cache_start_time_and_invalidation():
    c=ReadCache();c.publish(97.,99.9,"slow response")
    assert c.get(100.) is None
    c.publish(99.5,99.9,"valid")
    assert c.get(100.,after=99.6) is None
    assert c.get(100.,after=99.4)[2]=="valid"
    c.invalidate("network");assert c.get(100.) is None

def test_production_parser_disconnect_and_eth_percent():
    s=ProductionSignals(threading.Event(),Trace())
    feed(s,100.,asset="ETH",delta=2000.,b=2004.)
    h=s.snapshot("ETH",100.)
    assert raw_action("ETH",h,0)=="OPEN_LONG"
    assert s.snapshot("BTC",100.)["latest_live"] is None
    s.clear("binance","ETH");assert s.snapshot("ETH",100.)["latest_live"] is None
    assert not s.accept("delta",dict(type="ob_l1",sy="ETHUSD",ts=95.,bp=2000,ap=2001,bs=10,**{"as":10}),100.)

def test_partial_position_exit_preserves_reduce_only_size():
    s=ProductionSignals(threading.Event(),Trace())
    feed(s,100.,delta=51551.5,b=51531.6)
    q=dict(bid=51500.,ask=51501.,bid_size=3,ask_size=3,timestamp=99.99)
    assert decision("BTC",s.snapshot("BTC",100.),q,3,100.)=="CLOSE_LONG"

def test_mutation_requests_immediate_refresh(monkeypatch):
    clock,s,q,account,wallet,budget,l,w,demo=env(monkeypatch)
    feed(s,clock[0]);demo(clock[0]);w.tick()
    assert l.calls and account.wake.is_set() and wallet.wake.is_set()
    # A wake is not itself a fresh read.
    assert account.get(clock[0],after=w.after) is None
    assert w.pending and len(l.calls)==1
