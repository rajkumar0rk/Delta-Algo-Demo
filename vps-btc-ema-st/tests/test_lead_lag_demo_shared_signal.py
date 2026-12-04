import json,threading,time,socket
from pathlib import Path
from types import SimpleNamespace
from lead_lag_shared_signal import Publisher,SharedSignals,patch_paper,validate
from lead_lag_demo_fast import raw_action,ConcurrentAccountReader
from lead_lag_demo_orders import decision
from paper_execution_ledger import Quote
import lead_lag,eth_lead_lag

def packet(asset="BTC",now=100.,seq=1):
    b=Quote(now-.15,now-.04,51148.5,51148.6,100,100)
    d=Quote(now-.28,now-.03,51033.,51035.,100,100)
    if asset=="ETH":
        b=Quote(now-.15,now-.04,2004.,2004.1,100,100)
        d=Quote(now-.28,now-.03,2000.,2000.1,100,100)
    live=(lead_lag if asset=="BTC" else eth_lead_lag).live_signal(b,d,now)
    return dict(v=1,asset=asset,epoch="a"*32,seq=seq,published_at=now,evaluated_at=now,live=live,binance_at=b.at,delta_at=d.at,connected=dict(binance_book=True,delta=True))

def test_exact_paper_signal_and_no_replay():
    s=SharedSignals(threading.Event(),None)
    p=packet()
    assert s.accept(p,100.)
    assert s.snapshot("BTC",100.01)["latest_live"]==p["live"]
    assert raw_action("BTC",s.snapshot("BTC",100.01),0)=="OPEN_LONG"
    assert not s.accept(p,100.01)
    assert s.snapshot("BTC",101.)["latest_live"] is None
    assert s.snapshot("ETH",100.01)["latest_live"] is None
    assert s.accept(packet("ETH",100.1),100.1)
    assert raw_action("ETH",s.snapshot("ETH",100.1),0)=="OPEN_LONG"

def test_invalid_gap_and_tampered_spread():
    s=SharedSignals(threading.Event(),None)
    assert s.accept(packet(),100.)
    p=packet(now=100.1,seq=3)
    assert s.accept(p,100.1)
    assert s.metrics("BTC",100.1)["shared_packet_gaps"]==1
    p=packet(now=100.2,seq=4);p["live"]["long_spread"]+=100
    assert not s.accept(p,100.2)
    p=packet(now=100.3,seq=5);p["live"]=None;p["connected"]["delta"]=False
    assert s.accept(p,100.3) and s.snapshot("BTC",100.3)["latest_live"] is None

def test_real_unix_transport(tmp_path):
    # Use a short Unix socket path (Linux sun_path limit).
    import tempfile,os
    with tempfile.TemporaryDirectory(prefix="ll-") as d:
        path=Path(d)/"sig.sock";stop=threading.Event();s=SharedSignals(stop,None,path);s.open()
        t=threading.Thread(target=s.run);t.start()
        pub=Publisher("BTC",path)
        try:
            now=time.time();b=Quote(now-.15,now-.03,51148.5,51148.6,100,100);d=Quote(now-.28,now-.02,51033.,51035.,100,100)
            live=lead_lag.live_signal(b,d,now)
            pub.publish(live,b,d,dict(binance_book=True,delta=True),now)
            assert s.events["BTC"].wait(1)
            assert s.snapshot("BTC",time.time())["latest_live"]==live
            assert pub.health()["sent"]==1
        finally:
            pub.close();stop.set();t.join(timeout=2)
        assert not path.exists()

def test_pinned_runner_injection_preserves_decision_code():
    from lead_lag_cpu_fastpath import patch_runner
    for asset,name in (("BTC","lead_lag_service.py"),("ETH","eth_lead_lag_service.py"),("BTC","lead_lag_continuity_service.py"),("ETH","eth_lead_lag_continuity_service.py")):
        original=Path(name).read_text();patched=patch_paper(patch_runner(original),asset)
        assert "self.signal_publisher.publish(live,self.bquote,quote,self.connected,now)" in patched
        assert patched.index("self.signal_publisher.publish")<patched.index("self.ledger.decide(LIVE")
        assert patch_paper(patched,asset)==patched

def test_parallel_reads():
    barrier=threading.Barrier(2)
    def read(c,pid):
        barrier.wait(timeout=2);return c.value
    a=SimpleNamespace(value={"size":0},session=SimpleNamespace(close=lambda:None))
    b=SimpleNamespace(value=[],session=SimpleNamespace(close=lambda:None))
    r=ConcurrentAccountReader(a,b,read,read,1)
    try:assert r.read()==({"size":0},[])
    finally:r.close()
