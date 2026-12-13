"""Independent authenticated GET-only audit for Subaccount 1 Lead-Lag B.
No writes to exchange or execution journals. Publish sanitized snapshot atomically.
"""
import argparse,fcntl,json,math,os,sqlite3,time
from datetime import datetime,timezone
from pathlib import Path
from lead_lag_demo_orders import private_credentials,verify_account,product_spec,SPECS,DemoSession
from exchange_trades import reconstruct_completed_round_trips

class AuditSession(DemoSession):
    def request(self,method,url,*args,**kwargs):
        if method.upper()!="GET":raise RuntimeError("audit_get_only")
        return super().request(method,url,*args,**kwargs)

def utc(ts):return datetime.fromtimestamp(ts,timezone.utc).isoformat()
def require(condition,reason):
    if not condition:raise ValueError(reason)
def connect_read(path):
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)
    db.row_factory=sqlite3.Row;db.execute("PRAGMA query_only=ON");return db

def fetch_fills(api,pid,start):
    out={};cursor=None;seen=set()
    for _ in range(40):
        data=api.fills_page(pid,int(start*1e6),cursor)
        rows=data.get("result")
        require(isinstance(rows,list),"fill_schema")
        for r in rows:
            require(int(r["product_id"])==pid,"fill_product_mismatch")
            require(r["id"] is not None and bool(str(r["id"])),"missing_fill_id")
            created=datetime.fromisoformat(str(r["created_at"]).replace("Z","+00:00"))
            require(created.tzinfo is not None,"fill_time_not_utc")
            if created.timestamp()<start:continue
            size=float(r["size"]);price=float(r["price"]);fee=float(r["commission"])
            penalty=float((r.get("meta_data") or {}).get("liquidation_fee_in_settling_asset") or 0)
            require(all(math.isfinite(x) for x in (size,price,fee,penalty)) and size>0 and price>0 and fee>=0 and penalty>=0 and r["side"] in ("buy","sell"),"invalid_fill")
            row=dict(fill_id=str(r["id"]),order_id=str(r.get("order_id") or ""),created_at=created.astimezone(timezone.utc).isoformat(),size=size,price=price,side=r["side"],commission=fee,liquidation_charge=penalty,fill_type=str(r.get("fill_type") or "unknown"))
            require(row["fill_id"] not in out or out[row["fill_id"]]==row,"conflicting_fill")
            out[row["fill_id"]]=row
        cursor=(data.get("meta") or {}).get("after")
        if not cursor:
            require(len(rows)<50,"full_page_without_cursor")
            return sorted(out.values(),key=lambda r:(r["created_at"],r["fill_id"]))
        require(cursor not in seen,"repeated_cursor");seen.add(cursor)
    raise ValueError("fill_pagination_limit")

