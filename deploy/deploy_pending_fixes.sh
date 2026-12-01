#!/usr/bin/env bash
# Execute each independently guarded deployment in sequence, report every result.
set -Eeuo pipefail
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";BASE="$ROOT/releases/$SHA/deploy"
exec 8>"$ROOT/shared/.pending_fixes_rollout.lock";flock -n 8
failed=0
for script in install_nine_lane_dashboard.sh activate_shared_l2_relay.sh activate_r6_timing.sh activate_rsi_ingress.sh;do
  echo "FIX_STAGE_BEGIN=$script"
  if bash "$BASE/$script" "$SHA";then echo "FIX_STAGE_SUCCESS=$script"
  else rc=$?;echo "FIX_STAGE_INCOMPLETE=$script exit=$rc";failed=$((failed+1));fi
done
echo "FIX_STAGES_INCOMPLETE=$failed"
[[ "$failed" == 0 ]]
