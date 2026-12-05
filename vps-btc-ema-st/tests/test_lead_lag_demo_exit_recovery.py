import json
from types import SimpleNamespace
import pytest
import lead_lag_exit_recovery as recovery
from lead_lag_demo_orders import DEMO,SafetyError
from lead_lag_demo_service import Lane

def test_missing_liquidation_field_uses_matching_margined_position():
    api=SimpleNamespace(account_positions=lambda:[dict(product_id=2,size=-5,entry_price="45051",liquidation_price="49200")])
    assert recovery.actual_liquidation(api,dict(size=-5),2,45051.,"sell")==49200.
    with pytest.raises(SafetyError):recovery.actual_liquidation(api,dict(size=-4),2,45051.,"sell")
    with pytest.raises(SafetyError):recovery.actual_liquidation(api,dict(size=-5),3,45051.,"sell")

def make_lane(tmp_path,monkeypatch,kind="liquidation",extra=False):
    opening=dict(id=20,client_order_id="llb-entry",product_id=2,side="buy",size=5,unfilled_size=0,state="closed")
    api=SimpleNamespace(conf=SimpleNamespace(base_url=DEMO),order_by_client_id=lambda _:opening,
        position=lambda _:dict(size=0),open_orders=lambda _:[])
    lane=Lane(api,"11","ETH",tmp_path,dict(id=2,tick_size=.05,maintenance_margin=".5"))
    with lane.j.db:
        lane.j.db.execute("INSERT INTO intents VALUES(?,?,?,?,?)",("llb-entry","OPEN_LONG",json.dumps(dict(product_id=2,side="buy",size=5,client_order_id="llb-entry")),"reconciled",90.))
        lane.put("active",dict(size=5,entry=1561.05,entry_cid="llb-entry",stop_id=30,stop_price=1409.6))
    fills=[dict(order_id="20",fill_id="a",side="buy",size=5.,price=1561.05,fill_type="normal"),dict(order_id="40",fill_id="b",side="sell",size=5.,fill_type=kind)]
    if extra:fills.append(dict(order_id="41",fill_id="c",side="buy",size=5.,fill_type="normal"))
    monkeypatch.setattr(recovery,"fetch_fills",lambda *args:fills)
    return lane

def test_liquidation_reconciles_but_keeps_halted(tmp_path,monkeypatch):
    l=make_lane(tmp_path,monkeypatch)
    assert not l.reconcile(dict(size=0),[],100.)
    assert l.get("active") is None and l.blocked=="liquidation_verified"
    proof=json.loads(l.j.db.execute("SELECT payload FROM exit_evidence").fetchone()[0])
    assert proof["reason"]=="liquidation_verified" and proof["closed_size"]==5

def test_external_close_not_mislabeled_as_bot_exit(tmp_path,monkeypatch):
    l=make_lane(tmp_path,monkeypatch,"normal")
    l.reconcile(dict(size=0),[],100.)
    assert l.blocked=="external_close_verified" and l.get("active") is None

def test_ambiguous_inventory_does_not_clear_local_state(tmp_path,monkeypatch):
    l=make_lane(tmp_path,monkeypatch,extra=True)
    assert not l.reconcile(dict(size=0),[],100.)
    assert l.get("active")["size"]==5 and l.risk_warning.startswith("exit_evidence_")

def test_missing_risk_evidence_requests_owned_reduce_only_exit(tmp_path):
    orders=[dict(id=30,product_id=2,reduce_only=True,side="buy",stop_order_type="stop_loss_order",stop_trigger_method="mark_price",size=5,stop_price=49961.4)]
    writes=[]
    api=SimpleNamespace(conf=SimpleNamespace(base_url=DEMO),account_positions=lambda:[],position=lambda _:dict(size=-5,entry_price=45051),place_order=lambda p:writes.append(p))
    l=Lane(api,"11","BTC",tmp_path,dict(id=2,tick_size=.1))
    with l.j.db:l.put("active",dict(size=-5,entry=45051.,entry_cid="llb-entry",stop_id=30,stop_price=49961.4))
    assert not l.reconcile(dict(size=-5),orders,100.)
    assert len(writes)==1 and writes[0]["reduce_only"] is True and writes[0]["side"]=="buy" and writes[0]["size"]==5
    assert l.get("halt_after_close")=="protective_stop_unverified"
    assert l.get("auto_recovery")["reason"]=="temporary_liquidation_evidence_unavailable"
    failure=l.get("last_failure")
    assert failure["reason"]=="liquidation_evidence_unavailable"
    assert failure["liquidation_evidence"]["source"]=="margined_positions"
    assert failure["liquidation_evidence"]["margined_match_count"]==0
    assert failure["liquidation_evidence"]["error_code"]=="liquidation_position_not_available"
    assert failure["exchange_stop"]==49961.4

def test_historical_terminal_order_fallback(tmp_path,monkeypatch):
    from delta import DeltaOrderNotFound
    lane=make_lane(tmp_path,monkeypatch)
    cache=tmp_path/"audit-order-cache.json"
    cache.write_text(json.dumps(dict(uid="11",orders={"ETH:llb-entry":dict(order_id="20",state="closed",filled=5,size=5,side="buy",action="OPEN_LONG")})))
    def missing(*args,**kwargs):raise DeltaOrderNotFound("order_not_found")
    lane.api.order_by_client_id=missing
    lane.api.request=missing
    assert not lane.reconcile(dict(size=0),[],100.)
    assert lane.blocked=="liquidation_verified" and lane.get("active") is None

def test_historical_cache_wrong_account_fails_closed(tmp_path,monkeypatch):
    from delta import DeltaOrderNotFound
    lane=make_lane(tmp_path,monkeypatch)
    (tmp_path/"audit-order-cache.json").write_text(json.dumps(dict(uid="99",orders={})))
    def missing(*args,**kwargs):raise DeltaOrderNotFound("order_not_found")
    lane.api.order_by_client_id=missing
    assert not lane.reconcile(dict(size=0),[],100.)
    assert lane.get("active")["size"]==5
