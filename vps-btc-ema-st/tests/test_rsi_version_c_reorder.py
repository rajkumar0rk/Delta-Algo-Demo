import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rsi_version_c_runner import TradeReorder, MinuteStream, Journal
from rsi_version_c import VersionC

def test_out_of_order_within_window_preserves_minute_open_and_close():
    q=TradeReorder()
    assert q.push(103,120.3,120.5)=="accepted"
    assert q.push(101,119.9,120.6)=="accepted"
    assert q.push(102,120.1,120.7)=="accepted"
    assert list(q.ready(121.8))==[]
    assert list(q.ready(122.4))==[(101,119.9),(102,120.1),(103,120.3)]
    assert q.metrics()["reordered_trades"]==2
    assert q.metrics()["late_trades"]==0

def test_timeout_flush_equal_timestamp_and_late_refusal():
    q=TradeReorder()
    q.push(101,120,120.1);q.push(102,120,120.2)
    assert list(q.ready(122.1))==[(101,120),(102,120)]
    assert q.push(99,119.9,122.2)=="late"
    assert list(q.ready(124))==[]
    assert q.metrics()["late_trades"]==1
    assert q.push(90,110,122.2)=="late"
    assert q.push(0,122,122.2)=="invalid"

def test_late_beyond_window_preserves_position_and_cancels_setup(tmp_path):
    e=VersionC(.5,paper=True)
    e.state["pending_entry"]=dict(side=1,signal=0,open_at=60)
    e.price(60000,60,minute_open=True);e.price(60750,61)
    stop=e.state["position"]["stop"]
    e.state["setup"]=dict(side=-1,phase="pullback")
    j=Journal(tmp_path)
    runner=MinuteStream(e,j,None);runner.full=True
    runner.handle_late(120,115)
    assert e.state["setup"] is None
    assert e.state["position"]["stop"]==stop
    assert e.paper_snapshot()["config"]["contracts"]==5
    assert runner.ind is None and not runner.full
    j.close()

def test_no_duplicate_or_retroactive_fill_after_ordering():
    e=VersionC(.5,paper=True)
    e.state["pending_entry"]=dict(side=1,signal=0,open_at=60)
    q=TradeReorder()
    q.push(60010,60.2,60.3);q.push(60000,60.1,60.4)
    for i,(price,at) in enumerate(q.ready(62.3)):
        e.price(price,at,minute_open=i==0)
    assert e.state["position"]["entry"]==60000
    assert len([x for x in e.events if x["kind"]=="entry"])==1
