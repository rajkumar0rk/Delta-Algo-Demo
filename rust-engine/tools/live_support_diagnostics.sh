#!/usr/bin/env bash
# Read-only installed source and candidate API contract evidence.
set -Eeuo pipefail
umask 077
root="$HOME/delta-algo-demo"
release="$root/native-releases/2282a72f05a41c30a7b588c64596da522e0f9ca7"
bin="$release/bin/delta-rust-engine"
[[ -x "$bin" ]]
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
d="$(mktemp -d)"
pid=""
cleanup(){ if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi; rm -rf -- "$d"; }
trap cleanup EXIT
get(){ curl --noproxy '*' -fsS --max-time 15 "http://127.0.0.1:$1$2"; }
stop(){ if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; pid=""; fi; }
get 8765 /api/dashboard > "$d/old"
nice -n 15 "$bin" native-dashboard "$root" "$release/ui" 9765 --read-only >"$d/shadow.log" 2>&1 & pid=$!
for i in {1..10}; do if get 9765 /api/dashboard > "$d/new" 2>/dev/null; then break; fi; sleep 1; done
jq -c -s 'def inv:[.lanes[]|{id,service,paper,service_state}]|sort_by(.id); {old_only:((.[0]|keys)-(.[1]|keys)),new_only:((.[1]|keys)-(.[0]|keys)),old_inventory_only:((.[0]|inv)-(.[1]|inv)),new_inventory_only:((.[1]|inv)-(.[0]|inv)),journal_errors:[.[1].lanes[]|select(.state=="journal_error")|.id],lane_keys_old:([.[0].lanes[]|keys[]]|unique),lane_keys_new:([.[1].lanes[]|keys[]]|unique)}' "$d/old" "$d/new" | sed 's/^/DASHBOARD_CONTRACT /'
for route in / /dashboard.js /api/dashboard/v3/incidents /api/dashboard/v4/assurance; do
    for port in 8765 9765; do printf 'HTTP_ROUTE %s %s ' "$port" "$route"; curl --noproxy '*' -s --max-time 15 -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:$port$route" || true; done
done
stop
get 8772 /health >"$d/old"
nice -n 15 "$bin" native-observer 9772 --read-only >"$d/shadow.log" 2>&1 & pid=$!
for i in {1..30}; do get 9772 /health >"$d/new" 2>/dev/null || true; sleep 2; done
jq -c -s '{old_only:((.[0]|keys)-(.[1]|keys)),new_only:((.[1]|keys)-(.[0]|keys)),old_metrics_keys:(.[0].metrics//{}|keys),new_metrics_keys:(.[1].metrics//{}|keys),old_risk_keys:(.[0].risk//{}|keys),new_risk_keys:(.[1].risk//{}|keys),new_metric_error:(.[1].metrics.error//null),new_indicators:(.[1].indicators|map_values(.status)),old_indicators:(.[0].indicators//{}|map_values(.status))}' "$d/old" "$d/new" | sed 's/^/OBSERVER_CONTRACT /'
stop
for u in delta-algo-demo-market-data.service delta-algo-demo-resilient-market-data.service delta-algo-demo-shared-l2.service delta-algo-demo-paper-execution-ledger.service delta-algo-demo@ETH_options_1h.service delta-lead-lag-subaccount1-fill-audit.service; do
    printf 'UNIT_CONTRACT %s ' "$u"
    systemctl --user show "$u" -p Type -p ActiveState -p UnitFileState -p FragmentPath | tr '\n' ' '; echo
done
echo 'DIAGNOSTIC_COMPLETE no_service_changes'
