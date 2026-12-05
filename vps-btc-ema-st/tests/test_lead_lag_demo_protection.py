import pytest
from lead_lag_demo_protection import demo_provisional_stop
from preliq import pre_liq_stop,stop_crossed
from lead_lag_auto_recovery import reviewed_stop_defect,REVIEWED_STOP_DEFECTS
import sqlite3

@pytest.mark.parametrize("asset,entry,mark,side,maintenance,tick,actual",[
    ("BTC",43968.,43927.00578126,"sell",.25,.1,48254.88),
    ("ETH",1398.95,1399.47838029,"buy",.5,.05,1266.04975),
    ("BTC",80000.,80000.,"buy",.25,.1,72200.),
    ("ETH",2000.,2000.,"sell",.5,.05,2190.),
])
def test_conservative_provisional_stop_against_actual(asset,entry,mark,side,maintenance,tick,actual):
    stop,diag=demo_provisional_stop(asset,entry,mark,side,10,maintenance,tick)
    required=pre_liq_stop(side,actual,1 if asset=="BTC" else .2,tick)
    assert stop>=required if side=="buy" else stop<=required
    assert not stop_crossed(side,mark,stop)
    assert diag["additional_cushion"]>0

def test_crossed_mark_refused():
    stop,_=demo_provisional_stop("BTC",50000,42000,"buy",10,.25,.1)
    assert stop_crossed("buy",42000,stop)

@pytest.mark.parametrize("asset",["BTC","ETH"])
def test_reviewed_rearm_exact_scope(asset):
    db=sqlite3.connect(":memory:")
    db.execute("CREATE TABLE intents(action,status,created)")
    e=REVIEWED_STOP_DEFECTS[asset]
    db.execute("INSERT INTO intents VALUES(?,?,?)",(e["action"],"reconciled",e["close_from"]+.5))
    failure=dict(e,reason="native_stop_outside_required_buffer")
    assert reviewed_stop_defect(asset,db,"protective_stop_unverified",failure)
    assert not reviewed_stop_defect(asset,db,"liquidation_verified",failure)
    assert not reviewed_stop_defect(asset,db,"protective_stop_unverified",dict(failure,at=e["at"]+1))
    db.execute("INSERT INTO intents VALUES(?,?,?)",(e["action"],"reconciled",e["close_to"]+1))
    assert not reviewed_stop_defect(asset,db,"protective_stop_unverified",failure)
