"""Offline tests for Demo execution isolation (no exchange connections)."""
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from execution_runtime import DemoMarkFeed, ReadJobs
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
