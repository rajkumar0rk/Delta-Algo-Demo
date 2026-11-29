import sys,pytest,threading,time,copy
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rsi_version_c import VersionC
from rsi_version_c_runner import MinuteStream
from paper_quote_evidence import QuoteEvidence
from paper_fast_stop import gap_quote_stop
from async_paper_journal import AsyncPaperJournal

@pytest.mark.parametrize("side",[1,-1])
def test_gap_stop_executable_quote_only(side):
    e=VersionC(.5,paper=True)
    e.state["pending_entry"]=dict(side=side,signal=0,open_at=60)
    e.price(60000,60,minute_open=True)
    j=SimpleNamespace(save=lambda *_:None)
    r=MinuteStream(e,j,None);r.last_ts=61;r.quote_evidence=QuoteEvidence("BTCUSD")
    def quote(at,size,bid,ask):
        assert r.quote_evidence.accept(dict(type="ob_l1",sy="BTCUSD",ts=at,bp=bid,ap=ask,bs=size,**{"as":size}),at+.1)
    bid,ask=(58999,59001) if side==1 else (60999,61001)
    quote(62,1,bid,ask)
    assert not gap_quote_stop(e,r,62.1)
    quote(63,10,bid,ask)
    assert not gap_quote_stop(e,r,66)
    assert gap_quote_stop(e,r,63.2)
    assert not e.state["position"] and r.risk_hold_until==120
    assert any(x["kind"]=="quote_stop_during_trade_gap" and x["source"]=="executable_l1_gap" for x in e.events)

def test_telemetry_coalesced_never_overwrites_critical_state(tmp_path):
    saved=[];entered=threading.Event();release=threading.Event()
    class Slow:
        def __init__(self,path):self.saved={"stop":1}
        def save(self,e,hb):
            if hb and hb.get("slow"):entered.set();assert release.wait(2)
            self.saved=copy.deepcopy(e.state);saved.append((self.saved,hb))
        def close(self):pass
    j=AsyncPaperJournal(tmp_path,factory=Slow);e=SimpleNamespace(state={"stop":1},events=[])
    j.save(e,{"slow":True});assert entered.wait(1)
    for i in range(20):j.save(e,{"tick":i})
    assert j.metrics()["telemetry_coalesced"]>=19
    e.state={"stop":2};e.events=[{"kind":"stop_updated"}]
    timer=threading.Timer(.05,release.set);timer.start()
    j.save(e,{"stop":2});timer.join();j.close()
    assert saved[-1]==({"stop":2},{"stop":2}) and j.saved=={"stop":2}
    assert j.metrics()["durable_commits"]==1
