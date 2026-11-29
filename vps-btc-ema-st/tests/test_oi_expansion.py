import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from oi_expansion import Engine,NS,signal,FEE,LOT,INTERVAL
from oi_book import DeltaBook,BadBook
def quote(mid):return [(mid-.5,10)],[(mid+.5,10)]
def test_frozen_signal():
    t=1000*NS
    rows=[(t-i*15*NS,80000) for i in range(40,-1,-1)]
    rows[-1]=(t,80040)
    oi=[(t-300*NS,100),(t,100.6)]
    assert signal(rows,oi,t)==1
    assert signal(rows,[(t-300*NS,100),(t,100.4)],t)==0
    assert signal(rows[10:],oi,t)==0
    rows[-1]=(t,79960);assert signal(rows,oi,t)==-1
def test_execution_delay_stop_target_and_gap():
    e=Engine();t=1000*NS
    e.state["pending"]=[t+250_000_000,1,"entry"]
    e.book(t,*quote(80000));assert not e.state["position"]
    e.book(t+250_000_000,*quote(80000));p=e.state["position"];assert p["entry"]==80000.5
    e.book(t+NS,*quote(79590));assert e.state["pending"][2]=="stop"
    e.book(t+2*NS,*quote(79590));assert e.events[-1]["reason"]=="stop"
    assert e.state["paper_account"]["trades"]==1
    e.state["pending"]=[t+3*NS,-1,"entry"];e.book(t+3*NS,*quote(80000));assert e.state["position"]
    e.gap(t+4*NS,"test");e.book(t+5*NS,*quote(80000))
    assert e.state["pending"][2]=="gap_recovery"
    e.book(t+6*NS,*quote(80000));assert e.events[-1]["reason"]=="gap_recovery"
def test_causal_funding():
    e=Engine();t=INTERVAL-NS;e.state["pending"]=[t,1,"entry"];e.book(t,*quote(80000))
    e.state["funding_rate"]=[t,.0001,INTERVAL];e.state["index"]=[t,80000.]
    e.book(INTERVAL,*quote(80000));assert e.state["position"]["funding"]==pytest.approx(-.008)
def test_book_crc_and_sequence():
    b=DeltaBook();b.asks={"80001":"1"};b.bids={"80000":"1"};cs=b.checksum()
    m=dict(type="ob_updates",sy="BTCUSD",action="snapshot",seq=1,cs=cs,a=[["80001","1"]],b=[["80000","1"]])
    b=DeltaBook();b.update(m);assert b.levels()[0]==[(80000.,1.)]
    with pytest.raises(BadBook):b.update(dict(m,action="update",seq=3))

def test_observed_risk_persists_restart():
    import copy
    e=Engine();t=1000*NS
    e.state["pending"]=[t,1,"entry"];e.book(t,*quote(80000))
    e.book(t+NS,*quote(79700))
    before=e.snapshot()["observed_drawdown_pct"]
    assert before>0
    q=Engine(copy.deepcopy(e.state))
    assert q.snapshot()["observed_drawdown_pct"]==before
    assert q.snapshot()["observed_risk_tracking_started_ns"]==t