def native_terminal_order(db,cid,payload,action,pid):
    """Historical terminal identity, not independent fill coverage."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rust_terminal_proofs'").fetchone():return None
    row=db.execute("SELECT payload FROM rust_terminal_proofs WHERE cid=?",(cid,)).fetchone()
    if row is None:return None
    proof=json.loads(row[0]);o=proof["order"];fills=proof["fills"]
    require(str(o["client_order_id"])==cid and int(o["product_id"])==pid and o["side"]==payload["side"] and int(o["size"])==int(payload["size"]) and o["state"] in ("closed","cancelled"),"native_terminal_identity")
    size=int(o["size"]);unfilled=int(o["unfilled_size"]);oid=str(o["id"])
    require(0<=unfilled<=size and oid.isdigit() and int(oid)>0 and isinstance(fills,list),"native_terminal_quantity")
    ids=set();total=0
    for f in fills:
        fid=str(f["id"]);qty=float(f["size"]);price=float(f["price"]);fee=float(f["commission"])
        require(fid and fid not in ids and str(f["order_id"])==oid and int(f["product_id"])==pid and f["side"]==payload["side"] and f["fill_type"]=="normal" and all(map(math.isfinite,(qty,price,fee))) and qty>0 and qty.is_integer() and price>0 and fee>=0,"native_terminal_fill")
        ids.add(fid);total+=qty
    require(total==size-unfilled,"native_terminal_fill_coverage")
    return dict(order_id=oid,state=o["state"],filled=size-unfilled,size=size,side=o["side"],action=action)

def order_evidence(api,db,cache,asset,pid):
    rows=db.execute("SELECT cid,action,payload,status,created FROM intents ORDER BY created").fetchall()
    unknown=0;owned={};timeline=[];expected={}
    for r in rows:
        payload=json.loads(r["payload"]);cid=r["cid"]
        require(int(payload["product_id"])==pid and payload["client_order_id"]==cid,"journal_product_mismatch")
        key=asset+":"+cid
        order=cache.get(key)
        if not order or order.get("state") not in ("closed","cancelled"):
            try:
                o=api.order_by_client_id(cid)
                require(str(o["client_order_id"])==cid and int(o["product_id"])==pid and o["side"]==payload["side"] and int(o["size"])==int(payload["size"]),"order_identity_mismatch")
                size=int(o["size"]);unfilled=int(o["unfilled_size"])
                require(0<=unfilled<=size and o.get("id") is not None,"order_size_invalid")
                order=dict(order_id=str(o["id"]),state=str(o["state"]),filled=size-unfilled,size=size,side=o["side"],action=r["action"])
                cache[key]=order
            except Exception as exc:
                from delta import DeltaOrderNotFound
                if isinstance(exc,DeltaOrderNotFound) and r["status"]=="reconciled":
                    order=native_terminal_order(db,cid,payload,r["action"],pid)
                    if order:cache[key]=order
                else:order=None
                if not order:unknown+=1
        if order:
            require(order.get("side")==payload["side"] and order.get("action")==r["action"] and order.get("size")==int(payload["size"]) and 0<=order.get("filled",-1)<=int(payload["size"]),"cached_order_identity")
            oid=order["order_id"]
            require(oid not in owned,"duplicate_order_id")
            owned[oid]=order["action"];expected[oid]=order["filled"]
        timeline.append(dict(at=utc(r["created"]),action=r["action"],journal_status=r["status"],exchange_status=order["state"] if order else "unverified",filled_contracts=order["filled"] if order else None))
    active_row=db.execute("SELECT v FROM lane_state WHERE k='active'").fetchone()
    active=json.loads(active_row[0]) if active_row else None
    # Remember native protection IDs only from an owned, entry-linked journal.
    if active and active.get("stop_id") and active.get("entry_cid"):
        entry_key=asset+":"+active["entry_cid"]
        if cache.get(entry_key) and cache[entry_key]["action"].startswith("OPEN"):
            cache[asset+":stop:"+str(active["stop_id"])]=dict(order_id=str(active["stop_id"]),action="NATIVE_STOP")
    for k,v in cache.items():
        if k.startswith(asset+":stop:"):owned[v["order_id"]]="NATIVE_STOP"
    return owned,expected,timeline,unknown

def verify_native_terminal_fills(db,fresh,pid):
    """Require immutable native terminal fill records to match the fresh
    independent exchange response, not merely an aggregate quantity."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rust_terminal_proofs'").fetchone():return
    by_id={f["fill_id"]:f for f in fresh}
    require(len(by_id)==len(fresh),"native_duplicate_exchange_fill")
    for cid,raw in db.execute("SELECT cid,payload FROM rust_terminal_proofs"):
        row=db.execute("SELECT action,payload,status FROM intents WHERE cid=?",(cid,)).fetchone()
        require(row is not None and row[2]=="reconciled","native_terminal_not_reconciled")
        order=native_terminal_order(db,cid,json.loads(row[1]),row[0],pid)
        proof=json.loads(raw)
        class Source:
            def fills_page(self,*args):
                return {"result":proof["fills"],"meta":{"after":None}}
        normalized=fetch_fills(Source(),pid,0)
        require(all(by_id.get(f["fill_id"])==f for f in normalized),"native_terminal_fresh_fill_mismatch")
        require({f["fill_id"] for f in normalized}=={f["fill_id"] for f in fresh if f["order_id"]==order["order_id"]},"native_terminal_extra_fill")

