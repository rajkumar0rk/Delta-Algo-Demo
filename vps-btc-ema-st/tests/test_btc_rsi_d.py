import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from btc_rsi_d import VersionD
from rsi_version_c import Bar,fee_stop
@pytest.mark.parametrize("d",[1,-1])
def test_stop_and_rounded_chandelier(d):
    e=VersionD(.5);e.refresh_atr(350.12)
    e.state["pending_entry"]=dict(side=d,signal=0,open_at=60,source="original")
    e.price(80000,60,minute_open=True);p=e.state["position"]
    assert p["stop"]==80000-d*1000
    e.price(80000+d*750,61);assert p["stop"]==fee_stop(80000,d,.5)
    e.price(80000+d*3000,62);assert p["stop"]==80000+d*1949.5
    old=p["stop"];e.refresh_atr(600);e.price(80000+d*3000,63);assert p["stop"]==old
    e.refresh_atr(200);e.price(80000+d*3000,64);assert p["stop"]==80000+d*2400
    e.price(p["stop"],65);assert e.events[-1]["entry_source"]=="original"
    assert e.events[-1]["reason"]=="trailing_sl"
def test_swing_before_original_and_one_trade():
    e=VersionD(.5)
    def submit(i,o,h,l,c,rsi=60,prev=60,ema4=79000):
        b=Bar(i*900,o,h,l,c)
        e.completed_minute(Bar(i*900+840,c,c,c,c),bar15=b,rsi=rsi,previous_rsi=prev,ema=79000,ema4=ema4,atr=150)
    submit(0,79900,80500,79500,80200,81,79)
    submit(1,80100,80120,79800,79900)
    submit(2,79900,80000,79800,79950)
    submit(3,79950,80200,79900,80000)
    submit(4,80000,80100,79900,80020)
    submit(5,80020,80100,79950,80050)
    submit(6,80050,80300,80050,80290)
    assert e.state["pending_entry"]["source"]=="swing-breakout"
    e.price(80290,6300,minute_open=True);assert e.state["position"]["entry_source"]=="swing-breakout"
    assert e.state["setup"] is None
