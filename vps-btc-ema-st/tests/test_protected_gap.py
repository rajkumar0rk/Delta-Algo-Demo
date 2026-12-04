"""Recovery regression: keep valid exits, no synthetic entries or outage fills."""
import importlib
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protected_gap import apply_rest_quote, parse_rest_quote, NS

CASES = [(prefix+name, px) for prefix, px in (("", 80000), ("eth_", 2000), ("xaut_", 3000))
         for name in ("oi_expansion", "oi_retest_r8")]
T = 1800000000*NS + 100*NS

def book(price):
    return [(price-0.1, 10)], [(price+0.1, 10)]

def opened(module, px, side=1):
    e = importlib.import_module(module).Engine()
    e.protected_gap_recovery = True
    e.state["pending"] = [T, side, "entry"]
    e.book(T, *book(px))
    assert e.state["position"] is not None
    return e

@pytest.mark.parametrize("module,px", CASES)
@pytest.mark.parametrize("side", [1,-1])
def test_short_gap_keeps_protected_position(module, px, side):
    e = opened(module, px, side)
    e.gap(T+NS, "temporary_relay_loss")
    e.book(T+2*NS, *book(px))
    assert e.state["position"] is not None
    assert e.state["pending"] is None
    assert e.state["position"]["gap"]
    assert len(e.rows) == 1

@pytest.mark.parametrize("module,px", CASES)
@pytest.mark.parametrize("side", [1,-1])
def test_rest_stop_and_exit_intent_survive_gap(module, px, side):
    e = opened(module, px, side)
    e.gap(T+NS, "relay_loss")
    adverse = px*(1-side*.01)
    q = (T+2*NS, T+2*NS, *book(adverse))
    assert apply_rest_quote(e, q, T+2*NS)
    assert not e.rows and e.last is None
    assert e.state["pending"][2] == "stop"
    pending = list(e.state["pending"])
    e.gap(T+2*NS+100, "reconnect")
    assert e.state["pending"] == pending
    assert apply_rest_quote(e, (T+3*NS,T+3*NS,*book(adverse)),T+3*NS)
    assert e.state["position"] is None
    event = next(x for x in e.events if x["kind"] == "trade_closed")
    assert event["reason"] == "stop" and event["execution_source"] == "rest_exit_only"
    assert event["sequence_verified"] is False

@pytest.mark.parametrize("module,px", CASES)
def test_prolonged_loss_emergency_and_stale_rejection(module, px):
    e = opened(module, px)
    e.gap(T+NS, "relay_loss")
    assert not apply_rest_quote(e,(T+NS,T+NS,*book(px)),T+4*NS)
    assert e.state["position"] is not None
    e.book(T+7*NS,*book(px))
    assert e.state["pending"][2] == "emergency_protection_lost"
    e.book(T+8*NS,*book(px))
    assert e.state["position"] is None

@pytest.mark.parametrize("module,px", CASES)
def test_rest_cannot_enter_flat_wallet(module, px):
    e = importlib.import_module(module).Engine()
    e.protected_gap_recovery = True
    e.state["pending"] = [T,1,"entry"]
    assert not apply_rest_quote(e,(T,T,*book(px)),T)
    e.gap(T,"relay_loss")
    assert e.state["pending"] is None
    assert e.state["position"] is None

def test_rest_quote_validation_and_exact_symbol():
    q=dict(symbol="BTCUSD",timestamp=T//1000,quotes=dict(best_bid="79999",best_ask="80001",bid_size="2",ask_size="3"))
    assert parse_rest_quote(q,"BTCUSD",T)[2]==[(79999.,2.)]
    with pytest.raises(ValueError):parse_rest_quote(q,"ETHUSD",T)
    with pytest.raises(ValueError):parse_rest_quote(q,"BTCUSD",T+3*NS)
    with pytest.raises(ValueError):parse_rest_quote(dict(q,quotes=dict(q["quotes"],bid_size="nan")),"BTCUSD",T)

@pytest.mark.parametrize("runner", ["grouped_l2_runner.py", "xaut_l2_runner.py"])
def test_cli_namespace_not_rebound_by_book_levels(runner):
    import ast
    tree = ast.parse((Path(__file__).resolve().parents[1] / runner).read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    stores = [n for n in ast.walk(main) if isinstance(n, ast.Name) and n.id == "a" and isinstance(n.ctx, ast.Store)]
    assert len(stores) == 1, "CLI namespace must not be overwritten by market data"
