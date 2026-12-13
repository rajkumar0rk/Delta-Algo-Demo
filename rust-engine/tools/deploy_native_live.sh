#!/usr/bin/env bash
# Approved support-only deployment. Existing native order writers and paused lanes are not restarted.
set -Eeuo pipefail
umask 077
[[ $# == 2 ]]
archive="$1"; sha="$2"; [[ "$sha" =~ ^[0-9a-f]{40}$ ]]
root="$HOME/delta-algo-demo"
base="$root/native-releases"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
mkdir -p "$base"
exec 8>"$base/.deploy.lock"; flock -n 8
tmp="$(mktemp -d "$base/.incoming.XXXXXXXX")"
worker=""
cleanup_worker(){ if [[ -n "$worker" ]]; then kill "$worker" 2>/dev/null || true; wait "$worker" 2>/dev/null || true; worker=""; fi; }
trap 'cleanup_worker; rm -rf -- "$tmp"' EXIT
tar -xzf "$archive" -C "$tmp" --no-same-owner
src="$tmp/$sha"; [[ -d "$src" && ! -L "$src" ]]
(cd "$src"; sha256sum --strict -c SHA256SUMS >/dev/null)
release="$base/$sha"
if [[ -e "$release" ]]; then
    [[ -d "$release" && ! -L "$release" ]]
    (cd "$release"; sha256sum --strict -c SHA256SUMS >/dev/null)
    cmp "$src/SHA256SUMS" "$release/SHA256SUMS"
else mv -T "$src" "$release"; fi
echo "NATIVE_RELEASE_STAGED $sha"
bin="$release/bin/delta-rust-engine"; journal="$release/bin/journal_parity"; cut="$release/tools/native_cutover.sh"
command -v jq >/dev/null
ctl(){ timeout 90 systemctl --user "$@"; }
show(){ ctl show "$1" -p "$2" --value; }
get(){ curl --noproxy '*' --fail --silent --max-time 20 "http://127.0.0.1:$1$2"; }
old_health="$tmp/old.json"; new_health="$tmp/new.json"
blocked=0
report_block(){ echo "BLOCKED $1 $2"; blocked=$((blocked+1)); }
# Snapshot all installed trading owners before touching support services.
owners(){ ctl list-units --all --type=service --plain --no-legend 'delta-algo-demo*' 'delta-lead-lag*' | awk '{print $1}' | while read -r u; do
  [[ "$u" =~ ^[A-Za-z0-9_@.-]+\.service$ ]] || continue
  p="$(show "$u" MainPID)"
  c="$(show "$u" ExecStart)"
  rt=unknown
  if [[ "$c" == *python* || "$c" == *".venv/"* ]]; then rt=python; elif [[ "$c" == *delta-rust-engine* ]]; then rt=rust; fi
  printf '%s %s %s %s\n' "$u" "$(show "$u" ActiveState)" "$rt" "$p"
done; }
owners > "$tmp/prior-owners"
while read -r u state rt pid; do echo "BEFORE_OWNER $u state=$state runtime=$rt"; done < "$tmp/prior-owners"
apply(){ local u="$1" plan approval
    plan="$(bash "$cut" plan "$release" "$u" -)" || return 1
    approval="$(printf '%s\n' "$plan" | sed -n 's/^APPROVED_PLAN_SHA256=//p')"
    [[ "$approval" =~ ^[0-9a-f]{64}$ ]] || return 1
    NATIVE_CUTOVER_APPROVAL=EXPLICIT_CODE_REVIEWED_CUTOVER NATIVE_SHADOW_ACCEPTED_SOURCE="$sha" bash "$cut" apply "$release" "$u" "$approval" || return 1
    echo "APPLIED_NATIVE_SUPPORT $u"
}
# Compare existing live schema to candidate; a missing route/field is a blocker.
keys_compatible(){ jq -e -s '(.[0] | keys) - (.[1] | keys) | length == 0' "$old_health" "$new_health" >/dev/null; }
start_shadow(){ cleanup_worker; nice -n 15 "$bin" "$@" >"$tmp/shadow.log" 2>&1 & worker=$!; }
wait_shadow(){ local port="$1" route="$2" test="$3" tries=0
    while ((tries<30)); do
        kill -0 "$worker" 2>/dev/null || return 1
        if get "$port" "$route" > "$new_health" && jq -e "$test" "$new_health" >/dev/null 2>&1; then return 0; fi
        tries=$((tries+1)); sleep 2
    done
    return 1
}
# Dashboard first; require exact active/paused inventory and per-lane display fields.
u=delta-algo-demo-dashboard.service
if [[ "$(show "$u" ActiveState)" == active && "$(show "$u" ExecStart)" == *python* ]]; then
    if get 8765 /api/dashboard >"$old_health"; then
        start_shadow native-dashboard "$root" "$release/ui" 9765 --read-only
        if wait_shadow 9765 /api/dashboard '.runtime=="rust" and (.lanes|type=="array")' &&
           jq -e -s 'def inventory: [.lanes[]|{id,service,paper,service_state}]|sort_by(.id); (.[0]|inventory)==(.[1]|inventory) and (.[1].lanes|all(.state!="journal_error"))' "$old_health" "$new_health" >/dev/null &&
           keys_compatible &&
           get 9765 / >/dev/null && get 9765 /dashboard.js >/dev/null &&
           get 9765 /api/dashboard/v3/incidents >/dev/null && get 9765 /api/dashboard/v4/assurance >/dev/null; then
            cleanup_worker; apply "$u" || report_block "$u" cutover_or_rollback
        else
            echo "DASHBOARD_SHADOW_COUNTS old=$(jq -r '.lanes|length' "$old_health") new=$(jq -r '.lanes|length' "$new_health" 2>/dev/null || echo unknown)"
            cleanup_worker; report_block "$u" live_inventory_or_contract_mismatch
        fi
    else report_block "$u" legacy_dashboard_unavailable; fi
fi
# Observer has no order or authoritative journal writes. Require matching live health keys.
u=delta-algo-demo-runtime-observer.service
if [[ "$(show "$u" ActiveState)" == active && "$(show "$u" ExecStart)" == *python* ]]; then
    if get 8772 /health >"$old_health"; then
        start_shadow native-observer 9772 --read-only
        if wait_shadow 9772 /health '.runtime=="rust" and (.metrics.at|type=="number") and (.metrics.error==null) and (.risk.paper_lanes|type=="number") and (.indicators.BTC.status=="shadow_ready") and (.indicators.ETH.status=="shadow_ready")' && keys_compatible; then
            cleanup_worker; apply "$u" || report_block "$u" cutover_or_rollback
        else cleanup_worker; report_block "$u" observer_shadow_contract; fi
    else report_block "$u" old_observer_unavailable; fi
fi
# A feed service outage can affect order protection. Never switch hubs with unresolved exposure.
flat=no
if timeout 80 "$bin" demo-read-preflight "$root" > "$tmp/preflight" 2>/dev/null; then
    if jq -e -s 'map(select(type=="object"))|last|.subaccount1_verified==true and .subaccount2_verified==true and .subaccount1_nonzero_positions==0 and .subaccount1_open_orders==0' "$tmp/preflight" >/dev/null 2>&1; then flat=yes; fi
fi
for spec in 'delta-algo-demo-market-data.service 8770 9770 primary' 'delta-algo-demo-resilient-market-data.service 8771 9771 resilient' 'delta-algo-demo-shared-l2.service 8776 9776 l2'; do
    read -r u port shadow_port role <<<"$spec"
    [[ "$(show "$u" ActiveState)" == active && "$(show "$u" ExecStart)" == *python* ]] || continue
    if [[ "$flat" != yes ]]; then report_block "$u" demo_exposure_not_verified_flat; continue; fi
    if ! get "$port" /health > "$old_health"; then report_block "$u" old_health_unavailable; continue; fi
    if [[ "$role" == l2 ]]; then
        start_shadow native-l2-relay "$shadow_port" --public-only
        criterion='.runtime=="rust" and .connected==true and (.symbols|length>0) and (.symbols|to_entries|all(.value.book_verified==true))'
    else
        start_shadow native-public-hub "$shadow_port" "$role" --public-only
        criterion='.runtime=="rust" and (.upstream|length>0) and (.upstream|to_entries|all(.value.connected==true)) and (.ages|length>=4) and (.ages|to_entries|all(.value>=0 and .value<5))'
    fi
    if wait_shadow "$shadow_port" /health "$criterion" && keys_compatible; then
        # Endpoint shape alone does not prove consumer subscription parity.
        echo "SUPPORT_SHADOW_HEALTH_PASS $u"
        report_block "$u" downstream_subscription_parity_required
    else report_block "$u" public_shadow_contract; fi
    cleanup_worker
done
# Preserve current owners for stateful services until exact configuration and scratch
# journal compatibility are independently demonstrated. No forced paper exits.
for u in delta-algo-demo-paper-execution-ledger.service delta-algo-demo@ETH_options_1h.service delta-algo-demo@BTC_options_1h.service delta-lead-lag-subaccount1-fill-audit.service; do
    [[ "$(show "$u" LoadState)" == loaded ]] || continue
    if [[ "$(show "$u" ExecStart)" == *python* ]]; then
        if [[ "$(show "$u" ActiveState)" == inactive && "$u" == *options_1h.service ]]; then echo "INACTIVE_PRESERVED $u"
        else report_block "$u" stateful_shadow_or_scheduled_execution_not_verified; fi
    fi
done
owners > "$tmp/after-owners"
while read -r u state rt pid; do echo "AFTER_OWNER $u state=$state runtime=$rt"; done < "$tmp/after-owners"
# Refuse to report completion when any application Python owner remains active.
active_python="$(awk '$2=="active"&&$3=="python"{n++}END{print n+0}' "$tmp/after-owners")"
echo "ENGINE_RUNTIME_AUDIT active_python_units=$active_python blocked=$blocked"
[[ "$blocked" == 0 && "$active_python" == 0 ]]
