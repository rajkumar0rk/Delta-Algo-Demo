import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from eth_rsi_d import EthVersionD
from btc_rsi_d import VersionD
from rsi_version_c import Bar,fee_stop
from eth_rsi_d_runner import Indicators

@pytest.mark.parametrize("side",[1,-1])
def test_atr_risk_frozen_and_chandelier(side):
    e=EthVersionD(.05);e.refresh_atr(15.01)
    e.state["pending_entry"]=dict(side=side,signal=0,open_at=60,source="original")
    e.price(3000,60,minute_open=True);p=e.state["position"]
    assert p["quantity_eth"]==.05 and p["entry_atr"]==15.01
    assert p["stop"]==pytest.approx(3000-side*60.04)
    e.refresh_atr(30);assert p["initial_distance"]==pytest.approx(60.04)
    e.price(3000+side*45.03,61);e.price(3000+side*45.04,62)
    assert p["stop"]==fee_stop(3000,side,.05)
    e.refresh_atr(15.01);e.price(3000+side*180.13,63)
    assert p["stop"]==pytest.approx(3000+side*(180.13-45.05))
    old=p["stop"];e.refresh_atr(40);e.price(3000+side*180.13,64);assert p["stop"]==old
    e.refresh_atr(5);e.price(3000+side*180.13,65)
    assert p["stop"]==pytest.approx(3000+side*165.13)
    e.price(p["stop"],66)
    assert e.events[-1]["reason"]=="trailing_sl" and e.events[-1]["quantity_eth"]==.05
    with pytest.raises(ValueError):VersionD(.5,e.state,paper=True)

@pytest.mark.parametrize("side",[1,-1])
def test_entry_swing_and_original_priority(side):
    e=EthVersionD(.05)
    def submit(i,o,h,l,c,rsi=60,prev=60):
        if side==-1:o,h,l,c=6000-o,6000-l,6000-h,6000-c;rsi,prev=100-rsi,100-prev
        b=Bar(i*900,o,h,l,c)
        e.completed_minute(Bar(i*900+840,c,c,c,c),bar15=b,rsi=rsi,previous_rsi=prev,
            ema=2900 if side==1 else 3100,ema4=2900 if side==1 else 3100,atr=15)
    submit(0,2990,3050,2950,3020,81,79)
    submit(1,3010,3012,2980,2990)
    submit(2,2990,3000,2980,2995)
    submit(3,2995,3020,2990,3000)
    submit(4,3000,3010,2990,3002)
    submit(5,3002,3010,2995,3005)
    submit(6,3005,3030,3005,3029)
    assert e.state["pending_entry"]["source"]=="swing-breakout"
    assert e.state["pending_entry"]["side"]==side
    e.price(3029 if side==1 else 2971,6300,minute_open=True)
    assert e.state["position"]["entry_source"]=="swing-breakout"
    assert e.state["setup"] is None

def test_completed_four_hour_ema():
    h15=[Bar(i*900,3000,3010,2990,3000) for i in range(256)]
    h60=[Bar(i*3600,3000,3010,2990,3000) for i in range(256)]
    ind=Indicators(h15,h60,[],"ETH",True)
    assert ind.ema4_value==3000 and ind.atr_value==pytest.approx(20)
