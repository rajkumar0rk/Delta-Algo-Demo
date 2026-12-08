"""Dashboard-only reporting epoch; never mutate audit/journal or exchange.
Historical positions still reconciled. Completed trades counted on close time.
"""
import copy,json,math
from datetime import datetime,timezone
from pathlib import Path

def stamp(s):
    t=datetime.fromisoformat(s.replace("Z","+00:00"))
    if t.tzinfo is None:raise ValueError("naive reporting timestamp")
    return t.timestamp()

def project(report,marker):
    if not marker:return report
    assert marker["schema"]==1
    epoch=float(marker["start_epoch"])
    assert math.isfinite(epoch) and epoch>0
    out=copy.deepcopy(report)
    out["reporting_start_utc"]=datetime.fromtimestamp(epoch,timezone.utc).isoformat()
    for item in out["lanes"]:
        a=item["audit"]
        if a.get("status")!="checked":continue
        # Preserve current position, pending orders and full coverage evidence.
        fills=[f for f in a["fills"] if stamp(f["created_at"])>=epoch]
        orders=[o for o in a["orders"] if stamp(o["at"])>=epoch]
        a["fills"]=fills;a["fill_count"]=len(fills)
        a["orders"]=orders;a["order_intents"]=len(orders)
        a["owned_fill_count"]=sum(f.get("attribution")!="unattributed" for f in fills)
        a["unattributed_fill_count"]=sum(f.get("attribution")=="unattributed" for f in fills)
        if a.get("coverage_complete") is True:
            trips=[t for t in a["round_trips"] if stamp(t["closed_at_utc"])>=epoch]
            a["round_trips"]=trips;a["closed_trades"]=len(trips)
            a["net_before_funding_usd"]=round(sum(t["net_pnl_usd"] for t in trips),4)
            a["commissions_usd"]=round(sum(float(t["commissions_usd"]) for t in trips),6)
            a["estimated_gst_usd"]=round(sum(float(t["gst_usd"]) for t in trips),6)
            a["actual_fills_verified"]=bool(fills or trips)
    return out

def install(module):
    original=module.snapshot
    def snapshot(root,service_active,now=None):
        r=original(root,service_active,now)
        p=Path(root)/"shared/lead-lag-subaccount1/reporting-epoch.json"
        try:m=json.loads(p.read_text())
        except FileNotFoundError:return r
        return project(r,m)
    module.snapshot=snapshot
    if hasattr(module,"NOTE"):module.NOTE+=" Reporting starts at the configured reset time; earlier fills retained for reconciliation. Trades closing after reset include their full round-trip P&L."
