"""Existing independent audit, with no new exchange calls or journal writes."""
import json,math,sys,time
from pathlib import Path
root=Path(sys.argv[1]);state=root/"shared/lead-lag-subaccount1"
a=json.loads((state/"fill-audit.json").read_text())
age=time.time()-float(a["checked_at"])
valid=a.get("schema")==1 and a.get("mode")=="demo" and a.get("identity_verified") is True and math.isfinite(age) and 0<=age<=180
r={}
for asset in ("BTC","ETH"):
    l=a.get("lanes",{}).get(asset,{})
    r[asset]=dict(status=l.get("status"),coverage_complete=valid and l.get("coverage_complete") is True,actual_fills_verified=valid and l.get("actual_fills_verified") is True,closed_trades=l.get("closed_trades") if valid and l.get("coverage_complete") is True else None)
print("EXISTING_DEMO_AUDIT",json.dumps(dict(fresh=valid,age_s=round(age,2),lanes=r,new_orders=0,native_btc_eth_execution_claimed=False)),flush=True)
assert valid and all(x["coverage_complete"] and x["actual_fills_verified"] and isinstance(x["closed_trades"],int) and x["closed_trades"]>0 for x in r.values())
