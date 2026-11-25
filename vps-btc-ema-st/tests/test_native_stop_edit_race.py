"""Native Demo stop edit race regression: retain verified protection, never guess.

Synthetic Delta-only responses. NO exchange writes or external API calls.
"""
from __future__ import annotations

import time
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bot import Bot
from delta import DeltaError


def setup_bot(tmp_path, direction="buy", preliq=False):
    cfg=SimpleNamespace(asset="BTC",market="futures",trading=True,
       futures_paper=False,mode="demo",state_dir=tmp_path,symbol="BTCUSD",
       base_url="https://cdn-ind.testnet.deltaex.org",key="synthetic",secret="synthetic",
       margin_mode="portfolio",preliq_enabled=preliq,
       futures_strategy_profile="ema20_st_1h_100_50",poll=3,staleness=15)
    b=Bot(cfg)
    b.pid=27;b.tick=.5;b.value=.001
    long=direction=="buy"
    old=59900. if long else 60100.
    active=dict(side=direction,size=10 if long else -10,
        entry=60000.,stop=old,initial_stop=old,strategy_atr_stop=old,
        best=60100. if long else 59900.,trail_active=True,stop_id=455,
        pm_equity_at_entry=100.)
    b.db.set("active",active)
    order=dict(id=455,product_id=27,size=10,side="sell" if long else "buy",
        stop_order_type="stop_loss_order",stop_trigger_method="mark_price",
        reduce_only=True,stop_price=str(old))
    b.exchange_position=lambda:{"size":active["size"],"entry_price":"60000"}
    b.matching_orders=lambda:[order]
    b.demo_execution_snapshot=lambda:(60100.,60100.) if long else (59900.,59900.)
    return b,order


def test_immediate_execution_rejection_keeps_verified_original_stop_and_runs(tmp_path):
    b,order=setup_bot(tmp_path)
    calls=[]
    def rejected(pid,oid,price):
        calls.append(price)
        raise DeltaError('HTTP 400 {"error":{"code":"immediate_execution_stop_order"}}')
    b.delta.edit_stop=rejected
    b.emergency_close=lambda *a:pytest.fail("Must retain verified native stop")
    b.strategy_close=lambda *a:pytest.fail("No stop was touched")
    b.manage_stop(60100.)
    assert calls==[60050.]
    assert b.db.get("active")["stop"]==59900.
    assert order["stop_price"]=="59900.0"
    assert b.db.get("halted") is None
    assert b.db.get("exit_pending") is None
    assert b.db.get("active")["stop_amendment_backoff_until"]>time.time()
    assert any(x["kind"]=="native_stop_edit_deferred" for x in b.db.latest_events(8))
    b.manage_stop(60100.)
    assert calls==[60050.], "8s cooldown avoids rejection loops"
    b.db.close()


def test_short_immediate_rejection_keeps_verified_buy_stop(tmp_path):
    b,order=setup_bot(tmp_path,direction="sell")
    b.delta.edit_stop=lambda *a:(_ for _ in ()).throw(
        DeltaError("HTTP 400 immediate_execution_stop_order"))
    b.emergency_close=lambda *a:pytest.fail("Original verified stop exists")
    b.manage_stop(59900.)
    assert b.db.get("active")["stop"]==60100.
    assert b.db.get("halted") is None
    assert order["side"]=="buy"
    b.db.close()


def test_pre_edit_fresh_mark_too_close_defer_without_put(tmp_path):
    b,_=setup_bot(tmp_path)
    b.demo_execution_snapshot=lambda:(60051.,60051.)
    b.delta.edit_stop=lambda *a:pytest.fail("Too-close stop must not be submitted")
    b.emergency_close=lambda *a:pytest.fail("Existing protected order is valid")
    b.manage_stop(60100.)
    assert b.db.get("active")["stop"]==59900.
    assert b.db.get("halted") is None
    assert b.db.get("active")["stop_amendment_backoff_until"]>time.time()
    b.db.close()


def test_pre_edit_trailing_target_crossed_triggers_normal_one_time_exit(tmp_path):
    b,_=setup_bot(tmp_path)
    b.demo_execution_snapshot=lambda:(60047.,60047.)
    closes=[]
    b.strategy_close=lambda active,reason:closes.append(reason)
    b.emergency_close=lambda *a:pytest.fail("Not a lost protective order")
    b.delta.edit_stop=lambda *a:pytest.fail("Do not submit an already-triggered amendment")
    b.manage_stop(60100.)
    assert closes==["trailing_stop_reached_before_edit"]
    b.db.close()


