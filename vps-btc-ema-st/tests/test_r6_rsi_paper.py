import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from oi_expansion_r6_rsi import Engine,NS
from r6_rsi_runner import wilder_rsi,rest_quote
def test_closed_rsi_and_incomplete_candles():
    end=300*900;rows=[dict(time=t,close=100+i) for i,t in enumerate(range(end-250*900,end,900))]
    assert wilder_rsi(rows+[dict(time=end,close=1)],end)==100
    assert wilder_rsi([dict(time=r["time"],close=500-i) for i,r in enumerate(rows)],end)==0
    with pytest.raises(ValueError):wilder_rsi(rows[1:],end)
def test_failover_preserves_position_and_exit():
    e=Engine();t=1800*NS;e.rsi=50;e.rsi_end=1800;e.state["pending"]=[t,1,"entry"]
    e.book(t,[(60000.,5)],[(60000.5,5)],"primary")
    assert e.state["position"]
    e.book(t+NS,[(60001.,5)],[(60001.5,5)],"backup")
    assert e.state["position"] and e.state["pending"] is None
    e.book(t+2*NS,[(59690.,5)],[(59691.,5)],"rest",False)
    assert e.state["pending"][2]=="stop"
    e.gap(t+3*NS,"all_down")
    assert e.state["pending"][2]=="stop"
    e.book(t+4*NS,[(60000.,5)],[(60001.,5)],"primary")
    assert e.state["position"] is None and e.events[-1]["reason"]=="stop"
def test_protection_loss_and_no_rest_entries():
    e=Engine();t=1800*NS;e.rsi=50;e.rsi_end=1800;e.state["pending"]=[t,1,"entry"]
    e.book(t,[(60000.,5)],[(60000.5,5)],"rest",False)
    assert e.state["position"] is None
    e.state["pending"]=[t+NS,1,"entry"];e.book(t+NS,[(60000.,5)],[(60000.5,5)],"primary")
    # Switching source cancels pending entry; start it on the new source.
    e.state["pending"]=[t+2*NS,1,"entry"];e.book(t+2*NS,[(60000.,5)],[(60000.5,5)],"primary")
    assert e.state["position"]
    e.protection_lost(t+8*NS,"test")
    assert e.state["pending"][2]=="emergency_protection_lost"
    e.book(t+9*NS,[(60001.,5)],[(60002.,5)],"rest",False)
    assert e.state["position"] is None
def test_rest_quote_rejects_stale():
    q=dict(symbol="BTCUSD",timestamp=1000,quotes=dict(best_bid=60000,best_ask=60001,bid_size=10,ask_size=10))
    assert rest_quote(q,1001)[2]==[(60000.,10.)]
    with pytest.raises(ValueError):rest_quote(q,1003)
