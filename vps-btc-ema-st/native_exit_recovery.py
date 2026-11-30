"""Evidence-only reconciliation of an ambiguous close racing the original native stop."""
import json,math,time
from datetime import datetime
from delta import DeltaOrderNotFound

REASONS=frozenset(("protective_stop_already_crossed_by_mark","native_stop_guard_crossed_before_edit"))
HALT="Order result ambiguous; reconcile exchange manually"

def eligible(active,exit_state,intents,pid):
    if not isinstance(active,dict) or not isinstance(exit_state,dict) or exit_state.get("reason") not in REASONS or len(intents)!=1:
        return False
    try:
        i=intents[0];p=json.loads(i["payload_json"])
        return (i["action"]=="reduce_only_close" and p["client_order_id"]==i["client_id"]
            and p["reduce_only"] is True and p["order_type"]=="market_order"
            and int(p["product_id"])==int(pid) and int(active["stop_id"])>0
            and int(p["size"])==abs(int(active["size"]))>0
            and p["side"]==("sell" if active["side"]=="buy" else "buy")
            and active["side"] in ("buy","sell")
            and int(active["size"])*(1 if active["side"]=="buy" else -1)>0
            and float(active["entry_time"])<=float(exit_state["time"]))
    except (KeyError,TypeError,ValueError,OverflowError):return False

def size(payload):
    if isinstance(payload,list):
        if not payload:return 0
        if len(payload)!=1:raise ValueError("unexpected position list")
        payload=payload[0]
    v=float(payload["size"])
    if not math.isfinite(v) or v!=int(v):raise ValueError("invalid position size")
    return int(v)

def observe(api,active,exit_state,intents,pid,tick):
    """Never writes to the exchange. Return closed only with exact native fill evidence."""
    if not eligible(active,exit_state,intents,pid):return "unsafe"
    i=intents[0]
    try:
        api.order_by_client_id(i["client_id"])
    except DeltaOrderNotFound:pass
    else:return "unsafe"  # original market exit exists; ordinary manual reconciliation required
    current=size(api.position(pid));orders=api.open_orders(pid)
    if not isinstance(orders,list):return "unsafe"
    if current:
        if current!=int(active["size"]) or len(orders)!=1:return "unsafe"
        o=orders[0]
        try:
            if (int(o["id"])==int(active["stop_id"]) and int(o["product_id"])==int(pid)
                and o["side"]==("sell" if current>0 else "buy") and o["reduce_only"] is True
                and o["stop_order_type"]=="stop_loss_order" and o["stop_trigger_method"]=="mark_price"
                and int(o["size"])==abs(current) and o["state"] in ("open","pending")
                and abs(float(o["stop_price"])-float(active["stop"]))<=tick/2):
                return "protected_pending"
        except (KeyError,TypeError,ValueError,OverflowError):pass
        return "unsafe"
    if orders:return "unsafe"
    begin=int(float(active["entry_time"])*1e6)
    total=0;seen=set();cursors=set();cursor=None
    for _ in range(40):
        page=api.fills_page(pid,begin,cursor)
        rows=page.get("result")
        if not isinstance(rows,list):return "unsafe"
        for row in rows:
            if int(row["product_id"])!=int(pid):return "unsafe"
            if row.get("fill_type")=="liquidation":return "unsafe"
            if str(row.get("order_id"))!=str(active["stop_id"]):continue
            fill_id=str(row["id"])
            if not fill_id or fill_id in seen:continue
            seen.add(fill_id)
            stamp=datetime.fromisoformat(str(row["created_at"]).replace("Z","+00:00")).timestamp()
            if stamp<float(active["entry_time"]) or row["side"]!=("sell" if active["side"]=="buy" else "buy"):return "unsafe"
            qty=float(row["size"])
            if not math.isfinite(qty) or qty<=0 or qty!=int(qty):return "unsafe"
            total+=int(qty)
        cursor=(page.get("meta") or {}).get("after")
        if len(rows)<50 or not cursor:break
        if cursor in cursors:return "unsafe"
        cursors.add(cursor)
    else:return "unsafe"
    if total!=abs(int(active["size"])):return "awaiting_fill" if total<abs(int(active["size"])) else "unsafe"
    if size(api.position(pid))!=0 or api.open_orders(pid)!=[]:return "unsafe"
    # Verify original ID again after observing the stop fill.
    try:api.order_by_client_id(i["client_id"])
    except DeltaOrderNotFound:return "closed"
    return "unsafe"

def finalize(db,active,exit_state,intents,pid,clear_halt=False):
    """Atomic local journal transition; call only after observe() == closed."""
    if not eligible(active,exit_state,intents,pid):raise ValueError("ineligible native exit")
    cid=intents[0]["client_id"]
    with db.db:
        if db.get("active")!=active or db.get("exit_pending")!=exit_state or db.unresolved()!=intents:
            raise ValueError("journal changed during reconciliation")
        halted=db.get("halted")
        if (clear_halt and halted!=HALT) or (not clear_halt and halted):raise ValueError("unexpected halt")
        db.db.execute("UPDATE intents SET status='native_stop_reconciled' WHERE client_id=? AND status='submitted_or_unknown'",(cid,))
        updates={"active":None,"exit_pending":None,"native_stop_verification":None,"native_exit_wait":None,
                 "closed_today":db.get("closed_today",0)+1,"fills_last_poll":0}
        if clear_halt:updates["halted"]=None
        for k,v in updates.items():
            db.db.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,json.dumps(v)))
        db.db.execute("INSERT INTO events(time_utc,level,kind,data_json) VALUES(strftime('%Y-%m-%dT%H:%M:%fZ','now'),?,?,?)",
                      ("WARN","ambiguous_exit_reconciled_native_stop",json.dumps({"client_id":cid,"stop_id":active["stop_id"],"size":active["size"],"position":0,"orders":0})))