def test_rejected_target_crossed_while_old_stop_still_verified_closes_normally(tmp_path):
    b,_=setup_bot(tmp_path)
    marks=iter([(60100.,60100.),(60047.,60047.)])
    b.demo_execution_snapshot=lambda:next(marks)
    b.delta.edit_stop=lambda *a:(_ for _ in ()).throw(
        DeltaError('HTTP 400 immediate_execution_stop_order'))
    closed=[]
    b.strategy_close=lambda active,reason:closed.append(reason)
    b.emergency_close=lambda *a:pytest.fail("Native order still verified, long still > old SL")
    b.manage_stop(60100.)
    assert closed==["trailing_stop_reached_on_edit_rejection"]
    assert b.db.get("halted") is None
    b.db.close()


def test_unverified_native_stop_after_rejection_keeps_emergency_close(tmp_path):
    b,order=setup_bot(tmp_path)
    def reject_and_remove(*a):
        b.matching_orders=lambda:[]
        raise DeltaError("HTTP 400 immediate_execution_stop_order")
    b.delta.edit_stop=reject_and_remove
    reasons=[]
    b.emergency_close=lambda active,reason:reasons.append(reason)
    b.manage_stop(60100.)
    assert reasons==["could_not_confirm_pre_liquidation_stop_edit"]
    assert any(e["kind"]=="protective_stop_tighten_unverified"
               for e in b.db.latest_events(6))
    b.db.close()


def test_unsafe_wrong_id_and_late_partial_position_never_bypass_emergency(tmp_path):
    b,order=setup_bot(tmp_path)
    def reject_then_replace(*a):
        # The FIRST protect() sees ID=455. The post-PUT authenticated read
        # must refuse an unrelated ID=99 even if stop fields are otherwise same.
        order["id"]=99
        raise DeltaError("HTTP 400 immediate_execution_stop_order")
    b.delta.edit_stop=reject_then_replace
    emergencies=[]
    b.emergency_close=lambda active,reason:emergencies.append(reason)
    b.manage_stop(60100.)
    assert emergencies==["could_not_confirm_pre_liquidation_stop_edit"]
    b.db.close()


def test_accepted_stop_edit_requires_exchange_verification(tmp_path):
    b,order=setup_bot(tmp_path)
    edits=[]
    def accepted(pid,oid,price):
        edits.append((pid,oid,price))
        order["stop_price"]=str(price)
        return {"id":oid}
    b.delta.edit_stop=accepted
    b.manage_stop(60100.)
    assert edits==[(27,455,60050.)]
    assert b.db.get("active")["stop"]==60050.
    assert b.db.get("halted") is None
    assert "stop_last_edit_at" in b.db.get("active")
    b.db.close()


def test_ambiguous_timeout_but_target_exchange_verified_is_success(tmp_path):
    b,order=setup_bot(tmp_path)
    def applied_then_timeout(pid,oid,price):
        order["stop_price"]=str(price)
        raise DeltaError("Transport outcome unclear: timeout")
    b.delta.edit_stop=applied_then_timeout
    b.emergency_close=lambda *a:pytest.fail("Stop is confirmed at target")
    b.manage_stop(60100.)
    assert b.db.get("active")["stop"]==60050.
    assert b.db.get("halted") is None
    b.db.close()


def test_unconfirmed_successful_put_keeps_fail_closed_behavior(tmp_path,monkeypatch):
    b,_=setup_bot(tmp_path)
    b.delta.edit_stop=lambda *a:{"id":455}
    monkeypatch.setattr("bot.time.sleep",lambda *_:None)
    reasons=[]
    b.emergency_close=lambda active,reason:reasons.append(reason)
    b.manage_stop(60100.)
    assert reasons==["could_not_confirm_pre_liquidation_stop_edit"]
    b.db.close()


