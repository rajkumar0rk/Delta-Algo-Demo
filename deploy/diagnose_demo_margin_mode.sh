#!/usr/bin/env bash
# Read-only Delta DEMO margin-mode diagnostics. NEVER prints secrets, account IDs or personal fields.
set -Eeuo pipefail
APP="$HOME/delta-algo-demo/current/vps-btc-ema-st"
[[ -x "$APP/.venv/bin/python" ]] || { echo "DIAGNOSTIC BLOCKED: no active deployment"; exit 2; }
(
  cd "$APP"
  MODE=demo TRADING_ENABLED=false ASSET=ETH MARKET=futures "$APP/.venv/bin/python" - <<'PY'
from collections import Counter
from config import Config
from delta import Delta
cfg=Config.read()
if cfg.mode!="demo" or cfg.trading or cfg.base_url!="https://cdn-ind.testnet.deltaex.org":
    raise SystemExit("DIAGNOSTIC BLOCKED: expected read-only Delta India testnet")
d=Delta(cfg)
pref=d.request("GET","/v2/users/trading_preferences",auth=True)
if not isinstance(pref,dict):
    raise SystemExit("DIAGNOSTIC: malformed trading preferences")
target=pref.get("user_id")
print("PREF_USER_ID_PRESENT", target is not None)
print("PREF_MODE_FIELD", pref.get("margin_mode") if pref.get("margin_mode") in ("portfolio","isolated","cross") else "absent_or_unknown")
try:
    accounts=d.request("GET","/v2/sub_accounts",auth=True)
except Exception as exc:
    print("SUBACCOUNTS_ERROR_TYPE", type(exc).__name__)
    accounts=None
print("SUBACCOUNTS_RESULT_TYPE",type(accounts).__name__)
if isinstance(accounts,list):
    print("SUBACCOUNTS_COUNT",len(accounts))
    valid=[x for x in accounts if isinstance(x,dict)]
    matched=[x for x in valid if target is not None and str(x.get("id"))==str(target)]
    print("SUBACCOUNTS_MATCHES_AUTH_USER",len(matched))
    print("SUBACCOUNTS_MODE_COUNTS",dict(Counter(x.get("margin_mode","unknown") if x.get("margin_mode") in ("isolated","portfolio","cross") else "unknown" for x in valid)))
    print("MATCHED_MARGIN_MODE",matched[0].get("margin_mode") if len(matched)==1 else "unavailable")
for route in ("/v2/profile",):
    try:
        p=d.request("GET",route,auth=True)
        print("PROFILE_RESULT_TYPE",type(p).__name__)
        if isinstance(p,dict):
            print("PROFILE_ID_MATCHES_PREF",target is not None and str(p.get("id"))==str(target))
            print("PROFILE_USER_ID_MATCHES_PREF",target is not None and str(p.get("user_id"))==str(target))
            print("PROFILE_MARGIN_MODE",p.get("margin_mode") if p.get("margin_mode") in ("portfolio","isolated","cross") else "absent_or_unknown")
            print("PROFILE_ID_PRESENT",p.get("id") is not None)
            print("PROFILE_USER_ID_PRESENT",p.get("user_id") is not None)
    except Exception as exc:
        print("PROFILE_ERROR_TYPE",type(exc).__name__)
print("END_READ_ONLY_NO_ORDER_WRITES")
PY
)