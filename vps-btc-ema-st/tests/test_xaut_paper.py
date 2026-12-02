import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import xaut_oi_expansion as r6,xaut_oi_retest_r8 as r8,xaut_flow_reversal_r19 as r19,xaut_flow_reversal_r23 as r23,xaut_lead_lag as lead
from xaut_l2_runner import LANES
from oi_expansion import signal as btc_signal
from xaut_contract import LOT,FEE,INTERVAL
def test_xaut_identity_and_costs():
    assert len({id for id,_ in LANES})==4
    for mod in (r6,r8,r19,r23):
        assert mod.CONFIG["quantity_xaut"]==LOT and mod.CONFIG["leverage"]==1
        assert mod.CONFIG["profile"].startswith("XAUT-")
    assert r6.INTERVAL==r8.INTERVAL==r19.INTERVAL==INTERVAL*10**9
    assert r6.FEE==r8.FEE==r19.FEE==FEE
    assert lead.CONFIG["quantity_xaut"]==.005
def test_r6_percentage_signal_preserved():
    t=1000*r6.NS;rows=[(t-i*15*r6.NS,100.) for i in range(40,-1,-1)]
    rows[-1]=(t,101.);ois=[(t-600*r6.NS,100),(t-10*r6.NS,101)]
    assert r6.signal(rows,ois,t)==btc_signal(rows,ois,t)==1
@pytest.mark.parametrize("mod",[r6,r8])
def test_entry_exit_fee(mod):
    e=mod.Engine();t=1000*mod.NS
    e.state["pending"]=[t,1,"entry"];e.book(t,[(3500.,10)],[(3500.01,10)])
    p=e.state["position"];assert p["quantity_xaut"]==.001
    assert p["next_funding"]==14400*mod.NS
    e.book(t+mod.NS,[(3555.,10)],[(3555.01,10)])
    assert e.state["pending"][2]=="target"
    e.book(t+mod.NS+250000000,[(3555.,10)],[(3555.01,10)])
    assert e.state["position"] is None
    assert e.state["paper_account"]["wallet_usd"]==pytest.approx(100+(3555.-3500.01)*LOT-(3555.+3500.01)*LOT*FEE)
def test_lead_independent_wallets(tmp_path):
    l=lead.LeadLagLedger(tmp_path/"lead.sqlite3",100.)
    assert all(l.lane(id)["config"]==dict(capital=100.,leverage=10.,qty=.005,contracts=5) for id in lead.LANES)
    l.close()
