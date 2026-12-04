import pytest
from lead_lag_fill_audit import analyze_fills,fetch_fills
from dashboard_subaccount1 import snapshot
import json

def fill(oid,side,price,stamp):
    return dict(order_id=oid,fill_id=oid,side=side,size=5.,price=price,commission=.1,liquidation_charge=0.,created_at=stamp,fill_type="normal")

def test_owned_fills_only():
    rows=[fill("1","buy",80000,"2026-12-04T06:40:00+00:00"),fill("2","sell",80100,"2026-12-04T06:41:00+00:00")]
    r=analyze_fills(rows,{"1":"OPEN_LONG","2":"CLOSE_LONG"},{"1":5,"2":5},0,0,.001)
    assert r["actual_fills_verified"] and r["closed_trades"]==1
    assert r["net_before_funding_usd"]==pytest.approx(.264)
    assert "order_id" not in r["fills"][0]
    assert analyze_fills(rows,{"1":"OPEN_LONG"},{"1":5},0,0,.001)["net_before_funding_usd"] is None
    assert not analyze_fills(rows,{"1":"OPEN_LONG","2":"CLOSE_LONG"},{"1":5,"2":5},0,5,.001)["coverage_complete"]

def test_no_fill_is_not_verified_trade():
    r=analyze_fills([],{}, {},0,0,.001)
    assert r["coverage_complete"] and not r["actual_fills_verified"] and r["closed_trades"]==0
    assert not analyze_fills([],{"1":"OPEN_LONG"},{"1":5},0,0,.001)["coverage_complete"]

def test_stale_health_never_green(tmp_path):
    state=tmp_path/"shared/lead-lag-subaccount1";state.mkdir(parents=True)
    (state/"health.json").write_text(json.dumps(dict(at=10,mode="demo",order_writing_enabled=True,lanes={"BTC":{"status":"monitoring"}})))
    (state/"fill-audit.json").write_text(json.dumps(dict(checked_at=10,schema=1,mode="demo",identity_verified=True,account_equity_usd=100,lanes={"BTC":{"status":"checked"}})))
    assert snapshot(tmp_path,True,12)["order_writing_enabled"]
    assert not snapshot(tmp_path,True,200)["audit_fresh"]
    assert snapshot(tmp_path,True,200)["account_equity_usd"] is None
    assert not snapshot(tmp_path,False,12)["order_writing_enabled"]