def read_exit_proofs(db):
    """Read only the durable, previously reconciled exit evidence."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='exit_evidence'").fetchone():return []
    proofs=[]
    for cid,raw in db.execute("SELECT entry_cid,payload FROM exit_evidence"):
        proof=json.loads(raw)
        require(proof.get("entry_cid")==cid,"exit_proof_entry_key_mismatch")
        r=db.execute("SELECT action,payload,status,created FROM intents WHERE cid=?",(cid,)).fetchone()
        require(r is not None and r[2]=="reconciled" and r[0] in ("OPEN_LONG","OPEN_SHORT"),"exit_proof_entry_not_reconciled")
        proofs.append((proof,r[0],json.loads(r[1]),float(r[3])))
    return proofs

def apply_exit_proofs(fills,owned,expected,proofs,cache,asset,pid):
    """Attribute a recovered exit only when exact fresh exchange fills match.
    Do not infer ownership from direction, size, P&L or a flat position alone.
    Keep manual/forced/native attribution distinct from ordinary bot exits."""
    by_id={r["fill_id"]:r for r in fills}
    require(len(by_id)==len(fills),"duplicate_exchange_fill")
    by_order={}
    for r in fills:by_order.setdefault(r["order_id"],[]).append(r)
    seen=set();attributed=0
    for proof,action,payload,created in proofs:
        cid=proof["entry_cid"];oid=str(proof["entry_order_id"])
        side="buy" if action=="OPEN_LONG" else "sell";exit_side="sell" if side=="buy" else "buy"
        entry=cache.get(asset+":"+cid,{})
        qty=float(proof["closed_size"])
        require(math.isfinite(qty) and 0<qty<=int(payload["size"]) and int(payload["product_id"])==pid and payload["client_order_id"]==cid and payload["side"]==side,"exit_proof_entry_identity_mismatch")
        require(entry.get("order_id")==oid and entry.get("state") in ("closed","cancelled") and entry.get("action")==action and entry.get("side")==side and entry.get("filled")==qty and owned.get(oid)==action and expected.get(oid)==qty,"exit_proof_opening_order_unverified")
        entry_ids=proof["entry_fill_ids"];exits=proof["fills"];exit_ids=[r["fill_id"] for r in exits]
        ids=entry_ids+exit_ids
        require(entry_ids and exits and len(set(ids))==len(ids) and not seen.intersection(ids),"exit_proof_duplicate_or_empty")
        require(all(fid in by_id for fid in ids),"exit_proof_missing_exchange_fill")
        opens=[by_id[fid] for fid in entry_ids]
        require(set(entry_ids)=={r["fill_id"] for r in by_order.get(oid,[])} and all(r["order_id"]==oid and r["side"]==side and r["fill_type"]=="normal" for r in opens),"exit_proof_opening_fill_mismatch")
        require(all(by_id[r["fill_id"]]==r and r["side"]==exit_side and r["order_id"]!=oid and r["order_id"] for r in exits),"exit_proof_exit_fill_mismatch")
        require(abs(sum(r["size"] for r in opens)-qty)<1e-8 and abs(sum(r["size"] for r in exits)-qty)<1e-8,"exit_proof_quantity_mismatch")
        require(all(datetime.fromisoformat(r["created_at"]).timestamp()>=created for r in opens+exits),"exit_proof_time_mismatch")
        # No unrelated fills in the completed position cycle.
        indexes=[i for i,r in enumerate(fills) if r["fill_id"] in set(ids)]
        cycle=fills[min(indexes):max(indexes)+1]
        require([r["fill_id"] for r in cycle]==entry_ids+exit_ids,"exit_proof_ambiguous_inventory")
        kinds={r["fill_type"] for r in exits}
        reason=proof["reason"]
        if reason=="liquidation_verified":
            require("liquidation" in kinds and kinds<= {"normal","liquidation","adl","settlement"},"exit_proof_liquidation_mismatch")
            label="LIQUIDATION"
        elif reason=="exchange_forced_exit_verified":
            require(bool(kinds & {"adl","settlement"}) and kinds<= {"normal","adl","settlement"},"exit_proof_forced_mismatch")
            label="EXCHANGE_FORCED_EXIT"
        elif reason in ("external_close_verified","native_stop_verified"):
            require(kinds=={"normal"},"exit_proof_normal_exit_mismatch")
            label="EXTERNAL_CLOSE" if reason=="external_close_verified" else "NATIVE_STOP"
        else:raise ValueError("exit_proof_reason_unknown")
        for exit_oid in {r["order_id"] for r in exits}:
            matching=[r for r in exits if r["order_id"]==exit_oid]
            require({r["fill_id"] for r in matching}=={r["fill_id"] for r in by_order[exit_oid]},"exit_proof_partial_order")
            require(exit_oid not in owned or (owned[exit_oid]=="NATIVE_STOP" and label=="NATIVE_STOP"),"exit_proof_order_overlap")
            owned[exit_oid]=label
            expected[exit_oid]=sum(r["size"] for r in matching)
        seen.update(ids);attributed+=len(exits)
    return attributed

def analyze_fills(rows,owned,expected,unknown,position_size,value):
    known=[r for r in rows if r["order_id"] in owned]
    unowned=len(rows)-len(known)
    totals={}
    for r in known:totals[r["order_id"]]=totals.get(r["order_id"],0)+r["size"]
    missing=sum(abs(totals.get(k,0)-n)>1e-8 for k,n in expected.items())
    inventory=sum(r["size"]*(1 if r["side"]=="buy" else -1) for r in known)
    complete=not (unknown or unowned or missing) and abs(inventory-position_size)<1e-8
    # Do not publish a misleading closed P&L for incomplete ownership/coverage.
    trips=reconstruct_completed_round_trips(known,value) if complete else []
    for r in trips:r["attribution"]="verified_strategy_order_ids"
    net=sum(r["net_pnl_usd"] for r in trips) if complete else None
    public=[dict((k,v) for k,v in r.items() if k not in ("fill_id","order_id"))|{"attribution":owned.get(r["order_id"],"unattributed")} for r in reversed(rows)]
    return dict(fill_count=len(rows),owned_fill_count=len(known),unattributed_fill_count=unowned,missing_fill_orders=missing,unverified_orders=unknown,inventory_matches=abs(inventory-position_size)<1e-8,coverage_complete=complete,actual_fills_verified=bool(known) and complete,closed_trades=len(trips) if complete else None,net_before_funding_usd=round(net,4) if net is not None else None,commissions_usd=round(sum(r["commission"] for r in known),6) if complete else None,estimated_gst_usd=round(sum(r["commission"] for r in known)*.18,6) if complete else None,round_trips=list(reversed(trips)),fills=public)

def audit(root):
    root=Path(root);state=root/"shared/lead-lag-subaccount1";state.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock=open(state/"audit.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    api,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
    other,uid2=private_credentials(root/"shared/lane-env/multi_btc_b.env")
    api.session.close();api.session=AuditSession()
    other.session.close()
    # The verified writer manifest records the independently authenticated main account.
    verify_account(api,uid,str(json.loads((state/"ownership.json").read_text())["main_uid"]),uid2)
    # Dedicated service file was created just before the first writer start.
    unit=Path.home()/".config/systemd/user/delta-algo-demo-lead-lag-subaccount1.service"
    start=unit.stat().st_mtime-60
    cache_path=state/"audit-order-cache.json"
    raw_cache=json.loads(cache_path.read_text()) if cache_path.exists() else {}
    if raw_cache:
        require(raw_cache.get("uid")==str(uid),"audit_cache_identity_mismatch")
    cache=raw_cache.get("orders",{})
    health={}
    try:health=json.loads((state/"health.json").read_text())
    except (OSError,ValueError):pass
    report=dict(schema=1,checked_at=time.time(),account="Subaccount 1",mode="demo",identity_verified=True,account_equity_usd=None,lanes={},funding_included=False,gst_estimated=True)
    try:
        w=api.wallet();equity=float(w["meta"]["net_equity"])
        if math.isfinite(equity):report["account_equity_usd"]=equity
    except Exception:pass
    for asset,(_,_,value) in SPECS.items():
        item=dict(status="unavailable")
        try:
            p=product_spec(api,asset);pid=int(p["id"])
            with connect_read(state/(asset+".sqlite3")) as db:
                require([tuple(r) for r in db.execute("SELECT uid,pid FROM identity")]==[(str(uid),pid)],"wrong_journal_identity")
                first=db.execute("SELECT min(created) FROM intents").fetchone()[0]
                owned,expected,timeline,unknown=order_evidence(api,db,cache,asset,pid)
                proofs=read_exit_proofs(db)
            db.close()
            fills=fetch_fills(api,pid,min(start,float(first)) if first is not None else start)
            with connect_read(state/(asset+".sqlite3")) as db:
                verify_native_terminal_fills(db,fills,pid)
            db.close()
            pos=api.position(pid)
            if isinstance(pos,list):require(len(pos)<=1,"position_schema");pos=pos[0] if pos else {"size":0}
            size=float(pos["size"]);require(math.isfinite(size),"invalid_position")
            orders=api.open_orders(pid)
            require(isinstance(orders,list) and all(int(o["product_id"])==pid for o in orders),"order_schema")
            # No raw account/order IDs in dashboard snapshot.
            recovered=apply_exit_proofs(fills,owned,expected,proofs,cache,asset,pid)
            item=analyze_fills(fills,owned,expected,unknown,size,value)
            item["recovered_exit_fills"]=recovered
            item.update(status="checked",position_contracts=size,position_entry_price=float(pos["entry_price"]) if size else None,open_orders=len(orders),order_intents=len(timeline),orders=timeline[::-1])
        except Exception as exc:
            item=dict(status="unavailable",error_type=type(exc).__name__)
            if isinstance(exc,ValueError) and str(exc).startswith("exit_proof_") and str(exc).replace("_","").isalnum():item["error_code"]=str(exc)
        report["lanes"][asset]=item
    api.session.close()
    for path,data in ((cache_path,{"uid":str(uid),"orders":cache}),(state/"fill-audit.json",report)):
        tmp=path.with_suffix(".tmp");tmp.write_text(json.dumps(data,allow_nan=False));tmp.chmod(0o600);tmp.replace(path)
    print("LEAD_LAG_FILL_AUDIT",json.dumps({"lanes":{a:{k:v for k,v in l.items() if k not in ("orders","fills","round_trips")} for a,l in report["lanes"].items()},"identity_verified":True}),flush=True)
    if any(l["status"]!="checked" for l in report["lanes"].values()):raise SystemExit(2)

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument("--root",required=True);a=p.parse_args()
    try:audit(a.root)
    except Exception as exc:
        print("LEAD_LAG_FILL_AUDIT_FAILED",type(exc).__name__,flush=True)
        raise SystemExit(1)
