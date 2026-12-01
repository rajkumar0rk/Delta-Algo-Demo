import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard_v2 as d

def test_snapshot_gate_does_not_refresh_timestamp_or_cache_old_result():
    clock=[0.]
    g=d.SnapshotGate(ttl=1,clock=lambda:clock[0]);calls=[]
    def load():
        calls.append(clock[0]);return {"at":clock[0]}
    first=g.read(load);clock[0]=.5
    assert g.read(load)==first and len(calls)==1
    clock[0]=1.01
    assert g.read(load)=={"at":1.01} and len(calls)==2

def test_slow_or_failed_snapshot_is_not_reused():
    clock=[0.]
    g=d.SnapshotGate(clock=lambda:clock[0])
    def slow():
        clock[0]+=2;return {"at":clock[0]}
    assert g.read(slow)=={"at":2}
    assert g.read(slow)=={"at":4}
    def fail():raise RuntimeError("read failed")
    with pytest.raises(RuntimeError):g.read(fail)
    assert g.read(lambda:{"fresh":True})=={"fresh":True}

def test_one_lead_health_fetch_per_asset_per_snapshot(tmp_path,monkeypatch):
    root=tmp_path/"shared/state/demo";root.mkdir(parents=True)
    for path in (root.parent.parent/"lead-lag/state/lead_lag.sqlite3",root/"eth-lead-lag/lead_lag.sqlite3"):
        path.parent.mkdir(parents=True,exist_ok=True);path.touch()
    monkeypatch.setattr(d,"STATE_ROOT",root)
    calls=[]
    monkeypatch.setattr(d,"btc_lead_health",lambda:calls.append("BTC") or {"source":"btc"})
    monkeypatch.setattr(d,"eth_lead_health",lambda:calls.append("ETH") or {"source":"eth"})
    def adapter(path,id,h=None,now=None):return (id,h,now)
    monkeypatch.setattr(d,"lead_lag_db",adapter);monkeypatch.setattr(d,"eth_lead_lag_db",adapter)
    cache={}
    results=[d._readonly_db(root/id,cache) for id in d.LEAD_IDS+d.ETH_LEAD_IDS]
    assert calls==["BTC","ETH"]
    assert results[0][1:]==results[1][1:] and results[2][1:]==results[3][1:]
    d._readonly_db(root/d.LEAD_IDS[0],{})
    assert calls==["BTC","ETH","BTC"]
