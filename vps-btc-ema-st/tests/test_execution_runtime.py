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
    now=1795798869.0  # exact second; avoid float rounding into a future microsecond
    packet={"type":"mark_price","sy":"MARK:BTCUSD","p":"80000","ts":int(now*1e6)}
    assert not feed.accept({**packet,"sy":"MARK:ETHUSD"},now)
    assert not feed.accept({**packet,"ts":int((now-5)*1e6)},now)
    assert not feed.accept({**packet,"p":"nan"},now)
    assert feed.accept(packet,now)
    assert wake.is_set()
    assert feed.latest(now)[0]==80000
    assert not feed.accept(packet,now)
    assert not feed.accept({**packet,"ts":int((now+.001)*1e6)},now)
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


def test_buffered_crossing_persists_until_protection_verified(tmp_path):
    cfg=SimpleNamespace(asset="BTC",symbol="BTCUSD",market="futures",
        state_dir=tmp_path,mode="demo",trading=True,key="",secret="",
        futures_paper=False,poll=3,staleness=15,preliq_enabled=False,
        futures_strategy_profile="ema20_st_1h_100_50")
    b=Bot(cfg)
    b.tick=.5
    now=time.time()
    b.db.set("active",{"side":"buy","size":1,"entry":80000.,
        "entry_time":now-10,"entry_oid":"test","stop":79900.,
        "initial_stop":79900.,"best":80000.,"trail_active":False})
    b._runtime_mark_stamp=now
    b._mark_feed=SimpleNamespace(samples_between=lambda *args:
        ([(80150.,now-3),(80090.,now-2),(80160.,now)],False))
    b.protect=lambda active:False
    b.manage_stop(80160.)
    assert b.db.get("active")["buffered_trail_trigger"]["mark"]==80090.
    b._runtime_mark_stamp=now+1
    b._mark_feed.samples_between=lambda *args:([],False)
    b.protect=lambda active:True
    closed=[]
    b.strategy_close=lambda active,reason:closed.append(reason)
    b.manage_stop(80160.)
    assert closed==["observed_trailing_crossing_during_execution_delay"]
    b.db.close()


def test_retention_preserves_trade_evidence(tmp_path):
    from store import Store
    db=Store(tmp_path)
    db.event("INFO","execution_poll_delay")
    db.event("INFO","trailing_activated")
    with db.db:
        db.db.execute("UPDATE events SET time_utc='2020-01-01T00:00:00.000Z'")
    db.prune_execution_diagnostics()
    assert [e["kind"] for e in db.latest_events()]==["trailing_activated"]
    db.close()


def test_audit_retry_backoff_and_recovery():
    from execution_runtime import AuditRetry,AuditStageError
    from delta import DeltaReadUnavailable
    r=AuditRetry();t=100.
    assert r.due(t)
    error=AuditStageError("wallet_equity",DeltaReadUnavailable("HTTP_504"))
    assert error.details()==dict(stage="wallet_equity",error_type="DeltaReadUnavailable",reason="HTTP_504")
    for delay in (15,30,60,120,240,300,300):
        assert r.due(t);r.started();assert not r.due(t+999)
        assert r.failed(t,error.details())==delay
        assert not r.due(t+delay-.01)
        assert r.snapshot(t)["status"]=="degraded"
        t+=delay
    r.started();assert r.succeeded(t)==7
    assert r.snapshot(t)["status"]=="healthy" and r.due(t+60)
    bad=AuditStageError("fills_sync",RuntimeError("secret raw response"))
    assert "secret" not in str(bad.details())

def test_audit_worker_keeps_guard_closed_during_retry(tmp_path,monkeypatch):
    from delta import DeltaReadUnavailable
    from execution_runtime import AuditStageError
    cfg=SimpleNamespace(asset="BTC",symbol="BTCUSD",market="futures",
        state_dir=tmp_path,mode="demo",trading=True,key="demo",secret="demo",
        futures_paper=False,futures_strategy_profile="ema20_st_1h_100_50")
    b=Bot(cfg);clock=[100.]
    monkeypatch.setattr("bot.time.monotonic",lambda:clock[0])
    class Jobs:
        result=None
        submissions=0
        def take(self,name):
            x=self.result;self.result=None
            if isinstance(x,Exception):raise x
            return (x is True,None)
        def submit(self,name,fn):self.submissions+=1
    jobs=Jobs()
    assert b.poll_execution_audit(jobs)["status"]=="running"
    assert jobs.submissions==1 and not b._runtime_audit_ok
    jobs.result=AuditStageError("wallet_equity",DeltaReadUnavailable("HTTP_504"))
    assert b.poll_execution_audit(jobs)["status"]=="degraded"
    assert not b._runtime_audit_ok
    clock[0]=114.
    b.poll_execution_audit(jobs);assert jobs.submissions==1
    clock[0]=115.
    b.poll_execution_audit(jobs);assert jobs.submissions==2
    jobs.result=True
    assert b.poll_execution_audit(jobs)["status"]=="healthy" and b._runtime_audit_ok
    b.db.close()
