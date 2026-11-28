import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from btc_rsi import BtcRSI
from rsi_version_c import Bar,VersionC,fee_stop
from rsi_version_c_runner import Indicators,Journal

@pytest.mark.parametrize("variant",["A","B"])
@pytest.mark.parametrize("side",[1,-1])
def test_frozen_btc_exits(variant,side):
    e=BtcRSI(.5,variant);e.refresh_atr(350)
    e.state["pending_entry"]=dict(side=side,signal=0,open_at=60)
    e.price(80000,60,minute_open=True);p=e.state["position"]
    assert p["stop"]==80000-side*1000 and p["quantity_btc"]==.005
    e.price(80000+side*750,61)
    assert p["stop"]==fee_stop(80000,side,.5)
    e.price(80000+side*3000,62)
    assert p["stop"]==80000+side*(1950 if variant=="B" else 2000)
    old=p["stop"];e.refresh_atr(500);assert p["stop"]==old
    e.refresh_atr(200)
    assert p["stop"]==80000+side*(2400 if variant=="B" else 2000)
    e.price(p["stop"],63)
    assert e.events[-1]["reason"]=="trailing_sl"

@pytest.mark.parametrize("variant",["A","B"])
def test_no_continuation_and_no_cross_variant_journal(variant):
    e=BtcRSI(.5,variant);e.refresh_atr(350)
    e.state["pending_entry"]=dict(side=1,signal=0,open_at=60)
    e.price(80000,60,minute_open=True);e.price(83500,61)
    e.completed_minute(Bar(2640,83300,83400,83000,83100),
        bar15=Bar(1800,83400,83500,83000,83100),previous15=Bar(900,83500,83700,83200,83400),atr=350)
    assert e.state["pending_exit"] is None
    with pytest.raises(ValueError):BtcRSI(.5,"A" if variant=="B" else "B",e.state)
    with pytest.raises(ValueError):VersionC(.5,e.state,paper=True)

def test_btc_atr_warmup():
    h15=[Bar(i*900,80000,80175,79825,80000) for i in range(256)]
    h60=[Bar(i*3600,80000,80175,79825,80000) for i in range(256)]
    ind=Indicators(h15,h60,[],"BTC",True)
    assert ind.atr_value==pytest.approx(350)
