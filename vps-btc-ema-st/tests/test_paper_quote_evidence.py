import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from paper_quote_evidence import QuoteEvidence
from rsi_version_c import VersionC

def quote(q,at,bid,ask,size=10):
    return q.accept(dict(type="ob_l1",sy="BTCUSD",ts=at,bp=bid,ap=ask,bs=size,**{"as":size}),at+.1)

def test_actual_l1_shadow_roundtrip_does_not_modify_frozen_pnl():
    q=QuoteEvidence("BTCUSD");e=VersionC(.5,paper=True)
    quote(q,60,59999,60001)
    e.state["pending_entry"]=dict(side=1,signal=0,open_at=60)
    e.price(60000,60.2,minute_open=True)
    q.annotate(e,60.2);e.events.clear()
    quote(q,65,58998,59002)
    e.price(59000,65.2);net=e.events[-1]["net_pnl_usd"]
    q.annotate(e,65.2)
    x=e.events[-1]["quote_evidence"]
    assert x["status"]=="observed_l1_comparison" and x["quote_net_usd"]<x["trade_net_usd"]
    assert not x["actual_fill_verified"] and e.events[-1]["net_pnl_usd"]==net
def test_stale_future_and_insufficient_quote_rejected():
    q=QuoteEvidence("BTCUSD")
    quote(q,60,100,101,1)
    assert q.at(60.2,60.2,1,5,True) is None
    quote(q,61,100,101,10)
    assert q.at(60.9,61.2,1,5,True) is None
    assert q.at(64,64,1,5,True) is None
    assert q.at(61.2,61.2,1,5,True)["ask"]==101
