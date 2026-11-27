"""ETH incident regression: normal ATR exit versus actual pre-liquidation."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_native_stop_edit_race import setup_bot

@pytest.mark.parametrize("side,mark",[("buy",59890.),("sell",60110.)])
@pytest.mark.parametrize("near_kind",["absent","not_crossed","crossed"])
def test_atr_not_mislabeled_liquidation(tmp_path,side,mark,near_kind):
    b,_=setup_bot(tmp_path,direction=side,preliq=True)
    d=1 if side=="buy" else -1
    near=None if near_kind=="absent" else mark-d*10 if near_kind=="not_crossed" else mark+d*5
    b.exchange_liq_stop=lambda *args:(near,near,.2)
    b.protect=lambda a:True
    calls=[]
    b.strategy_close=lambda a,r:calls.append(("normal",r))
    b.emergency_close=lambda a,r:calls.append(("emergency",r))
    b.reconcile(mark)
    assert calls==[("emergency","pre_liquidation_emergency_close")] if near_kind=="crossed" else calls==[("normal","atr_stop_reached")]
    b.db.close()

def test_atr_does_not_close_if_native_protection_not_verified(tmp_path):
    b,_=setup_bot(tmp_path,preliq=True)
    b.protect=lambda a:False
    b.strategy_close=lambda *a:pytest.fail("Unverified protection")
    b.handle_atr_or_preliq_cross(b.db.get("active"),59890.,None,"while_open")
    b.db.close()

def test_no_duplicate_close_on_flat_recheck(tmp_path):
    b,_=setup_bot(tmp_path,preliq=True)
    b.protect=lambda a:True
    b.exchange_position=lambda:{"size":0}
    b.matching_orders=lambda:[]
    b.strategy_close=lambda *a:pytest.fail("Already flat")
    b.handle_atr_or_preliq_cross(b.db.get("active"),59890.,None,"while_open")
    assert b.db.get("active") is None
    b.db.close()

def test_actual_preliq_cross_keeps_emergency_even_without_stop_verification(tmp_path):
    b,_=setup_bot(tmp_path,preliq=True)
    b.protect=lambda a:pytest.fail("Actual emergency must not wait for stop audit")
    calls=[]
    b.emergency_close=lambda a,r:calls.append(r)
    b.handle_atr_or_preliq_cross(b.db.get("active"),59890.,59950.,"after_fill")
    assert calls==["pre_liquidation_price_already_crossed_after_fill"]
    b.db.close()
