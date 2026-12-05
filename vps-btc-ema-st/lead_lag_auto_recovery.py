"""Demo-only automatic recovery policy. No writes to the exchange here.
An emergency exit is eligible for rearm only after exact normal fills, flat
ownership, fresh private reads and a cooldown. Unknown POST outcomes are
reconciled, never retried. Genuine unsafe stops remain hard halts."""
import json,math
from delta import DeltaReadUnavailable,DeltaOrderNotFound
from lead_lag_demo_orders import SafetyError,DEMO
from lead_lag_exit_recovery import historical_entry
from lead_lag_fill_audit import fetch_fills

COOLDOWN_S=30.
PROBE_INTERVAL_S=5.
REQUIRED_PROBES=3
REPEAT_WINDOW_S=900.
# One reviewed legacy ETH safety exit, previously confirmed in authenticated
# audit at 13:48 and 16:09 IST, before exact failure logging was installed.
LEGACY_CLOSE_START=1796458404.
LEGACY_CLOSE_END=1796458405.

def transient_lookup(exc):
    return isinstance(exc,(DeltaReadUnavailable,DeltaOrderNotFound))

def transient_risk(context):
    if context.get("exception_type")=="DeltaReadUnavailable":return True
    if context.get("error_code")=="liquidation_position_not_available" and context.get("margined_match_count")==0:return True
    # An omitted field can be propagation delay, not an invalid numeric value.
    source=context.get("source")
    pos=context.get("margined_position" if source=="margined_positions" else "realtime_position") or {}
    return (context.get("error_code")=="exchange_liquidation_price is missing or non-numeric"
            and pos.get("liquidation_field_present") is False)

def reviewed_legacy_exit(asset,db,halt,last_failure):
    if asset!="ETH" or halt!="protective_stop_unverified" or last_failure is not None:return False
    row=db.execute("SELECT action,status,created FROM intents ORDER BY created DESC LIMIT 1").fetchone()
    return bool(row and row[0]=="CLOSE_LONG" and row[1]=="reconciled" and LEGACY_CLOSE_START<=row[2]<LEGACY_CLOSE_END)

# Explicitly scoped migration of the two authenticated, already-flat emergency
# exits caused by the old estimator. A new unsafe-stop event is NOT eligible.
REVIEWED_STOP_DEFECTS={
    "BTC":dict(at=1796467907.471376,close_from=1796467908.,close_to=1796467909.,action="CLOSE_SHORT",side="sell",entry_price=43968.,actual_liquidation_price=48254.88,exchange_stop=48378.1),
    "ETH":dict(at=1796474956.7844946,close_from=1796474957.,close_to=1796474958.,action="CLOSE_SHORT",side="sell",entry_price=1308.4,actual_liquidation_price=1432.698,exchange_stop=1435.65),
}

def reviewed_stop_defect(asset,db,halt,last_failure):
    expected=REVIEWED_STOP_DEFECTS.get(asset)
    if not expected or halt!="protective_stop_unverified" or not isinstance(last_failure,dict) or last_failure.get("reason")!="native_stop_outside_required_buffer":return False
    for key in ("at","side","entry_price","actual_liquidation_price","exchange_stop"):
        if last_failure.get(key)!=expected[key]:return False
    row=db.execute("SELECT action,status,created FROM intents ORDER BY created DESC LIMIT 1").fetchone()
    return bool(row and row[0]==expected["action"] and row[1]=="reconciled" and expected["close_from"]<=row[2]<expected["close_to"])

def closed_pair_evidence(api,pid,db,asset,cache_path):
    if api.conf.base_url!=DEMO:raise SafetyError("demo_only")
    rows=db.execute("SELECT cid,action,payload,status,created FROM intents ORDER BY created DESC LIMIT 2").fetchall()
    if len(rows)!=2:raise SafetyError("recovery_pair_missing")
    close,entry=rows
    ec,ea,er,es,et=entry;cc,ca,cr,cs,ct=close
    ep=json.loads(er);cp=json.loads(cr)
    qty=int(cp["size"])
    if not (es==cs=="reconciled" and et<ct and 0<qty<=int(ep["size"])<=5
            and (ea,ca,ep.get("side"),cp.get("side")) in (("OPEN_LONG","CLOSE_LONG","buy","sell"),("OPEN_SHORT","CLOSE_SHORT","sell","buy"))
            and ep.get("reduce_only") is False and cp.get("reduce_only") is True
            and ep.get("client_order_id")==ec and cp.get("client_order_id")==cc
            and int(ep["product_id"])==int(cp["product_id"])==pid):
        raise SafetyError("recovery_pair_identity_mismatch")
    eo=historical_entry(api,pid,dict(entry_cid=ec,size=qty),db,ep,ea,asset,cache_path)
    co=historical_entry(api,pid,dict(entry_cid=cc,size=qty),db,cp,ca,asset,cache_path)
    if eo==co:raise SafetyError("recovery_duplicate_order_identity")
    rows=fetch_fills(api,pid,et)
    opens=[];closes=[]
    for r in rows:
        if r["fill_type"]!="normal":raise SafetyError("recovery_non_normal_fill")
        if r["order_id"]==eo and r["side"]==ep["side"] and not closes:opens.append(r)
        elif r["order_id"]==co and r["side"]==cp["side"] and sum(x["size"] for x in opens)==qty:closes.append(r)
        else:raise SafetyError("recovery_foreign_or_ambiguous_fill")
    if sum(r["size"] for r in opens)!=qty or sum(r["size"] for r in closes)!=qty:raise SafetyError("recovery_fill_coverage_incomplete")
    return dict(entry_cid=ec,close_cid=cc,entry_order_id=eo,close_order_id=co,entry_fill_ids=[r["fill_id"] for r in opens],exit_fills=closes,contracts=qty)

def save_recovery(db,proof,reason,now):
    db.execute("CREATE TABLE IF NOT EXISTS auto_recovery_events(close_cid TEXT PRIMARY KEY,at REAL NOT NULL,reason TEXT NOT NULL,proof TEXT NOT NULL)")
    db.execute("INSERT INTO auto_recovery_events VALUES(?,?,?,?)",(proof["close_cid"],now,reason,json.dumps(proof,allow_nan=False)))
