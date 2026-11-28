import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from eth_rsi import EthRSI,WilderATR
from rsi_version_c import Bar,fee_stop

def arm(e,side=1,atr=15):
    e.refresh_atr(atr)
    e.state["pending_entry"]=dict(side=side,signal=0,open_at=60)
    e.price(3000,60,minute_open=True)
    return e.state["position"]

@pytest.mark.parametrize("variant",["A","B","C"])
@pytest.mark.parametrize("side",[1,-1])
def test_eth_frozen_atr_and_exit_distances(variant,side):
    e=EthRSI(.05,variant);p=arm(e,side)
    assert p["entry_atr"]==15 and p["stop"]==3000-side*60
    assert p["quantity_eth"]==.05 and p["initial_margin_usd"]==15
    e.price(3000+side*45,61);assert p["stop"]==fee_stop(3000,side,.05)
    e.price(3000+side*180,62)
    assert p["trail_active"] and p["stop"]==3000+side*(135 if variant=="B" else 120)
    e.refresh_atr(30);old=p["stop"]
    assert p["stop"]==old
    e.refresh_atr(5)
    assert p["stop"]==3000+side*(165 if variant=="B" else 120)
    e.price(p["stop"],63)
    assert e.events[-1]["reason"]=="trailing_sl" and e.events[-1]["quantity_eth"]==.05

@pytest.mark.parametrize("variant",["A","B","C"])
def test_continuation_only_c_and_stop_priority(variant):
    e=EthRSI(.05,variant);p=arm(e)
    e.price(3200,61)
    prev=Bar(900,3200,3220,3170,3200);cur=Bar(1800,3190,3200,3150,3160)
    e.completed_minute(Bar(2640,3170,3170,3160,3160),bar15=cur,previous15=prev,atr=15)
    assert bool(e.state["pending_exit"])==(variant=="C")
    e.price(3160,2700,minute_open=True)
    if variant=="C":assert e.events[-1]["reason"]=="continuation_exit"
    else:assert e.state["position"] is not None

def test_atr_wilder_gap_and_freeze():
    a=WilderATR()
    for i in range(14):v=a.update(Bar(i*900,100,103,99,101))
    assert v==pytest.approx(4)
    assert a.update(Bar(12600,110,112,109,111))==pytest.approx(4.5)
    e=EthRSI(.05,"A");p=arm(e);e.refresh_atr(30);assert p["initial_distance"]==60
    with pytest.raises(ValueError):EthRSI(.05,"B",e.state)

def test_atr_required():
    e=EthRSI(.05,"C")
    e.state["pending_entry"]=dict(side=1,signal=0,open_at=60)
    e.price(3000,60,minute_open=True)
    assert e.state["position"] is None and e.paper_snapshot()["wallet_usd"]==100
