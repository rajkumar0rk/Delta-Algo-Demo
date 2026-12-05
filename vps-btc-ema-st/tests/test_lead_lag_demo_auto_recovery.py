import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from delta import DeltaReadUnavailable,DeltaOrderNotFound
from lead_lag_demo_orders import DEMO,SafetyError
from lead_lag_demo_service import Lane
import lead_lag_demo_service as service
from lead_lag_auto_recovery import transient_risk,closed_pair_evidence
import lead_lag_auto_recovery as recovery

def lane(tmp_path):
    api=SimpleNamespace(conf=SimpleNamespace(base_url=DEMO),account_positions=lambda:[],position=lambda _:dict(size=0),open_orders=lambda _:[],get_leverage=lambda _:dict(leverage=10))
    return Lane(api,"11","ETH",tmp_path,dict(id=2,tick_size=.05,maintenance_margin=".5"))

def pair(l):
    for cid,action,side,reduce,created in (("entry","OPEN_LONG","buy",False,10.),("close","CLOSE_LONG","sell",True,20.)):
        l.j.db.execute("INSERT INTO intents VALUES(?,?,?,?,?)",(cid,action,json.dumps(dict(product_id=2,client_order_id=cid,side=side,size=5,reduce_only=reduce)),"reconciled",created))
    l.j.db.commit()

def test_transient_original_order_lookup_never_resubmits(tmp_path):
    l=lane(tmp_path)
    l.api.order_by_client_id=Mock(side_effect=DeltaReadUnavailable("HTTP_502"))
    l.api.place_order=Mock()
    with l.j.db:l.j.db.execute("INSERT INTO intents VALUES(?,?,?,?,?)",("entry","OPEN_LONG",json.dumps(dict(product_id=2,client_order_id="entry",side="buy",size=5)),"submitted_or_unknown",10.))
    assert not l.reconcile(dict(size=0),[],100.)
    assert l.status=="recovering" and l.blocked is None and l.pending()
    l.api.place_order.assert_not_called()

def test_recovery_requires_three_flat_probes_and_preserves_evidence(tmp_path,monkeypatch):
    l=lane(tmp_path);pair(l)
    l.blocked="protective_stop_unverified"
    with l.j.db:
        l.put("halted",l.blocked);l.put("auto_recovery",dict(reason="temporary_liquidation_evidence_unavailable",eligible_at=100.))
    monkeypatch.setattr(service,"closed_pair_evidence",lambda *a:dict(entry_cid="entry",close_cid="close",contracts=5))
    for t in (99.,100.,105.):
        assert not l.recover_emergency(dict(size=0),[],t)
        assert l.blocked
    assert not l.recover_emergency(dict(size=0),[],110.)
    assert not l.blocked and l.get("halted") is None and l.get("auto_recovery") is None
    assert l.j.db.execute("SELECT count(*) FROM intents").fetchone()[0]==2
    assert l.j.db.execute("SELECT count(*) FROM auto_recovery_events").fetchone()[0]==1

def test_liquidation_and_true_stop_mismatch_not_auto_rearmed(tmp_path):
    l=lane(tmp_path)
    for reason in ("liquidation_verified","external_close_verified","auto_recovery_integrity_failure","protective_stop_unverified"):
        l.blocked=reason
        assert not l.can_recover()
    assert not transient_risk(dict(error_code="liquidation_position_mismatch"))
    assert not transient_risk(dict(source="margined_positions",error_code="exchange_liquidation_price is missing or non-numeric",margined_position=dict(liquidation_field_present=True)))

def test_recovery_circuit_breaker(tmp_path,monkeypatch):
    l=lane(tmp_path);pair(l);l.blocked="protective_stop_unverified"
    with l.j.db:
        l.put("halted",l.blocked);l.put("auto_recovery",dict(reason="temporary_liquidation_evidence_unavailable",eligible_at=100.))
        l.j.db.execute("CREATE TABLE auto_recovery_events(close_cid TEXT PRIMARY KEY,at REAL,reason TEXT,proof TEXT)")
        l.j.db.execute("INSERT INTO auto_recovery_events VALUES('previous',99,'previous','{}')")
    monkeypatch.setattr(service,"closed_pair_evidence",lambda *a:dict(entry_cid="entry",close_cid="close",contracts=5))
    assert not l.recover_emergency(dict(size=0),[],110.)
    assert l.blocked=="auto_recovery_integrity_failure"

def test_fills_must_be_exact_normal_pair(tmp_path,monkeypatch):
    l=lane(tmp_path);pair(l)
    monkeypatch.setattr(recovery,"historical_entry",lambda api,pid,active,*args:active["entry_cid"])
    fills=[dict(order_id="entry",fill_id="1",side="buy",size=5,fill_type="normal"),dict(order_id="close",fill_id="2",side="sell",size=5,fill_type="normal")]
    monkeypatch.setattr(recovery,"fetch_fills",lambda *a:fills)
    assert closed_pair_evidence(l.api,2,l.j.db,"ETH",None)["contracts"]==5
    fills[1]["fill_type"]="liquidation"
    with pytest.raises(SafetyError):closed_pair_evidence(l.api,2,l.j.db,"ETH",None)