def test_native_stop_fills_during_edit_no_duplicate_close(tmp_path):
    b,order=setup_bot(tmp_path)
    b.delta.edit_stop=lambda *a:None
    b.exchange_position=lambda:{"size":0}
    b.delta.cancel_order=lambda *a:None
    # Flat reconciliation expects a currently held stop order, then clears
    # the bot state with no market close.
    closes=[]
    b.emergency_close=lambda *a:closes.append("emergency")
    b.strategy_close=lambda *a:closes.append("normal")
    b.manage_stop(60100.)
    assert closes==[]
    assert b.db.get("active") is None
    assert b.db.get("exit_pending") is None
    b.db.close()


def test_critical_preliquidation_edit_must_still_emergency_close(tmp_path):
    b,order=setup_bot(tmp_path,preliq=True)
    b.db.set("active",{**b.db.get("active"),
        "best":60010.,"trail_active":False,"preliq_stop":59960.})
    b.demo_execution_snapshot=lambda:(59961.,59961.)
    b.delta.edit_stop=lambda *a:pytest.fail("Critical unsafe stop PUT forbidden")
    emergencies=[]
    b.emergency_close=lambda active,reason:emergencies.append(reason)
    b.manage_stop(60010.)
    assert emergencies==["native_preliq_stop_too_close_to_demo_mark"]
    b.db.close()


def test_failed_fresh_demo_ticker_before_edit_is_emergency(tmp_path):
    b,_=setup_bot(tmp_path)
    b.demo_execution_snapshot=lambda:(_ for _ in ()).throw(DeltaError("HTTP 502"))
    b.delta.edit_stop=lambda *a:pytest.fail("No unverified Demo stop PUT")
    emergencies=[]
    b.emergency_close=lambda active,reason:emergencies.append(reason)
    b.manage_stop(60100.)
    assert emergencies==["cannot_verify_demo_mark_before_native_stop_edit"]
    b.db.close()


def test_existing_stop_identity_cannot_be_silently_replaced(tmp_path):
    b,order=setup_bot(tmp_path)
    order["id"]=99
    emergencies=[]
    b.emergency_close=lambda active,reason:emergencies.append(reason)
    b.delta.edit_stop=lambda *a:pytest.fail("Cannot edit a foreign stop order")
    b.manage_stop(60100.)
    assert emergencies==["native_stop_order_identity_changed"]
    assert b.db.get("active")["stop_id"]==455
    b.db.close()


def test_delayed_touch_after_deferred_amendment_is_normal_exit(tmp_path):
    b,_=setup_bot(tmp_path)
    b.delta.edit_stop=lambda *a:(_ for _ in ()).throw(
        DeltaError("HTTP 400 immediate_execution_stop_order"))
    b.manage_stop(60100.)
    b.demo_execution_snapshot=lambda:(60045.,60045.)
    exits=[]
    b.strategy_close=lambda active,reason:exits.append(reason)
    b.emergency_close=lambda *a:pytest.fail("Original stop protects until normal exit")
    b.manage_stop(60045.)
    assert exits==["trailing_stop_reached_before_amendment"]
    assert b.db.get("halted") is None
    b.db.close()


def test_disappeared_stop_with_already_flat_position_never_sends_close(tmp_path):
    b,_=setup_bot(tmp_path)
    b.matching_orders=lambda:[]
    b.exchange_position=lambda:{"size":0}
    b.emergency_close=lambda *a:pytest.fail("Already flat: no duplicate close")
    assert b.protect(b.db.get("active")) is False
    assert b.db.get("halted") is None
    b.reconcile(60000.)
    assert b.db.get("active") is None
    assert b.db.get("exit_pending") is None
    b.db.close()


def test_disappeared_stop_with_confirmed_exposure_retains_emergency(tmp_path):
    b,_=setup_bot(tmp_path)
    b.matching_orders=lambda:[]
    reasons=[]
    b.emergency_close=lambda active,reason:reasons.append(reason)
    assert b.protect(b.db.get("active")) is False
    assert reasons==["protective_stop_disappeared"]
    b.db.close()


def test_disappeared_stop_with_changed_position_does_not_close_foreign_size(tmp_path):
    b,_=setup_bot(tmp_path)
    b.matching_orders=lambda:[]
    b.exchange_position=lambda:{"size":11}
    b.emergency_close=lambda *a:pytest.fail("Changed position must fail closed")
    with pytest.raises(RuntimeError):
        b.protect(b.db.get("active"))
    assert b.db.get("halted")
    b.db.close()
