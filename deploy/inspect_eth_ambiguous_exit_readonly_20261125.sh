#!/usr/bin/env bash
# Read-only ETH 1H Demo ambiguous exit check. Does not clear state.
set -Eeuo pipefail
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
PY="$APP/.venv/bin/python"
[[ -x "$PY" ]] || { echo "READONLY_ETH_BLOCKED=venv_missing";exit 2; }
PYTHONPATH="$APP" "$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys,time,hashlib,math
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1])
base=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/ETH_futures.env")
def die(code):raise SystemExit("READONLY_ETH_BLOCKED="+code)
if lane.get("MODE")!="demo" or lane.get("ASSET")!="ETH":die("unexpected_lane")
if not base.get("DELTA_DEMO_API_KEY") or not base.get("DELTA_DEMO_API_SECRET"):die("demo_creds_missing")
dbp=root/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
def h(v):return hashlib.sha256(str(v).encode()).hexdigest()[:10]
with sqlite3.connect(f"file:{dbp}?mode=ro",uri=True,timeout=10) as db:
 db.row_factory=sqlite3.Row
 db.execute("PRAGMA query_only=ON")
 def get(k):
  row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
  return json.loads(row[0]) if row else None
 active=get("active")
 exit_pending=get("exit_pending")
 halted=get("halted")
 identity=get("strategy_exchange_account_id")
 unresolved=[dict(x) for x in db.execute(
  "SELECT client_id,action,status,created_at,payload_json FROM intents WHERE status='submitted_or_unknown' ORDER BY created_at DESC LIMIT 30")]
 recent=[dict(x) for x in db.execute("SELECT time_utc,kind,level,data_json FROM events ORDER BY id DESC LIMIT 30")]
 journal_fills=db.execute("SELECT COUNT(*) FROM exchange_fills").fetchone()[0]
 print("ETH_JOURNAL",json.dumps({"halt":halted,
  "active":bool(active),"active_contracts":active.get("size") if isinstance(active,dict) else None,
  "active_side":active.get("side") if isinstance(active,dict) else None,
  "exit_pending":bool(exit_pending),
  "exit_reason":exit_pending.get("reason") if isinstance(exit_pending,dict) else None,
  "exit_age_s":round(time.time()-float(exit_pending["time"]),1) if isinstance(exit_pending,dict) else None,
  "unresolved_intents":len(unresolved),
  "intents":[{"ref":h(x["client_id"]),"action":x["action"],"age_s":int(time.time()-x["created_at"])} for x in unresolved],
  "journal_fills":journal_fills},sort_keys=True),flush=True)
 for e in recent:
  try: data=json.loads(e["data_json"])
  except: data={}
  data=data if isinstance(data,dict) else {}
  detail={k:data.get(k) for k in ("action","reason","category","error_type","size","expected","was_size")
          if k in data}
  if "client_id" in data:detail["client_ref"]=h(data["client_id"])
  if "order_id" in data:detail["order_ref"]=h(data["order_id"])
  print("ETH_EVENT",json.dumps({"at":e["time_utc"],"kind":e["kind"],
      "level":e["level"],"details":detail},sort_keys=True),flush=True)
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
 key=base["DELTA_DEMO_API_KEY"],secret=base["DELTA_DEMO_API_SECRET"]))
account=api.account_identity()
if str(account.get("user_id"))!=str(identity):die("different_demo_account")
product=api.product("ETHUSD")
pid=int(product["id"])
position=api.position(pid)
orders=result_list(api.open_orders(pid))
print("ETH_EXCHANGE",json.dumps({"position_contracts":position_size(position),
 "open_orders":len(orders),"account_matches":True,"product_matches":product.get("symbol")=="ETHUSD",
 "margin_mode":account.get("margin_mode")}),flush=True)
for x in unresolved:
 try:
  o=api.order_by_client_id(x["client_id"])
  print("ETH_INTENT_LOOKUP",json.dumps({"client_ref":h(x["client_id"]),
   "found":isinstance(o,dict),"order_ref":h(o.get("id")) if isinstance(o,dict) and o.get("id") else None,
   "state":o.get("state") if isinstance(o,dict) else None,
   "status":o.get("status") if isinstance(o,dict) else None,
   "product_matches":int(o.get("product_id") or 0)==pid if isinstance(o,dict) else False,
   "reduce_only":o.get("reduce_only") if isinstance(o,dict) else None,
   "side":o.get("side") if isinstance(o,dict) else None,
   "size":o.get("size") if isinstance(o,dict) else None,
   "filled_size":o.get("filled_size") if isinstance(o,dict) else None},sort_keys=True),flush=True)
 except Exception as e:
  print("ETH_INTENT_LOOKUP_ERROR",json.dumps({"client_ref":h(x["client_id"]),
   "error_type":type(e).__name__}),flush=True)
if exit_pending:
 start=max(0,int((float(exit_pending["time"])-4*3600)*1e6))
 try:
  data=api.fills_page(pid,start)
  fills=data.get("result",[]) if isinstance(data,dict) else []
  print("ETH_RECENT_FILLS",json.dumps({"count":len(fills),
   "rows":[{"order_ref":h(f.get("order_id")) if f.get("order_id") else None,
       "side":f.get("side"),"size":f.get("size"),
       "fill_type":f.get("fill_type"),"at":f.get("created_at")}
     for f in fills[:30] if isinstance(f,dict)]}),flush=True)
 except Exception as e:print("ETH_RECENT_FILLS_ERROR",type(e).__name__,flush=True)
# Closed-order history may retain client_order_id even when the single
# client-ID lookup returns 404 for a filled order.
try:
 start_us=max(0,int((float(exit_pending["time"])-4*3600)*1e6)) if exit_pending else int((time.time()-4*3600)*1e6)
 history=api.request("GET","/v2/orders/history",params={
     "product_ids":pid,"start_time":start_us,
     "end_time":int(time.time()*1e6),"page_size":50},
     auth=True,envelope=True)
 rows=history.get("result",[]) if isinstance(history,dict) else []
 if not isinstance(rows,list):rows=[]
 unresolved_ids={x["client_id"] for x in unresolved}
 fill_order_ids={str(f.get("order_id")) for f in fills if isinstance(f,dict) and f.get("order_id") is not None} if "fills" in locals() else set()
 found=[]
 for row in rows[:50]:
  if not isinstance(row,dict):continue
  oid=row.get("id")
  cid=row.get("client_order_id")
  if str(oid) in fill_order_ids or (cid is not None and str(cid) in unresolved_ids):
   found.append({
     "order_ref":h(oid) if oid is not None else None,
     "client_ref":h(cid) if cid is not None else None,
     "intent_client_match":str(cid) in unresolved_ids if cid is not None else False,
     "recent_fill_order_match":str(oid) in fill_order_ids if oid is not None else False,
     "state":row.get("state"),"side":row.get("side"),
     "size":row.get("size"),"unfilled_size":row.get("unfilled_size"),
     "reduce_only":row.get("reduce_only"),
     "product_matches":int(row.get("product_id") or 0)==pid,
   })
 print("ETH_ORDER_HISTORY",json.dumps({"rows_considered":len(rows),
     "matching_orders":found,"history_more_pages":bool((history.get("meta") or {}).get("after"))}),flush=True)
except Exception as e:
 print("ETH_ORDER_HISTORY_ERROR",type(e).__name__,flush=True)
print("READONLY_ETH_INSPECTION_COMPLETE")
PY
