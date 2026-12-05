"""Explicit, one-shot rearm for the two reconciled Demo Subaccount 1 exits.
No exchange order writes here. Never clear a new or unrelated halt. Keep
original intent and exit evidence, and restart only the dedicated writer."""
import fcntl,json,os,sqlite3,subprocess,sys,time
from pathlib import Path
REQUEST="sub1-reviewed-20261205-1334"
EXPECTED={"BTC":"external_close_verified","ETH":"liquidation_verified"}
UNIT="delta-algo-demo-lead-lag-subaccount1.service"

def require(ok,reason):
    if not ok:raise RuntimeError(reason)

def ctl(*args):
    p=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=45)
    require(p.returncode==0,"systemd_"+args[0])
    return p.stdout.strip()

def get(db,schema,key):
    r=db.execute("SELECT v FROM "+schema+".lane_state WHERE k=?",(key,)).fetchone()
    return json.loads(r[0]) if r else None

def validate_journal(db,schema,uid,pid,asset):
    require(db.execute("SELECT uid,pid FROM "+schema+".identity").fetchall()==[(str(uid),pid)],"journal_identity_mismatch_"+asset)
    require(not db.execute("SELECT 1 FROM "+schema+".intents WHERE status!='reconciled' LIMIT 1").fetchone(),"pending_intent_"+asset)
    require(get(db,schema,"active") is None,"active_journal_"+asset)
    require(not get(db,schema,"halt_after_close"),"pending_safety_halt_"+asset)
    halt=get(db,schema,"halted")
    last=get(db,schema,"last_exit_reason")
    require(last==EXPECTED[asset],"unexpected_exit_reason_"+asset)
    require(halt==EXPECTED[asset],"unexpected_halt_"+asset)
    rows=db.execute("SELECT entry_cid,payload FROM "+schema+".exit_evidence").fetchall()
    matches=[]
    for cid,raw in rows:
        proof=json.loads(raw)
        if proof.get("reason")==last and proof.get("entry_cid")==cid:matches.append(proof)
    require(len(matches)==1,"exit_evidence_not_unique_"+asset)
    proof=matches[0]
    entry=db.execute("SELECT action,payload,status FROM "+schema+".intents WHERE cid=?",(proof["entry_cid"],)).fetchone()
    require(entry is not None and entry[2]=="reconciled","entry_unverified_"+asset)
    payload=json.loads(entry[1])
    require(int(payload["product_id"])==pid and payload["client_order_id"]==proof["entry_cid"] and entry[0].startswith("OPEN_"),"entry_identity_mismatch_"+asset)
    require(proof.get("entry_fill_ids") and proof.get("fills") and 0<proof["closed_size"]<=5,"exit_evidence_incomplete_"+asset)
    require(sum(float(f["size"]) for f in proof["fills"])==proof["closed_size"],"exit_quantity_mismatch_"+asset)
    return proof

def verify_exchange(api,products):
    require(not any(float(p["size"])!=0 for p in api.account_positions()) and not api.account_open_orders(),"account_exposure")
    for asset,pid in products.items():
        p=api.position(pid)
        if isinstance(p,list):
            require(len(p)<=1,"position_schema_"+asset)
            p=p[0] if p else {"size":0}
        require(float(p["size"])==0 and not api.open_orders(pid),"realtime_exposure_"+asset)
        require(float(api.get_leverage(pid)["leverage"])==10,"leverage_mismatch_"+asset)

