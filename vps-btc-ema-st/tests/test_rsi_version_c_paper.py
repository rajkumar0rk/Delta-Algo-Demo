import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rsi_version_c import VersionC,PAPER_CONFIG

def arm(e,side=1,at=60):
    e.state["pending_entry"]=dict(side=side,signal=0,open_at=at)

@pytest.mark.parametrize("side",[1,-1])
def test_fixed_lot_margin_and_fees(side):
    e=VersionC(.5,paper=True)
    arm(e,side)
    e.price(60000,60,minute_open=True)
    p=e.state["position"]
    assert p["contracts"]==5 and p["quantity_btc"]==.005
    assert p["initial_margin_usd"]==30
    assert p["reserve_before_fee_usd"]==70
    assert p["entry_fee_gst_usd"]==pytest.approx(.177)
    assert e.paper_snapshot(60000)["available_reserve_usd"]==pytest.approx(69.823)
    assert p["stop"]==60000-side*1000
    e.price(60000-side*1000,61)
    trade=e.events[-1]
    expected=-5-.177-(60000-side*1000)*.005*.00059
    assert trade["reason"]=="initial_sl"
    assert trade["net_pnl_usd"]==pytest.approx(expected)
    assert e.paper_snapshot()["wallet_usd"]==pytest.approx(100+expected)
    arm(e,side,120)
    e.price(70000,120,minute_open=True)
    assert e.state["position"]["contracts"]==5
    assert e.state["position"]["initial_margin_usd"]==35

def test_no_auto_topup_or_compound():
    e=VersionC(.5,paper=True)
    e.state["paper_account"]["wallet_usd"]=30
    arm(e)
    e.price(60000,60,minute_open=True)
    assert e.state["position"] is None
    assert e.events[-1]["reason"]=="insufficient_isolated_margin_and_fee"
    assert e.state["paper_account"]["wallet_usd"]==30
    e.state["paper_account"]["wallet_usd"]=200
    arm(e,at=120)
    e.price(60000,120,minute_open=True)
    assert e.state["position"]["contracts"]==5
    assert not PAPER_CONFIG["auto_margin_topup"] and not PAPER_CONFIG["compounding"]

def test_migration_only_when_flat_and_no_reset():
    old=VersionC(.5)
    arm(old)
    old.price(60000,60,minute_open=True)
    with pytest.raises(ValueError):VersionC(.5,old.state,paper=True)
    old.price(59000,61)
    e=VersionC(.5,old.state,paper=True)
    assert e.paper_snapshot()["wallet_usd"]==100
    arm(e,at=120)
    e.price(60000,120,minute_open=True)
    e.price(59000,121)
    restored=VersionC(.5,e.state,paper=True)
    assert restored.paper_snapshot()["wallet_usd"]<100
    with pytest.raises(ValueError):VersionC(.5,e.state)

def test_isolated_gap_cap_explicit():
    e=VersionC(.5,paper=True)
    arm(e)
    e.price(60000,60,minute_open=True)
    e.price(50000,61)
    assert e.events[-1]["isolated_loss_cap_applied"]
    assert e.paper_snapshot()["wallet_usd"]==pytest.approx(69.823)
    assert not e.paper_snapshot()["liquidation_verified"]
