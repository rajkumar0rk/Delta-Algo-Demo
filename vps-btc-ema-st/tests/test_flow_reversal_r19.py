import sys,random,json,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from flow_reversal_r19 import *
from r19_frozen_reference import direction
from rsi_version_c_runner import Journal

def rows(d=1):
    return [(i*15*NS,60000 if i<=240 else 60000+d*(i-240)*10,d if i>=249 else 0) for i in range(261)]
def test_exact_source_parity():
    rng=random.Random(19)
    for i in range(500):
        r=rows(1 if i%2 else -1) if i<2 else [(j*15*NS,60000+rng.randrange(-500,501),rng.randrange(-2,3)) for j in range(261)]
        ref=direction([(t,p,0,0,v,abs(v)) for t,p,v in r])
        assert metrics(r,r[-1][1]-.5,r[-1][1]+.5)["side"]==ref
    assert metrics(rows(),60199.5,60200.5)["side"]==-1
    assert metrics(rows(-1),59799.5,59800.5)["side"]==1
    assert metrics(rows(),60000,60400)["side"]==0
    assert not metrics(rows()[:-1],60000,60001)["signal_ready"]
def book(e,t,b=59999.,a=60000.,q=1.):e.book(t,[(b,q)],[(a,q)])
def test_cooldown_and_hold():
    e=Engine();r=rows();e.rows.extend(r[:-1]);e.sample=r[-2][0];e.last=r[-1][0]-NS;e.signed=r[-1][2];t=r[-1][0]
    book(e,t,60199.5,60200.5);assert e.state["pending"]==[t+LAT,-1,"entry"] and e.state["cool"]==t+COOL
    book(e,t+LAT-1);assert e.state["position"] is None
    book(e,t+LAT);assert e.state["position"]["entry"]==59999.
    end=t+LAT+HOLD
    e.last=end-NS;book(e,end);assert e.state["pending"]==[end+LAT,1,"timeout"]
    book(e,end+LAT);assert e.state["position"] is None and e.state["cool"]==t+COOL
    tr=next(x for x in e.events if x["kind"]=="trade_closed")
    assert tr["net_pnl_usd"]==pytest.approx(-.001-(59999+60000)*LOT*FEE)
def test_gap_restart_and_depth(tmp_path):
    e=Engine();t=100*NS;e.state["cool"]=t+COOL;e.state["pending"]=[t+LAT,1,"entry"];e.last=t
    book(e,t+LAT,q=.1);assert e.state["pending"] is None and e.state["cool"]==t+COOL
    e.state["pending"]=[t+NS,1,"entry"];book(e,t+NS)
    j=Journal(tmp_path);j.save(e);j.close()
    j=Journal(tmp_path);e=Engine(j.saved);e.gap(t+2*NS,"restart")
    assert e.state["position"]["gap"] and e.state["cool"]==t+COOL
    book(e,t+3*NS);book(e,t+3*NS+LAT,q=.1);assert e.state["position"]
    book(e,t+3*NS+2*LAT);assert e.state["position"] is None and e.state["cool"]==t+COOL
    j.save(e);j.close()
def test_expiry_and_funding_unknown():
    e=Engine();t=100*NS;e.state["cool"]=t+COOL;e.state["pending"]=[t,1,"entry"];e.last=t+5*NS
    book(e,t+6*NS);assert not e.state["position"] and not e.state["pending"]
    e.state["pending"]=[t+7*NS,1,"entry"];book(e,t+7*NS);p=e.state["position"];assert p
    e.funding(p["next_funding"]);assert not p["funding_complete"]
    e.gap(p["next_funding"],"test");t=p["next_funding"]
    book(e,t);book(e,t+LAT)
    assert e.state["paper_account"]["wallet_usd"] is None and e.state["paper_account"]["unknown_net_trades"]==1
def test_first_sample_and_gap_reset():
    e=Engine();t=100*NS;book(e,t);e.trade(dict(s=2,r="t"))
    for i in (4,8,12,15):book(e,t+i*NS)
    assert len(e.rows)==1 and e.rows[0][2]==2
    e.trade(dict(s=3,r="m"));book(e,t+21*NS);assert not e.rows and e.signed==0