def main():
    os.umask(0o077)
    os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
    root=Path.home()/"delta-algo-demo";state=root/"shared/lead-lag-subaccount1"
    lock=open(state/"deploy.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    work=Path(ctl("show",UNIT,"-p","WorkingDirectory","--value"))
    require(work.is_relative_to(root/"releases") and (work/"lead_lag_demo_service.py").is_file(),"unexpected_writer_release")
    sys.path[:0]=[str(work),str(work/".lead-lag-deps")]
    from lead_lag_demo_orders import private_credentials,verify_account,product_spec,DemoSession
    from lead_lag_fill_audit import fetch_fills
    class ReadOnly(DemoSession):
        def request(self,method,url,*args,**kwargs):
            require(method.upper()=="GET","read_only")
            return super().request(method,url,*args,**kwargs)
    a,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
    b,uid2=private_credentials(root/"shared/lane-env/multi_btc_b.env")
    for api in (a,b):api.session.close();api.session=ReadOnly()
    try:
        require(str(b.account_identity()["user_id"])==uid2,"subaccount2_identity")
        verify_account(a,uid,str(json.loads((state/"ownership.json").read_text())["main_uid"]),uid2)
        products={asset:int(product_spec(a,asset)["id"]) for asset in EXPECTED}
        db=sqlite3.connect(state/"BTC.sqlite3",timeout=5)
        db.execute("ATTACH DATABASE ? AS eth",(str(state/"ETH.sqlite3"),))
        db.execute("PRAGMA synchronous=FULL");db.execute("PRAGMA eth.synchronous=FULL")
        schemas={"BTC":"main","ETH":"eth"}
        def already(asset):
            schema=schemas[asset]
            exists=db.execute("SELECT 1 FROM "+schema+".sqlite_master WHERE type='table' AND name='rearm_events'").fetchone()
            return bool(exists and db.execute("SELECT 1 FROM "+schema+".rearm_events WHERE request_id=?",(REQUEST,)).fetchone())
        try:
            used=[already(asset) for asset in EXPECTED]
            if all(used):
                # Never use this old authorization to clear a subsequent halt.
                print("REARM_REQUEST_ALREADY_CONSUMED",flush=True)
                if ctl("show",UNIT,"-p","ActiveState","--value")=="active":return
                require(all(get(db,schemas[x],"halted") is None and get(db,schemas[x],"active") is None for x in EXPECTED),"new_halt_or_exposure")
                verify_exchange(a,products)
            else:
                require(not any(used),"partial_rearm_request")
                h=json.loads((state/"health.json").read_text())
                require(0<=time.time()-h["at"]<10 and h.get("mode")=="demo" and h.get("account")=="Subaccount 1" and h.get("signal_revision")==6 and h.get("shared_signal_stream") is True and h.get("signal_receiver_alive") is True,"writer_health_unverified")
                for asset,reason in EXPECTED.items():
                    l=h["lanes"][asset]
                    require(l.get("status")=="halted" and l.get("error")==reason and l.get("owned_size")==0 and l.get("pending") is False and l.get("worker_alive") is True,"unexpected_worker_state_"+asset)
                verify_exchange(a,products)
                # Verify persisted reconciliation against fresh exact fill IDs.
                for asset,pid in products.items():
                    schema=schemas[asset];proof=validate_journal(db,schema,uid,pid,asset)
                    created=db.execute("SELECT created FROM "+schema+".intents WHERE cid=?",(proof["entry_cid"],)).fetchone()[0]
                    fills=fetch_fills(a,pid,created);by_id={f["fill_id"]:f for f in fills}
                    ids=set(proof["entry_fill_ids"])|{f["fill_id"] for f in proof["fills"]}
                    require(set(by_id)==ids,"fill_history_changed_"+asset)
                    require(all(by_id[f["fill_id"]]==f for f in proof["fills"]),"exit_fill_mismatch_"+asset)
                    entry_fills=[by_id[fid] for fid in proof["entry_fill_ids"]]
                    require(all(f["order_id"]==proof["entry_order_id"] for f in entry_fills) and sum(f["size"] for f in entry_fills)==proof["closed_size"],"entry_fill_mismatch_"+asset)
                    print("REARM_EXIT_VERIFIED",json.dumps(dict(asset=asset,reason=proof["reason"],contracts=proof["closed_size"])),flush=True)
                ctl("--no-block","stop",UNIT)
                deadline=time.monotonic()+150
                while time.monotonic()<deadline:
                    if ctl("show",UNIT,"-p","ActiveState","--value") in ("inactive","failed") and ctl("show",UNIT,"-p","MainPID","--value")=="0":break
                    time.sleep(2)
                else:raise RuntimeError("writer_shutdown_not_confirmed")
                # Confirm no other writer can own these journals. Recheck flat
                # state after shutdown; no position is closed by this script.
                owner=open(state/"runner.lock","a");fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
                try:
                    verify_exchange(a,products)
                    require(db.execute("PRAGMA journal_mode").fetchone()[0]=="delete" and db.execute("PRAGMA eth.journal_mode").fetchone()[0]=="delete","atomic_journal_mode_required")
                    db.execute("BEGIN IMMEDIATE")
                    for asset,pid in products.items():
                        schema=schemas[asset]
                        proof=validate_journal(db,schema,uid,pid,asset)
                        require(not already(asset),"request_already_consumed_"+asset)
                        db.execute("CREATE TABLE IF NOT EXISTS "+schema+".rearm_events(request_id TEXT PRIMARY KEY,at REAL NOT NULL,previous_halt TEXT NOT NULL,exit_entry_cid TEXT NOT NULL)")
                        db.execute("INSERT INTO "+schema+".rearm_events VALUES(?,?,?,?)",(REQUEST,time.time(),EXPECTED[asset],proof["entry_cid"]))
                        db.execute("UPDATE "+schema+".lane_state SET v='null' WHERE k='halted'")
                    db.commit()
                    print("REARM_COMMITTED",json.dumps(dict(assets=list(EXPECTED),historical_exits_retained=True,request=REQUEST)),flush=True)
                except BaseException:
                    db.rollback();raise
                finally:owner.close()
        finally:db.close()
        verify_exchange(a,products)
        started=time.time();ctl("start",UNIT)
        seen=set();deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            try:
                h=json.loads((state/"health.json").read_text())
                if h.get("at",0)>=started and 0<=time.time()-h["at"]<10 and h.get("mode")=="demo" and h.get("signal_revision")==6 and h.get("signal_receiver_alive") is True:
                    for asset in EXPECTED:
                        l=h["lanes"][asset]
                        if l.get("worker_alive") and l.get("status") not in ("halted","degraded","worker_failed","starting") and l.get("error") is None and l.get("shared_packets",0)>0 and l.get("wallet_ready") and l.get("account_snapshot_age_s") is not None and l.get("live_signal_ready"):
                            seen.add(asset)
                    if seen==set(EXPECTED) and all(h["lanes"][asset].get("status") not in ("halted","degraded","worker_failed") for asset in EXPECTED):
                        print("REARM_VERIFIED",json.dumps(h),flush=True);return
            except (OSError,KeyError,ValueError):pass
            require(ctl("show",UNIT,"-p","ActiveState","--value")=="active","writer_restart_failed")
            time.sleep(2)
        print("REARM_HEALTH_NOT_VERIFIED",json.dumps(json.loads((state/"health.json").read_text())),flush=True)
        raise RuntimeError("rearm_health_not_verified")
    finally:a.session.close();b.session.close()

if __name__=="__main__":
    try:main()
    except Exception as e:
        print("REARM_FAILED",type(e).__name__,str(e) if isinstance(e,RuntimeError) and str(e).replace("_","").isalnum() else "",flush=True)
        raise SystemExit(1)
