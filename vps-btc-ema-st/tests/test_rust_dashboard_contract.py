import json,sqlite3
import pytest
from dashboard_subaccount1 import snapshot
from dashboard_subaccount1_integrated import lane_model
from lead_lag_fill_audit import native_terminal_order,analyze_fills,order_evidence,verify_native_terminal_fills,fetch_fills

def test_rust_writer_health_and_audit_are_independent(tmp_path):
    d=tmp_path/"shared/lead-lag-subaccount1";d.mkdir(parents=True)
    h=dict(at=100.,mode="demo",account="Subaccount 1",runtime="rust",order_writing_enabled=True,private_authenticated_heartbeat=True,signal_receiver_alive=True,lanes={"BTC":dict(status="ready_no_intent",pending=False,worker_alive=True,halted=False,demo_quote_age=.1)})
    a=dict(schema=1,checked_at=100.,mode="demo",identity_verified=True,lanes={"BTC":dict(status="checked",coverage_complete=True,closed_trades=0,round_trips=[],position_contracts=0,actual_fills_verified=False,net_before_funding_usd=0.)})
    def check():
        (d/"health.json").write_text(json.dumps(h));(d/"fill-audit.json").write_text(json.dumps(a))
        report=snapshot(tmp_path,True,101.);item=report["lanes"][0];return item,lane_model(report,item,101.)
    item,m=check();assert m["state"]=="healthy" and m["runtime"]=="rust" and m["closed_net_usd"]==0.
    a["lanes"]["BTC"]["coverage_complete"]=False;item,m=check();assert m["state"]=="health_unverified" and m["closed_net_usd"] is None
    h["lanes"]["BTC"].update(status="recovery_probe_verified",halted=True,recovery_probes=2,recovery_eligible_at=99.)
    item,m=check();assert item["status"]=="recovering" and m["state"]=="warming" and m["diagnostics"]["recovery_probes"]==2
    h["lanes"]["BTC"].update(status="reconcile:await_evidence",halted=False,pending=True)
    item,m=check();assert m["state"]=="reconciling" and m["pending"] is True
    h["lanes"]["BTC"].update(status="ready_no_intent",pending=False);h["private_authenticated_heartbeat"]=False
    item,m=check();assert m["state"]=="degraded"
    h["at"]=80.;item,m=check();assert m["state"]=="health_unverified" and m["pending"] is None

def test_native_terminal_proof_does_not_replace_independent_fills():
    db=sqlite3.connect(":memory:");db.row_factory=sqlite3.Row
    db.executescript("CREATE TABLE intents(cid TEXT,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE lane_state(k TEXT,v TEXT);CREATE TABLE rust_terminal_proofs(cid TEXT,payload TEXT);")
    p=dict(product_id=7,size=5,side="buy",client_order_id="entry")
    o=dict(id=99,client_order_id="entry",product_id=7,size=5,unfilled_size=3,side="buy",state="closed")
    f=dict(id="fill1",order_id=99,product_id=7,side="buy",size=2,price="80001",commission=".1",fill_type="normal")
    db.execute("INSERT INTO intents VALUES('entry','OPEN_LONG',?,'reconciled',100)",(json.dumps(p),))
    db.execute("INSERT INTO rust_terminal_proofs VALUES('entry',?)",(json.dumps(dict(order=o,fills=[f])),))
    assert native_terminal_order(db,"entry",p,"OPEN_LONG",7)["filled"]==2
    assert not analyze_fills([],{"99":"OPEN_LONG"},{"99":2},0,0,.001)["coverage_complete"]
    f["size"]=1;db.execute("UPDATE rust_terminal_proofs SET payload=?",(json.dumps(dict(order=o,fills=[f])),))
    with pytest.raises(ValueError,match="native_terminal_fill_coverage"):native_terminal_order(db,"entry",p,"OPEN_LONG",7)
    db.close()

def test_native_terminal_proof_requires_exact_fresh_fill():
    db=sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE intents(cid TEXT,action TEXT,payload TEXT,status TEXT,created REAL);CREATE TABLE rust_terminal_proofs(cid TEXT,payload TEXT);")
    p=dict(product_id=7,size=5,side="buy",client_order_id="entry")
    o=dict(id=99,client_order_id="entry",product_id=7,size=5,unfilled_size=3,side="buy",state="closed")
    f=dict(id="fill1",order_id=99,product_id=7,side="buy",size=2,price="80001",commission=".1",fill_type="normal",created_at="2026-12-10T00:00:01Z")
    db.execute("INSERT INTO intents VALUES('entry','OPEN_LONG',?,'reconciled',100)",(json.dumps(p),))
    db.execute("INSERT INTO rust_terminal_proofs VALUES('entry',?)",(json.dumps(dict(order=o,fills=[f])),))
    class Source:
        def fills_page(self,*args):return {"result":[f],"meta":{"after":None}}
    rows=fetch_fills(Source(),7,0)
    verify_native_terminal_fills(db,rows,7)
    wrong=[dict(rows[0],price=80002.)]
    with pytest.raises(ValueError,match="native_terminal_fresh_fill_mismatch"):verify_native_terminal_fills(db,wrong,7)
    with pytest.raises(ValueError,match="native_terminal_fresh_fill_mismatch"):verify_native_terminal_fills(db,[],7)
    db.close()
