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

@pytest.mark.parametrize("reason,kind,label",[("external_close_verified","normal","EXTERNAL_CLOSE"),("liquidation_verified","liquidation","LIQUIDATION"),("native_stop_verified","normal","NATIVE_STOP")])
def test_verified_recovered_exit_restores_history(reason,kind,label):
    from lead_lag_fill_audit import apply_exit_proofs
    rows=[fill("1","buy",80000,"2026-12-04T06:40:00+00:00"),fill("2","sell",79900,"2026-12-04T06:41:00+00:00")]
    rows[1]["fill_type"]=kind
    if kind=="liquidation":rows[1]["liquidation_charge"]=.2
    p=dict(entry_cid="entry",entry_order_id="1",entry_fill_ids=["1"],closed_size=5,fills=[dict(rows[1])],reason=reason)
    cache={"BTC:entry":dict(order_id="1",state="closed",action="OPEN_LONG",side="buy",filled=5)}
    proofs=[(p,"OPEN_LONG",dict(product_id=2,client_order_id="entry",side="buy",size=5),0.)]
    owned={"1":"OPEN_LONG"};expected={"1":5}
    assert apply_exit_proofs(rows,owned,expected,proofs,cache,"BTC",2)==1
    result=analyze_fills(rows,owned,expected,0,0,.001)
    assert result["coverage_complete"] and result["closed_trades"]==1
    assert result["fills"][0]["attribution"]==label
    assert result["net_before_funding_usd"]==pytest.approx(-.936 if kind=="liquidation" else -.736)
    assert result["round_trips"][0]["liquidation_charges_usd"]==(.2 if kind=="liquidation" else 0.)

def test_recovered_exit_requires_exact_fresh_fill():
    from lead_lag_fill_audit import apply_exit_proofs
    rows=[fill("1","buy",80000,"2026-12-04T06:40:00+00:00"),fill("2","sell",80100,"2026-12-04T06:41:00+00:00")]
    p=dict(entry_cid="entry",entry_order_id="1",entry_fill_ids=["1"],closed_size=5,fills=[dict(rows[1],price=90000)],reason="external_close_verified")
    cache={"BTC:entry":dict(order_id="1",state="closed",action="OPEN_LONG",side="buy",filled=5)}
    with pytest.raises(ValueError,match="exit_proof_exit_fill_mismatch"):
        apply_exit_proofs(rows,{"1":"OPEN_LONG"},{"1":5},[(p,"OPEN_LONG",dict(product_id=2,client_order_id="entry",side="buy",size=5),0.)],cache,"BTC",2)
