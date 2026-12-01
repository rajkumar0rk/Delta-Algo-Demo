import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from r6_execution_timing import book_timestamp,decision_evidence,NS
from oi_book import BadBook
from oi_expansion import Engine
T=1796000000*NS
def test_timestamp_never_refreshes_stale_message():
    assert book_timestamp({"ts":T//1000},T+100_000_000,T+200_000_000)==T
    with pytest.raises(BadBook,match="stale_exchange"):book_timestamp({"ts":T//1000},T+6*NS,T+6*NS)
    with pytest.raises(BadBook,match="stale_local"):book_timestamp({"ts":T//1000},T,T+3*NS)
    with pytest.raises(BadBook):book_timestamp({},T,T)
    with pytest.raises(BadBook,match="clock_skew"):book_timestamp({"ts":(T+2*NS)//1000},T,T)
def test_evidence_does_not_change_pending_execution_time():
    e=Engine();e.state["pending"]=[T+250_000_000,1,"entry"]
    e.event("entry_requested",side=1)
    decision_evidence(e,e.events,T,T,T+1_000_000,1)
    assert e.state["pending"][0]==T+250_000_000
    e.events.clear();e.book(T+300_000_000,[(59999.,5)],[(60000.,5)])
    decision_evidence(e,e.events,T+300_000_000,T+290_000_000,T+301_000_000,2)
    event=e.events[0];assert event["kind"]=="entry"
    assert event["timing"]["observed_trigger_to_fill_ms"]==300
    assert event["timing"]["eligible_to_fill_ms"]==50
    assert e.state["position"]["entry"]==60000.
