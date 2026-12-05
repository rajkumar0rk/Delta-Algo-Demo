"""Authenticated Demo exit evidence: flat alone never proves a fill."""
import json,math
from lead_lag_demo_orders import SafetyError,DEMO
from lead_lag_fill_audit import fetch_fills
from preliq import reported_liquidation

def actual_liquidation(api,p,pid,entry,side):
    if p.get("liquidation_price") not in (None,""):
        return reported_liquidation(p,side,entry)
    rows=[r for r in api.account_positions() if int(r.get("product_id",-1))==pid]
    if len(rows)!=1:raise SafetyError("liquidation_position_not_available")
    r=rows[0]
    if float(r.get("size",0))!=p["size"] or not math.isclose(float(r["entry_price"]),entry,rel_tol=0,abs_tol=1e-6):
        raise SafetyError("liquidation_position_mismatch")
    return reported_liquidation(r,side,entry)

def flat_exit_evidence(api,pid,active,journal):
    if api.conf.base_url!=DEMO:raise SafetyError("demo_only")
    cid=active["entry_cid"];size=int(active["size"])
    if not size:raise SafetyError("invalid_active_size")
    row=journal.execute("SELECT action,payload,status,created FROM intents WHERE cid=?",(cid,)).fetchone()
    if not row or row[2]!="reconciled":raise SafetyError("entry_not_reconciled")
    action,raw,_,created=row;payload=json.loads(raw)
    side="buy" if size>0 else "sell";exit_side="sell" if size>0 else "buy"
    if action!=("OPEN_LONG" if size>0 else "OPEN_SHORT") or payload["side"]!=side or int(payload["product_id"])!=pid:
        raise SafetyError("entry_ownership_mismatch")
    order=api.order_by_client_id(cid)
    if str(order.get("client_order_id"))!=cid or int(order["product_id"])!=pid or order["side"]!=side or int(order["size"])!=int(payload["size"]) or order["state"] not in ("closed","cancelled") or int(order["size"])-int(order["unfilled_size"])!=abs(size):
        raise SafetyError("entry_order_mismatch")
    oid=str(order["id"]);stop_id=str(active.get("stop_id") or "")
    inventory=0.;opened=0.;closed=0.;exits=[];entry_ids=[]
    for r in fetch_fills(api,pid,created):
        qty=r["size"]
        if r["order_id"]==oid:
            if r["side"]!=side or exits:raise SafetyError("unexpected_entry_fill_sequence")
            opened+=qty;inventory+=qty;entry_ids.append(r["fill_id"])
        else:
            if opened!=abs(size) or r["side"]!=exit_side or not 0<qty<=inventory:
                raise SafetyError("ambiguous_external_fill_sequence")
            if r["fill_type"] not in ("normal","liquidation","adl","settlement"):raise SafetyError("unknown_exit_fill_type")
            inventory-=qty;closed+=qty;exits.append(r)
    if opened!=abs(size) or closed!=abs(size) or inventory or not exits:raise SafetyError("flat_exit_fill_coverage_incomplete")
    if any(r["fill_type"]=="liquidation" for r in exits):reason="liquidation_verified"
    elif any(r["fill_type"] in ("adl","settlement") for r in exits):reason="exchange_forced_exit_verified"
    elif stop_id and all(r["order_id"]==stop_id and r["fill_type"]=="normal" for r in exits):
        o=api.request("GET","/v2/orders/"+stop_id,auth=True)
        if str(o["id"])!=stop_id or int(o["product_id"])!=pid or o["side"]!=exit_side or o.get("reduce_only") is not True or o.get("stop_order_type")!="stop_loss_order" or o.get("stop_trigger_method")!="mark_price" or o.get("state") not in ("closed","cancelled") or int(o["size"])-int(o["unfilled_size"])!=abs(size):
            raise SafetyError("native_stop_fill_unverified")
        reason="native_stop_verified"
    else:reason="external_close_verified"
    return dict(reason=reason,entry_cid=cid,entry_order_id=oid,entry_fill_ids=entry_ids,closed_size=abs(size),fills=exits)

def save_exit(journal,proof):
    journal.execute("CREATE TABLE IF NOT EXISTS exit_evidence(entry_cid TEXT PRIMARY KEY,payload TEXT NOT NULL)")
    journal.execute("INSERT OR REPLACE INTO exit_evidence VALUES(?,?)",(proof["entry_cid"],json.dumps(proof,allow_nan=False)))
