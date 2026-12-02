import sys,collections
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from oi_retest_signal import Retest,evaluate,NS
import oi_retest_r8,eth_oi_retest_r8
from oi_expansion import signal as r6_signal

@pytest.mark.parametrize("d",[1,-1])
def test_fixed_level_three_distinct_evaluations(d):
    r=Retest();t=1000*NS;level=100.
    assert r.step(t,d,100+d*.1,100,100)==0
    assert r.setup==(d,level,t,False)
    assert r.step(t+15*NS,d,100+d*.2,200,50)==0
    assert r.setup==(d,level,t,False)
    assert r.step(t+30*NS,0,100,200,50)==0
    assert r.setup==(d,level,t,True)
    assert r.step(t+45*NS,0,100+d*.1,200,50)==d
    assert r.setup is None

def test_expiry_opposite_and_boundary():
    r=Retest();t=1000*NS
    r.step(t,1,101,100,90);r.step(t+15*NS,0,100,100,90)
    assert r.step(t+300*NS,0,101,100,90)==1
    r.step(t,1,101,100,90);r.step(t+15*NS,0,100,100,90)
    assert r.step(t+301*NS,0,101,100,90)==0 and r.setup is None
    r.step(t,1,101,100,90);r.step(t+15*NS,-1,89,110,90)
    assert r.setup==(-1,90,t+15*NS,False)

def test_context_parity_and_invalidation():
    t=1000*NS;rows=collections.deque((t-i*15*NS,100.) for i in range(40,-1,-1))
    rows[-1]=(t,101.);ois=[(t-600*NS,100),(t-10*NS,101)]
    r=Retest();d,c=evaluate(r,rows,ois,t,.0001)
    assert d==0 and c["breakout_direction"]==r6_signal(rows,ois,t)==1
    assert r.setup
    evaluate(r,rows,ois,t,.0003);assert r.setup is None
    evaluate(r,rows,ois,t,.0001);assert r.setup
    evaluate(r,[],ois,t,.0001);assert r.setup is None

@pytest.mark.parametrize("mod",[oi_retest_r8,eth_oi_retest_r8])
def test_independent_wallet_execution_and_gap(mod):
    e=mod.Engine();t=1000*NS;qty=mod.LOT;price=1000.
    assert e.state["paper_account"]["wallet_usd"]==100.
    assert e.state["profile"]==mod.ID
    e.state["pending"]=[t,1,"entry"]
    e.book(t,[(price-0.1,5)],[(price,5)])
    p=e.state["position"];assert p["entry"]==price and p["stop"]==pytest.approx(995) and p["target"]==pytest.approx(1015)
    e.book(t+NS,[(1010.,5)],[(1010.1,5)])
    assert p["mfe_points"]==10 and p["tp_reached_pct"]==pytest.approx(100*10/15)
    e.retest.step(t,1,101,100,90);e.gap(t+2*NS,"test")
    assert e.retest.setup is None and p["gap"]
    e.book(t+3*NS,[(1001.,5)],[(1002.,5)])
    assert e.state["pending"][2]=="gap_recovery"
    e.book(t+3*NS+250000000,[(1001.,5)],[(1002.,5)])
    assert e.state["position"] is None and e.state["cool"]==t+303*NS+250000000
    assert e.state["paper_account"]["wallet_usd"]==pytest.approx(100+qty*(1-(1000+1001)*mod.FEE))
    with pytest.raises(ValueError):mod.Engine(dict(e.state,profile="R6"))
