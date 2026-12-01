#!/usr/bin/env bash
# Execute each independently guarded deployment in sequence, report every result.
set -Eeuo pipefail
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";BASE="$ROOT/releases/$SHA/deploy"
exec 8>"$ROOT/shared/.pending_fixes_rollout.lock";flock -n 8
failed=0
# The prior deployment verified the dashboard. Reuse its exact deployed
# content if it matches this release, avoiding another expensive reinstall.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
dash="$(systemctl --user show delta-algo-demo-dashboard.service -p WorkingDirectory --value)"
reuse=true
for name in dashboard_v2.py dashboard_v2.html dashboard_v2.js dashboard_v3.js dashboard_v3.css dashboard_v3_data.py dashboard_v4.js dashboard_v4.css dashboard_lead_lag.py dashboard_eth_lead_lag.py operational_assurance.py;do
  cmp -s "$dash/$name" "$ROOT/releases/$SHA/vps-btc-ema-st/$name" || reuse=false
done
if [[ "$reuse" == true ]] && curl -fsS --max-time 20 http://127.0.0.1:8765/api/dashboard | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d["bot_services"]==22 and len(d["lanes"])==22';then
 echo "FIX_STAGE_ALREADY_VERIFIED=install_nine_lane_dashboard.sh"
else
 if bash "$BASE/install_nine_lane_dashboard.sh" "$SHA";then echo "FIX_STAGE_SUCCESS=install_nine_lane_dashboard.sh"
 else rc=$?;echo "FIX_STAGE_INCOMPLETE=install_nine_lane_dashboard.sh exit=$rc";failed=$((failed+1));fi
fi
for script in activate_shared_l2_relay.sh activate_rsi_ingress.sh activate_r6_timing.sh;do
  echo "FIX_STAGE_BEGIN=$script"
  if bash "$BASE/$script" "$SHA";then echo "FIX_STAGE_SUCCESS=$script"
  else rc=$?;echo "FIX_STAGE_INCOMPLETE=$script exit=$rc";failed=$((failed+1));fi
done
echo "FIX_STAGES_INCOMPLETE=$failed"
[[ "$failed" == 0 ]]
