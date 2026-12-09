"""Read-only exchange proof for the original unresolved XAUT intent.
Never print credential, account ID, client order ID, raw order or fill bodies.
"""
import os,sys,time,json,sqlite3,math
from pathlib import Path
root=Path.home()/"delta-algo-demo"
sys.path.insert(0,str(root/"current/vps-btc-ema-st"))
from lead_lag_demo_orders import private_credentials
api,uid=private_credentials(root/"shared/lane-env/multi_btc_a.env")
def emit(tag,**x):print(tag,json.dumps(x,allow_nan=False),flush=True)
def number(x):
    try:return math.isfinite(float(x))
    except (ValueError,TypeError,OverflowError):return False
def fields(v,keys):return {k:{"present":k in v,"numeric":number(v.get(k)),"type":type(v.get(k)).__name__} for k in keys}
def check(label,fn):
    try:return fn()
    except Exception as ex:
        # Only fixed error class; never emit a raw response.
        emit("XAUT_PROBE_ERROR",stage=label,error_type=type(ex).__name__)
        return None
state=root/"shared/xaut-r19-subaccount1"
with sqlite3.connect((state/"XAUT.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    s=json.loads(db.execute("SELECT data FROM state WHERE id=1").fetchone()[0])
    p=s.get("pending")
    emit("XAUT_LOCAL_INTENT",pending=bool(p),active=bool(s.get("active")),uid_match=str(s.get("uid"))==str(uid),pid_valid=number(s.get("pid")),pending_age_s=round(time.time()-p["created"],2) if p else None,reduce_only=p["payload"]["reduce_only"] if p else None,order_count=db.execute("SELECT count(*) FROM orders").fetchone()[0],trade_count=db.execute("SELECT count(*) FROM trades").fetchone()[0])
assert str(s["uid"])==str(uid)
assert str(api.account_identity()["user_id"])==str(uid)
pid=int(s["pid"])
prod=check("product",lambda:api.product("XAUTUSD"))
if isinstance(prod,dict):emit("XAUT_PRODUCT_FIELDS",fields=fields(prod,["id","contract_value","tick_size"]),symbol_verified=prod.get("symbol")=="XAUTUSD",pid_match=int(prod["id"])==pid)
pos=check("position",lambda:api.position(pid))
if isinstance(pos,list):pos=pos[0] if len(pos)==1 else {"size":0} if len(pos)==0 else {}
if isinstance(pos,dict):emit("XAUT_POSITION_FIELDS",fields=fields(pos,["size","product_id","entry_price"]),size=float(pos["size"]) if number(pos.get("size")) else None)
orders=check("open_orders",lambda:api.open_orders(pid))
if isinstance(orders,list):emit("XAUT_OPEN_ORDERS",count=len(orders),matching_pending=sum(str(r.get("client_order_id"))==str(p["payload"]["client_order_id"]) for r in orders) if p else 0)
q=check("ticker",lambda:api.ticker("XAUTUSD"))
if isinstance(q,dict):
    emit("XAUT_TICKER_FIELDS",fields=fields(q,["close","mark_price","timestamp"]),quotes=fields(q.get("quotes") or {},["best_bid","best_ask","bid_size","ask_size"]))
if p:
    cid=p["payload"]["client_order_id"]
    o=check("original_order",lambda:api.order_by_client_id(cid))
    if isinstance(o,dict):
        emit("XAUT_ORIGINAL_ORDER",terminal=o.get("state") in ("closed","cancelled"),state=o.get("state") if o.get("state") in ("closed","cancelled","pending","open") else "other",client_match=str(o.get("client_order_id"))==cid,side_match=o.get("side")==p["payload"]["side"],fields=fields(o,["id","size","unfilled_size","product_id"]),size=float(o["size"]) if number(o.get("size")) else None,unfilled=float(o["unfilled_size"]) if number(o.get("unfilled_size")) else None)
        start=p["created"]-10
        seen=set();matches=[];pages=0;cursor=None;complete=False
        for _ in range(40):
            page=check("fills_page",lambda:api.fills_page(pid,int(start*1e6),cursor))
            if not isinstance(page,dict) or not isinstance(page.get("result"),list):break
            pages+=1
            for row in page["result"]:
                if str(row.get("order_id"))==str(o.get("id")):
                    meta=row.get("meta_data") or {}
                    matches.append(dict(fields=fields(row,["product_id","size","price","commission"]),id_present=bool(row.get("id")),time_present=bool(row.get("created_at")),side_match=row.get("side")==p["payload"]["side"],normal=row.get("fill_type")=="normal",liquidation_fee_field_present="liquidation_fee_in_settling_asset" in meta,size=float(row["size"]) if number(row.get("size")) else None))
            cursor=(page.get("meta") or {}).get("after")
            if not cursor:complete=len(page["result"])<50;break
            if cursor in seen:break
            seen.add(cursor)
        emit("XAUT_ORIGINAL_FILL_EVIDENCE",pages=pages,complete=complete,matching_count=len(matches),matches=matches[:5])
api.session.close()
