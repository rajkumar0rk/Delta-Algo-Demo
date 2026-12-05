"""Authenticated Demo exit evidence: flat alone never proves a fill."""
import json,math
from lead_lag_demo_orders import SafetyError,DEMO
from lead_lag_fill_audit import fetch_fills
from preliq import reported_liquidation
from delta import DeltaOrderNotFound
from pathlib import Path
from lead_lag_failure_log import position_fields

def actual_liquidation(api,p,pid,entry,side,diagnostic=None):
    diagnostic=diagnostic if diagnostic is not None else {}
    diagnostic.update(source="realtime_position",realtime_position=position_fields(p))
    if p.get("liquidation_price") not in (None,""):
        return reported_liquidation(p,side,entry)
    diagnostic["source"]="margined_positions"
    all_rows=api.account_positions()
    rows=[r for r in all_rows if int(r.get("product_id",-1))==pid]
    diagnostic["margined_match_count"]=len(rows)
    diagnostic["margined_position"]=position_fields(rows[0]) if len(rows)==1 else None
    if len(rows)!=1:raise SafetyError("liquidation_position_not_available")
    r=rows[0]
    if float(r.get("size",0))!=p["size"] or not math.isclose(float(r["entry_price"]),entry,rel_tol=0,abs_tol=1e-6):
        raise SafetyError("liquidation_position_mismatch")
    return reported_liquidation(r,side,entry)

def historical_entry(api,pid,active,journal,payload,action,asset=None,cache_path=None):
    cid=active["entry_cid"];size=abs(int(active["size"]))
    def check(o):
        if str(o.get("client_order_id"))!=cid or int(o["product_id"])!=pid or o["side"]!=payload["side"] or int(o["size"])!=int(payload["size"]) or o["state"] not in ("closed","cancelled") or int(o["size"])-int(o["unfilled_size"])!=size:
            raise SafetyError("entry_order_mismatch")
        return str(o["id"])
    try:return check(api.order_by_client_id(cid))
    except DeltaOrderNotFound:
        if not asset or cache_path is None:raise
    # The independent authenticated audit persisted this exact client-id to
    # exchange-id mapping after checking product, direction and order size.
    # Bind it to the same journal/account and revalidate current fill inventory.
    ids=journal.execute("SELECT uid,pid FROM identity").fetchall()
    if len(ids)!=1 or int(ids[0][1])!=pid:raise SafetyError("audit_journal_identity_mismatch")
    cache=json.loads(Path(cache_path).read_text())
    if str(cache.get("uid"))!=str(ids[0][0]):raise SafetyError("audit_cache_identity_mismatch")
    if payload.get("client_order_id")!=cid:raise SafetyError("entry_payload_identity_mismatch")
    record=cache.get("orders",{}).get(asset+":"+cid)
    if not record or record.get("state") not in ("closed","cancelled") or record.get("action")!=action or record.get("side")!=payload["side"] or record.get("size")!=int(payload["size"]) or record.get("filled")!=size:raise SafetyError("historical_entry_cache_unverified")
    oid=str(record.get("order_id",""))
    if not oid.isdigit() or int(oid)<=0:raise SafetyError("historical_entry_order_id_invalid")
    try:
        o=api.request("GET","/v2/orders/"+oid,auth=True)
        if check(o)!=oid:raise SafetyError("historical_entry_order_id_mismatch")
    except DeltaOrderNotFound:
        # Historical lookup unavailable: previously authenticated immutable
        # terminal order identity plus fresh complete exchange fills required.
        pass
    return oid

def flat_exit_evidence(api,pid,active,journal,asset=None,cache_path=None):
    if api.conf.base_url!=DEMO:raise SafetyError("demo_only")
    cid=active["entry_cid"];size=int(active["size"])
    if not size:raise SafetyError("invalid_active_size")
    row=journal.execute("SELECT action,payload,status,created FROM intents WHERE cid=?",(cid,)).fetchone()
    if not row or row[2]!="reconciled":raise SafetyError("entry_not_reconciled")
    action,raw,_,created=row;payload=json.loads(raw)
    side="buy" if size>0 else "sell";exit_side="sell" if size>0 else "buy"
    if action!=("OPEN_LONG" if size>0 else "OPEN_SHORT") or payload["side"]!=side or int(payload["product_id"])!=pid:
        raise SafetyError("entry_ownership_mismatch")
    oid=historical_entry(api,pid,active,journal,payload,action,asset,cache_path)
    stop_id=str(active.get("stop_id") or "")
    inventory=0.;opened=0.;closed=0.;exits=[];entry_ids=[];entry_cost=0.;entry_prices_complete=True
    for r in fetch_fills(api,pid,created):
        qty=r["size"]
        if r["order_id"]==oid:
            if r["side"]!=side or exits:raise SafetyError("unexpected_entry_fill_sequence")
            opened+=qty;inventory+=qty;entry_ids.append(r["fill_id"])
            if "price" in r:entry_cost+=qty*r["price"]
            else:entry_prices_complete=False
        else:
            if opened!=abs(size) or r["side"]!=exit_side or not 0<qty<=inventory:
                raise SafetyError("ambiguous_external_fill_sequence")
            if r["fill_type"] not in ("normal","liquidation","adl","settlement"):raise SafetyError("unknown_exit_fill_type")
            inventory-=qty;closed+=qty;exits.append(r)
    if opened!=abs(size) or closed!=abs(size) or inventory or not exits:raise SafetyError("flat_exit_fill_coverage_incomplete")
    if entry_prices_complete and not math.isclose(entry_cost/opened,float(active["entry"]),rel_tol=1e-7,abs_tol=1e-6):raise SafetyError("entry_fill_price_mismatch")
    if not entry_prices_complete and cache_path is not None:raise SafetyError("entry_fill_price_missing")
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
