"""Offline tests for Demo execution isolation (no exchange connections)."""
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from execution_runtime import DemoMarkFeed, ReadJobs, trailing_step
from bot import Bot


def test_demo_mark_feed_rejects_stale_wrong_and_out_of_order():
    wake=threading.Event()
    feed=DemoMarkFeed("BTCUSD",wake)
    now=time.time()
    packet={"type":"mark_price","sy":"MARK:BTCUSD","p":"80000","ts":int(now*1e6)}
    assert not feed.accept({**packet,"sy":"MARK:ETHUSD"},now)
    assert not feed.accept({**packet,"ts":int((now-5)*1e6)},now)
    assert not feed.accept({**packet,"p":"nan"},now)
    assert feed.accept(packet,now)
    assert wake.is_set()
    assert feed.latest(now)[0]==80000
    assert not feed.accept(packet,now)
    assert feed.latest(now+5) is None


def test_slow_candles_do_not_block_other_read_workers():
    jobs=ReadJobs()
    release=threading.Event()
    finished=threading.Event()
    try:
        jobs.submit("candles",lambda:release.wait(3))
        jobs.submit("candles",lambda:None)
        jobs.submit("ticker",lambda:finished.set())
        assert finished.wait(1)
        assert jobs.take("candles")== (False,None)
        assert len(jobs.jobs)==2
    finally:
        release.set()
        jobs.close()


def test_runtime_reconciles_demo_mark_before_pending_production_read(tmp_path):
    cfg=SimpleNamespace(asset="ETH",symbol="ETHUSD",market="futures",
        state_dir=tmp_path,mode="demo",trading=True,key="",secret="",
        futures_paper=False,poll=3,staleness=15,
        futures_strategy_profile="ema20_st_1h_100_50")
    b=Bot(cfg)
    now=time.time()
    b.db.set("active",{"side":"buy"})
    b._mark_feed=SimpleNamespace(latest=lambda:(1720.,now))
    b._read_jobs=SimpleNamespace(take=lambda name:(False,None),
        submit=lambda *args:None)
    b.db.set("processed_bar",int((now-10)//3600)*3600-3600)
    marks=[]
    b.reconcile=lambda mark:marks.append(mark)
    b.demo_execution_snapshot=lambda:(_ for _ in ()).throw(
        AssertionError("REST not needed for fresh stream mark"))
    b.runtime_tick()
    assert marks==[1720.]
    assert b.db.get("heartbeat")["entries_paused"]
    assert b.db.get("execution_ticker")["source"]=="delta_demo_execution"
    b._mark_feed.latest=lambda:None
    b.demo_execution_snapshot=lambda:(1721.,1722.)
    b.runtime_tick()
    assert marks==[1720.,1722.]
    assert b.db.get("heartbeat")["execution_transport"]=="rest_fallback"
    b.db.close()


def test_buffer_preserves_intracycle_activation_and_reversal():
    feed=DemoMarkFeed("BTCUSD",threading.Event())
    now=time.time()
    for i,mark in enumerate((80100,80150,80090)):
        at=now+i/10
        assert feed.accept({"type":"mark_price","sy":"MARK:BTCUSD",
            "p":str(mark),"ts":int(at*1e6)},at+0.01)
    samples,lost=feed.samples_between(now-1,now+1)
    assert not lost
    assert [p[0] for p in samples]==[80100,80150,80090]
    best=80000
    active=False
    targets=[]
    for mark,_ in samples:
        best,active,target=trailing_step(1,80000,best,active,mark,100,50,.5)
        targets.append(target)
    assert active and best==80150
    assert targets==[80050,80100,80100]
    assert samples[-1][0]<targets[-1]


def test_short_replay_uses_low_water_and_same_distance():
    best,active,target=trailing_step(-1,80000,80000,False,79900,100,50,.5)
    assert (best,active,target)==(79900,True,79950)
    assert trailing_step(-1,80000,best,active,79970,100,50,.5)==(79900,True,79950)
