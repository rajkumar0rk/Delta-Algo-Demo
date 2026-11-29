import sys,pytest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rsi_version_c import VersionC
from rsi_version_c_runner import MinuteStream,bind_runtime_identity
from paper_fast_stop import immediate_stop
from btc_rsi_d import VersionD

class Journal:
    def __init__(self):self.count=0
    def save(self,e,hb=None):self.count+=1

@pytest.mark.parametrize("side",[1,-1])
def test_fast_stop_closes_only_existing_position(side):
    e=VersionC(.5,paper=True)
    e.state["pending_entry"]=dict(side=side,signal=0,open_at=60)
    e.price(60000,60,minute_open=True)
    j=Journal();r=MinuteStream(e,j,None);r.last_ts=62
    assert not immediate_stop(e,r,60000-side*1001,61,63)
    assert not immediate_stop(e,r,60000-side*1001,63,70)
    assert immediate_stop(e,r,60000-side*1001,63,63.1)
    assert e.state["position"] is None and r.risk_hold_until==120 and j.count==1
    assert not immediate_stop(e,r,60000-side*1002,64,64.1)
    assert len([x for x in e.events if x["kind"]=="trade_closed"])==1

def test_legacy_runtime_identity():
    e=SimpleNamespace()
    bind_runtime_identity(e,"BTC","C")
    assert e.asset=="BTC" and e.variant=="C"
    with pytest.raises(ValueError):bind_runtime_identity(e,"ETH","C")

def test_d_busy_guard_blocks_original_breakout(monkeypatch):
    from rsi_version_c import Bar
    monkeypatch.setenv("DELTA_D_BUSY_GUARD","1")
    e=VersionD(.5,paper=True)
    e.state["setup"]=dict(side=1,signal=900,high=80100,low=79700,level=80100,phase="breakout",pullback=1800)
    e.completed_minute(Bar(1800,80090,80130,80080,80120),ema=79000,busy=True)
    assert e.state["setup"]["phase"]=="original_rejected"
