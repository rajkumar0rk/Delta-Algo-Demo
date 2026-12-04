"""Offline paper-engine regressions: data loss cannot erase a committed exit."""
import importlib,sys,time
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
MODULES=[p+m for p in ("","eth_","xaut_") for m in ("oi_expansion","oi_retest_r8","flow_reversal_r19","flow_reversal_r23")]
NS=10**9
@pytest.mark.parametrize("name",MODULES)
def test_preserve_pending_exit_across_gap(name):
    m=importlib.import_module(name);e=m.Engine();t=time.time_ns()
    # All engines have a one-contract paper wallet. Use prices that fit every asset.
    b=[(999.,5.)];a=[(1000.,5.)]
    e.state["pending"]=[t,1,"entry"];e.book(t,b,a)
    assert e.state["position"]
    why="timeout" if "flow_reversal" in name else "stop"
    pending=[t+NS,-1,why];e.state["pending"]=pending
    e.gap(t+NS//2,"simulated_sequence_gap")
    assert e.state["pending"]==pending and e.state["position"]["gap"]
    e.gap(t+NS*3//4,"reconnect_retry")
    assert e.state["pending"]==pending
    e.book(t+NS,b,a)
    assert e.state["position"] is None
    assert any(x.get("kind")=="trade_closed" and x.get("reason")==why for x in e.events)
@pytest.mark.parametrize("name",MODULES)
def test_gap_cancels_pending_entry(name):
    e=importlib.import_module(name).Engine();t=time.time_ns()
    e.state["pending"]=[t+NS,1,"entry"];e.gap(t,"disconnect")
    assert e.state["pending"] is None and not e.state["position"]
