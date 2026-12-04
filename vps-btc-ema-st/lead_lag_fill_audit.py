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
            except Exception:unknown+=1;order=None
        if order:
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
    return dict(fill_count=len(rows),owned_fill_count=len(known),unattributed_fill_count=unowned,missing_fill_orders=missing,unverified_orders=unknown,inventory_matches=abs(inventory-position_size)<1e-8,coverage_complete=complete,actual_fills_verified=bool(known) and complete,closed_trades=len(trips) if complete else None,net_before_funding_usd=round(net,4) if net is not None else None,commissions_usd=round(sum(r["commission"] for r in known),6) if complete else None,estimated_gst_usd=round(sum(r["commission"] for r in known)*.18,6) if complete else None,round_trips=list(reversed(trips[-100:])),fills=public[:100])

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
            db.close()
            fills=fetch_fills(api,pid,min(start,float(first)) if first is not None else start)
            pos=api.position(pid)
            if isinstance(pos,list):require(len(pos)<=1,"position_schema");pos=pos[0] if pos else {"size":0}
            size=float(pos["size"]);require(math.isfinite(size),"invalid_position")
            orders=api.open_orders(pid)
            require(isinstance(orders,list) and all(int(o["product_id"])==pid for o in orders),"order_schema")
            # No raw account/order IDs in dashboard snapshot.
            item=analyze_fills(fills,owned,expected,unknown,size,value)
            item.update(status="checked",position_contracts=size,position_entry_price=float(pos["entry_price"]) if size else None,open_orders=len(orders),order_intents=len(timeline),orders=timeline[-100:][::-1])
        except Exception as exc:item=dict(status="unavailable",error_type=type(exc).__name__)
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
