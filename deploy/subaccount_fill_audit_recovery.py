"""Read-only auditor overlay. Exact exchange order history, no inferred fills.
Run with deployed writer directory on PYTHONPATH. Never modify writer/journals.
"""
import argparse,collections,json,math,os,time
from pathlib import Path
import lead_lag_fill_audit as base

def error_category(exc):
    import re
    name=type(exc).__name__
    reason=getattr(exc,"reason",None)
    if isinstance(reason,str) and re.fullmatch(r"[A-Z0-9_]{1,80}",reason):
        return name+":"+reason
    status=re.match(r"HTTP (\d{3})\b",str(exc))
    if status:return name+":HTTP_"+status.group(1)
    if isinstance(exc,ValueError) and re.fullmatch(r"[a-z_]{1,80}",str(exc)):
        return name+":"+str(exc)
    return name

def history(api,pid,start):
    result={};cursor=None;seen=set()
    for _ in range(40):
        p={"product_ids":pid,"start_time":int(start*1e6),"page_size":50}
        if cursor:p["after"]=cursor
        data=api.request("GET","/v2/orders/history",params=p,auth=True,envelope=True)
        rows=data.get("result");base.require(isinstance(rows,list),"history_schema")
        for o in rows:
            base.require(int(o["product_id"])==pid,"history_product_mismatch")
            cid=o.get("client_order_id")
            if not cid:continue
            base.require(o.get("id") is not None and o.get("state") in ("closed","cancelled"),"history_nonterminal_order")
            if cid in result:base.require(result[cid]==o,"history_duplicate_client_id")
            result[cid]=o
        cursor=(data.get("meta") or {}).get("after")
        if not cursor:
            base.require(len(rows)<50,"history_full_page_without_cursor")
            return result
        base.require(cursor not in seen,"history_repeated_cursor");seen.add(cursor)
    raise ValueError("history_pagination_limit")

def verified(o,cid,pid,payload,action):
    base.require(str(o["client_order_id"])==cid and int(o["product_id"])==pid and o["side"]==payload["side"] and int(o["size"])==int(payload["size"]),"order_identity_mismatch")
    size=int(o["size"]);unfilled=int(o["unfilled_size"])
    base.require(0<=unfilled<=size and o.get("id") is not None,"order_size_invalid")
    base.require(o["state"] in ("closed","cancelled"),"order_not_terminal")
    return dict(order_id=str(o["id"]),state=str(o["state"]),filled=size-unfilled,size=size,side=o["side"],action=action)

def order_evidence(api,db,cache,asset,pid):
    rows=db.execute("SELECT cid,action,payload,status,created FROM intents ORDER BY created").fetchall()
    unresolved=[r for r in rows if cache.get(asset+":"+r["cid"],{}).get("state") not in ("closed","cancelled")]
    counts=collections.Counter();hist={}
    if unresolved:
        try:hist=history(api,pid,min(float(r["created"]) for r in unresolved)-60)
        except Exception as e:counts["history:"+error_category(e)]+=1
    unknown=0;owned={};expected={};timeline=[];fallback=0
    for r in rows:
        payload=json.loads(r["payload"]);cid=r["cid"];action=r["action"];key=asset+":"+cid
        base.require(int(payload["product_id"])==pid and payload["client_order_id"]==cid,"journal_product_mismatch")
        order=cache.get(key)
        if not order or order.get("state") not in ("closed","cancelled"):
            order=None
            try:
                if cid in hist:
                    order=verified(hist[cid],cid,pid,payload,action);counts["recovered_bulk"]+=1
                elif fallback<6:
                    fallback+=1
                    order=verified(api.order_by_client_id(cid),cid,pid,payload,action);counts["recovered_lookup"]+=1
                else:counts["lookup_budget_deferred"]+=1
                if order:cache[key]=order
            except Exception as e:
                counts["lookup:"+error_category(e)]+=1
        if order:
            base.require(order["action"]==action and order["side"]==payload["side"] and order["size"]==int(payload["size"]) and 0<=order["filled"]<=order["size"],"cached_order_mismatch")
            oid=order["order_id"];base.require(oid not in owned,"duplicate_order_id")
            owned[oid]=action;expected[oid]=order["filled"]
        else:unknown+=1
        timeline.append(dict(at=base.utc(r["created"]),action=action,journal_status=r["status"],exchange_status=order["state"] if order else "unverified",filled_contracts=order["filled"] if order else None))
    active_row=db.execute("SELECT v FROM lane_state WHERE k='active'").fetchone()
    active=json.loads(active_row[0]) if active_row else None
    if active and active.get("stop_id") and active.get("entry_cid"):
        e=cache.get(asset+":"+active["entry_cid"])
        if e and e["action"].startswith("OPEN"):
            cache[asset+":stop:"+str(active["stop_id"])]=dict(order_id=str(active["stop_id"]),action="NATIVE_STOP")
    for k,v in cache.items():
        if k.startswith(asset+":stop:"):
            base.require(v["order_id"] not in owned,"native_stop_order_overlap")
            owned[v["order_id"]]="NATIVE_STOP"
    print("AUDIT_MAPPING_RECOVERY",json.dumps(dict(asset=asset,intents=len(rows),unverified=unknown,history_matches=len(hist),categories=dict(counts))),flush=True)
    return owned,expected,timeline,unknown

def preserve_verified(root):
    state=Path(root)/"shared/lead-lag-subaccount1"
    src=state/"fill-audit.json";dest=state/"last-complete-fill-audit.json"
    try:r=json.loads(src.read_text())
    except (OSError,ValueError):return
    if r.get("identity_verified") is not True or r.get("mode")!="demo" or r.get("schema")!=1:return
    try:old=json.loads(dest.read_text())
    except (OSError,ValueError):old={}
    if old.get("schema")!=1 or old.get("mode")!="demo" or old.get("identity_verified") is not True:old={"schema":1,"mode":"demo","identity_verified":True,"lanes":{}}
    for a,l in r.get("lanes",{}).items():
        if a not in ("BTC","ETH"):continue
        if l.get("status")=="checked" and l.get("coverage_complete") is True and isinstance(l.get("round_trips"),list) and l.get("closed_trades")==len(l["round_trips"]):
            old["lanes"][a]=dict(checked_at=r["checked_at"],audit=l)
    if old["lanes"]:
        tmp=dest.with_suffix(".tmp");tmp.write_text(json.dumps(old,allow_nan=False));tmp.chmod(0o600);tmp.replace(dest)

def main(root):
    base.order_evidence=order_evidence
    preserve_verified(root)
    try:base.audit(root)
    finally:preserve_verified(root)

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser();p.add_argument("--root",required=True);a=p.parse_args()
    try:main(a.root)
    except Exception as e:
        print("AUDIT_RECOVERY_FAILED",error_category(e),flush=True)
        raise SystemExit(1)
