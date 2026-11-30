import sys,json,time
from pathlib import Path
from types import SimpleNamespace
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from native_exit_recovery import observe,finalize,HALT
from delta import DeltaOrderNotFound,DeltaReadUnavailable
from store import Store

def sample():
    active=dict(side="buy",size=60,entry_time=1796038956.,stop=1664.,stop_id=2180207862)
    pending=dict(reason="protective_stop_already_crossed_by_mark",time=1796043324.)
    p=dict(client_order_id="exit",product_id=1699,size=60,side="sell",order_type="market_order",reduce_only=True)
    intent=dict(client_id="exit",action="reduce_only_close",status="submitted_or_unknown",created_at=1796043324,payload_json=json.dumps(p))
    row=dict(id="fill",product_id=1699,order_id=2180207862,size="60",side="sell",created_at="2026-11-30T12:56:50.219764Z",fill_type="normal")
    def missing(*a):raise DeltaOrderNotFound("order_not_found")
    api=SimpleNamespace(order_by_client_id=missing,position=lambda _:{"size":0},open_orders=lambda _:[],fills_page=lambda *a:{"result":[row]})
    return active,pending,intent,row,api

def test_native_stop_race_exact_fill_atomic_recovery(tmp_path):
    a,p,i,row,api=sample()
    assert observe(api,a,p,[i],1699,.05)=="closed"
    db=Store(tmp_path)
    db.set("active",a);db.set("exit_pending",p);db.set("halted",HALT)
    db.intent(i["client_id"],i["action"],json.loads(i["payload_json"]))
    finalize(db,a,p,db.unresolved(),1699,True)
    assert not db.unresolved() and not db.get("active") and not db.get("exit_pending") and not db.get("halted")
    assert db.get("closed_today")==1
    assert db.db.execute("select status from intents").fetchone()[0]=="native_stop_reconciled"
    db.close()

def test_no_proof_no_recovery():
    a,p,i,row,api=sample()
    row["order_id"]=999
    assert observe(api,a,p,[i],1699,.05)=="awaiting_fill"
    row["order_id"]=a["stop_id"];row["size"]="30"
    assert observe(api,a,p,[i],1699,.05)=="awaiting_fill"
    row["fill_type"]="liquidation"
    assert observe(api,a,p,[i],1699,.05)=="unsafe"
    api.order_by_client_id=lambda _ : {"id":1}
    assert observe(api,a,p,[i],1699,.05)=="unsafe"

def test_only_exact_verified_protection_while_pending():
    a,p,i,row,api=sample()
    api.position=lambda _:{"size":60}
    stop=dict(id=a["stop_id"],product_id=1699,side="sell",reduce_only=True,stop_order_type="stop_loss_order",stop_trigger_method="mark_price",size=60,state="open",stop_price="1664")
    api.open_orders=lambda _:[stop]
    assert observe(api,a,p,[i],1699,.05)=="protected_pending"
    stop["id"]=999
    assert observe(api,a,p,[i],1699,.05)=="unsafe"

def test_network_failure_never_inferred_as_not_found():
    a,p,i,row,api=sample()
    def unavailable(*a):raise DeltaReadUnavailable("HTTP_504")
    api.order_by_client_id=unavailable
    with pytest.raises(DeltaReadUnavailable):observe(api,a,p,[i],1699,.05)
