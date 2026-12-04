"""Read-only dashboard projection of the independent audit and writer heartbeat."""
import json,math,time
from pathlib import Path

def read_json(path):
    try:return json.loads(path.read_text())
    except (OSError,ValueError):return {}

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
    valid=aa is not None and aa<=180 and audit.get("schema")==1 and audit.get("mode")=="demo" and audit.get("identity_verified") is True
    result=dict(account="Subaccount 1",mode="demo",service_active=service_active,heartbeat_age_seconds=ha,audit_age_seconds=aa,order_writing_enabled=hvalid,audit_fresh=valid,account_equity_usd=audit.get("account_equity_usd") if valid else None,funding_included=False,gst_estimated=True,lanes=[])
    for asset in ("BTC","ETH"):
        h=health.get("lanes",{}).get(asset,{}) if hvalid else {}
        a=audit.get("lanes",{}).get(asset,{}) if valid else {}
        result["lanes"].append(dict(asset=asset,label=asset+" · Lead-Lag B · Bid/Ask",status=h.get("status","offline" if not service_active else "health_unverified"),error=h.get("error"),demo_quote_age=h.get("demo_quote_age"),pending=h.get("pending"),audit=a if a.get("status")=="checked" else {"status":"unavailable","error_type":a.get("error_type")},configured_lots=5,configured_leverage=10))
    return result
