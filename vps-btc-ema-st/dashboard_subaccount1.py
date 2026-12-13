"""Read-only dashboard projection of the independent audit and writer heartbeat."""
import json,math,time
from pathlib import Path

def read_json(path):
    try:return json.loads(path.read_text())
    except (OSError,ValueError):return {}

def rust_writer_state(health,lane):
    """Native status projection. A writer heartbeat is never a fill audit."""
    status=lane.get("status")
    if lane.get("halted") is True:
        return "recovering" if isinstance(status,str) and status.startswith("recovery_") else "halted"
    if lane.get("pending") is True or (isinstance(status,str) and status.startswith("reconcile:")):
        return "reconciling"
    if isinstance(status,str) and status.startswith("recovery_"):
        return "recovering"
    if status=="ready_no_intent":
        if health.get("private_authenticated_heartbeat") is True and health.get("signal_receiver_alive") is True and lane.get("worker_alive") is True and lane.get("pending") is False:
            q=lane.get("demo_quote_age")
            if isinstance(q,(int,float)) and not isinstance(q,bool) and math.isfinite(q) and 0<=q<=2:
                return "monitoring"
        return "degraded"
    if status in ("signal_unavailable","transport_unverified","blocked","halted_foreign","halted_recovery_integrity","halted_recovery_ineligible"):
        return "halted" if isinstance(status,str) and status.startswith("halted") else "degraded"
    if status in ("verify_stop_amend","verify_previous_stop_attempt","verify_flat_stop_cancel","reconcile_emergency_close","flat_exit_reconciled"):
        return "reconciling"
    return "health_unverified"

def finite_optional(x,minimum=0,maximum=None):
    return x if isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) and x>=minimum and (maximum is None or x<=maximum) else None

def snapshot(root,service_active,now=None):
    now=time.time() if now is None else now
    state=Path(root)/"shared/lead-lag-subaccount1"
    health=read_json(state/"health.json");audit=read_json(state/"fill-audit.json")
    def age(x):
        try:
            v=now-float(x)
            return v if math.isfinite(v) and v>=-2 else None
        except (TypeError,ValueError):return None
    ha=age(health.get("at"));aa=age(audit.get("checked_at"))
    hvalid=service_active and ha is not None and ha<=15 and health.get("mode")=="demo" and health.get("order_writing_enabled") is True
    if health.get("runtime")=="rust":hvalid=hvalid and ha>=0 and health.get("account")=="Subaccount 1"
    valid=aa is not None and aa<=180 and audit.get("schema")==1 and audit.get("mode")=="demo" and audit.get("identity_verified") is True
    result=dict(account="Subaccount 1",mode="demo",service_active=service_active,heartbeat_age_seconds=ha,audit_age_seconds=aa,order_writing_enabled=hvalid,audit_fresh=valid,account_equity_usd=audit.get("account_equity_usd") if valid else None,funding_included=False,gst_estimated=True,lanes=[])
    for asset in ("BTC","ETH"):
        h=health.get("lanes",{}).get(asset,{}) if hvalid else {}
        a=audit.get("lanes",{}).get(asset,{}) if valid else {}
        native=hvalid and health.get("runtime")=="rust"
        status=rust_writer_state(health,h) if native else h.get("status","offline" if not service_active else "health_unverified")
        if native and status=="monitoring" and not (valid and a.get("status")=="checked" and a.get("coverage_complete") is True):status="health_unverified"
        result["lanes"].append(dict(asset=asset,label=asset+" · Lead-Lag B · Bid/Ask",status=status,runtime="rust" if native else "python" if hvalid else None,recovery_probes=finite_optional(h.get("recovery_probes"),0,3) if native else None,recovery_eligible_at=finite_optional(h.get("recovery_eligible_at")) if native else None,error=h.get("error"),demo_quote_age=finite_optional(h.get("demo_quote_age")),pending=h.get("pending"),audit=a if a.get("status")=="checked" else {"status":"unavailable","error_type":a.get("error_type")},configured_lots=5,configured_leverage=10))
    return result
