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
wait_shadow(){ local port="$1" route="$2" test="$3" tries=0 max="${4:-30}"
    while ((tries<max)); do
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
        if wait_shadow 9772 /health '.runtime=="rust" and (.metrics.at|type=="number") and (.metrics.error==null) and (.risk.paper_lanes|type=="number") and (.indicators.BTC.status=="shadow_ready") and (.indicators.ETH.status=="shadow_ready")' 120 && keys_compatible; then
            cleanup_worker; apply "$u" || report_block "$u" cutover_or_rollback
        else cleanup_worker; report_block "$u" observer_shadow_contract; fi
    else report_block "$u" old_observer_unavailable; fi
fi
# A feed service outage can affect order protection. Never switch hubs with unresolved exposure.
flat_now(){
    if timeout 80 "$bin" demo-read-preflight "$root" > "$tmp/preflight" 2>/dev/null; then
        jq -e -s 'map(select(type=="object"))|last|.subaccount1_verified==true and .subaccount2_verified==true and .subaccount1_nonzero_positions==0 and .subaccount1_open_orders==0' "$tmp/preflight" >/dev/null 2>&1
    else return 1; fi
}
for spec in 'delta-algo-demo-market-data.service 8770 9770 primary' 'delta-algo-demo-resilient-market-data.service 8771 9771 resilient' 'delta-algo-demo-shared-l2.service 8776 9776 l2'; do
    read -r u port shadow_port role <<<"$spec"
    [[ "$(show "$u" ActiveState)" == active && "$(show "$u" ExecStart)" == *python* ]] || continue
    if ! flat_now; then report_block "$u" demo_exposure_not_verified_flat; continue; fi
    if ! get "$port" /health > "$old_health"; then report_block "$u" old_health_unavailable; continue; fi
    if [[ "$role" == l2 ]]; then
        start_shadow native-l2-relay "$shadow_port" --public-only
        criterion='.runtime=="rust" and .connected==true and (.symbols|length>0) and (.symbols|to_entries|all(.value.book_verified==true))'
    else
        start_shadow native-public-hub "$shadow_port" "$role" --public-only
        criterion='.runtime=="rust" and (.upstream|length>0) and (.upstream|to_entries|all(.value.connected==true)) and (.ages|length>=4) and (.ages|to_entries|all(.value>=0 and .value<5))'
    fi
    if wait_shadow "$shadow_port" /health "$criterion" && keys_compatible &&
       timeout 145 "$release/bin/support_probe" "$port" && timeout 145 "$release/bin/support_probe" "$shadow_port"; then
        echo "SUPPORT_SHADOW_SUBSCRIPTIONS_PASS $u"
        cleanup_worker
        if flat_now; then apply "$u" || report_block "$u" cutover_or_rollback
        else report_block "$u" demo_exposure_changed; fi
    else cleanup_worker; report_block "$u" public_shadow_contract_or_subscriptions; fi
done
# Paper execution ledger: only isolated consistent copy can acquire the shadow writer lock.
u=delta-algo-demo-paper-execution-ledger.service
if [[ "$(show "$u" ActiveState)" == active && "$(show "$u" ExecStart)" == *python* ]]; then
    original="$root/shared/paper-execution/state/execution.sqlite3"
    mkdir "$tmp/ledger"
    if get 8773 /health > "$old_health" && jq -e '.positions==0 and .actual_exchange_fills==false' "$old_health" >/dev/null &&
       "$journal" --copy-snapshot "$original" "$tmp/ledger/execution.sqlite3"; then
        start_shadow native-execution-ledger "$root/shared/state/demo" "$tmp/ledger/execution.sqlite3" 9773 8 800 --paper-only
        if wait_shadow 9773 /health '.runtime=="rust" and .model=="observed_executable_l1" and .source_lanes==8 and (.errors|length==0) and .positions==0 and .actual_exchange_fills==false and (.lanes|length==8)' 60 &&
           keys_compatible &&
           jq -e -s 'def ids:[.lanes[].id]|sort; (.[0]|ids)==(.[1]|ids)' "$old_health" "$new_health" >/dev/null; then
            cleanup_worker
            if get 8773 /health | jq -e '.positions==0 and .actual_exchange_fills==false' >/dev/null; then apply "$u" || report_block "$u" cutover_or_rollback
            else report_block "$u" ledger_position_changed; fi
        else cleanup_worker; report_block "$u" ledger_shadow_contract; fi
    else report_block "$u" ledger_flat_or_copy_unverified; fi
fi
# Options paper runtime: identical existing lane configuration, verified scratch journal,
# no private credentials in the shadow environment and no forced close.
for asset in ETH BTC; do
    u="delta-algo-demo@${asset}_options_1h.service"
    [[ "$(show "$u" LoadState)" == loaded ]] || continue
    [[ "$(show "$u" ExecStart)" == *python* ]] || continue
    if [[ "$(show "$u" ActiveState)" != active ]]; then echo "INACTIVE_PRESERVED $u"; continue; fi
    db="$root/shared/state/demo/${asset}_options_1h/bot.sqlite3"
    scratch="$tmp/options-$asset"; mkdir "$scratch"
    if ! "$journal" --copy-snapshot "$db" "$scratch/bot.sqlite3"; then report_block "$u" options_copy_failed; continue; fi
    pid="$(show "$u" MainPID)"
    [[ "$pid" =~ ^[1-9][0-9]*$ && -r "/proc/$pid/environ" ]] || { report_block "$u" options_config_unverified; continue; }
    envs=()
    while IFS= read -r -d '' item; do
        key="${item%%=*}"; val="${item#*=}"
        case "$key" in PORTFOLIO_BUDGET_USD|OPTION_PREMIUM_BUDGET_USD|MAX_MARK_STALENESS_SECONDS|OPTION_MIN_DTE_HOURS|OPTION_MAX_DTE_DAYS|OPTION_MAX_SPREAD_PCT|OPTION_TAKER_FEE_RATE|OPTION_PREMIUM_FEE_CAP_PCT|POLL_SECONDS|MAX_TRADES_PER_DAY|DAILY_LOSS_LIMIT_USD)
            if [[ "$val" =~ ^[0-9]+([.][0-9]+)?$ ]]; then envs+=("$key=$val"); else report_block "$u" options_numeric_config_invalid; continue 2; fi;;
        esac
    done < "/proc/$pid/environ"
    began="$(date +%s)"
    cleanup_worker
    env -i HOME="$HOME" PATH=/usr/bin:/bin MODE=demo MARKET=options ASSET="$asset" OPTIONS_TIMEFRAME=1h TRADING_ENABLED=false STATE_DIR="$scratch" "${envs[@]}" nice -n 15 "$bin" native-options-paper "$scratch" "$asset" 1h --paper-only >"$tmp/options.log" 2>&1 & worker=$!
    ready=no
    for ((i=0;i<60;i++)); do
        kill -0 "$worker" 2>/dev/null || break
        if "$journal" --options-health "$scratch/bot.sqlite3" "$asset" "$began" >/dev/null 2>&1; then ready=yes; break; fi
        sleep 2
    done
    cleanup_worker
    if [[ "$ready" == yes ]] && "$journal" --snapshot-audit "$scratch"; then
        echo "OPTIONS_SCRATCH_RUNTIME_VERIFIED $u"
        # Existing paper exposure belongs to the old owner until natural exit.
        flat=no
        for ((j=0;j<60;j++)); do
            if "$journal" --options-flat "$db" "$asset" >/dev/null 2>&1; then flat=yes; break; fi
            sleep 5
        done
        if [[ "$flat" == yes ]]; then apply "$u" || report_block "$u" cutover_or_rollback
        else report_block "$u" existing_paper_position_preserved; fi
    else report_block "$u" options_shadow_unverified; fi
done
# Authenticated read-only fill audit: same source journal and account, output isolated.
u=delta-lead-lag-subaccount1-fill-audit.service
if [[ "$(show "$u" LoadState)" == loaded && "$(show "$u" ExecStart)" == *python* ]]; then
    audit_scratch="$(mktemp -d /tmp/native-fill-audit.XXXXXXXX)"
    if timeout 150 "$bin" lead-shadow-fill-audit "$root" "$audit_scratch" --read-only-exchange &&
       jq -e '.identity_verified==true and .runtime=="rust" and .lanes.BTC.status=="checked" and .lanes.ETH.status=="checked"' "$audit_scratch/fill-audit.json" >/dev/null; then
        # Allow the active scheduled run to finish; do not stop an existing audit.
        for ((i=0;i<30;i++)); do [[ "$(show "$u" ActiveState)" == inactive ]] && break; sleep 2; done
        if [[ "$(show "$u" ActiveState)" == inactive ]]; then
            if apply "$u"; then
                if ctl start "$u"; then echo "FILL_AUDIT_NATIVE_EXECUTION_PASS"; else report_block "$u" native_scheduled_execution_failed; fi
            else report_block "$u" cutover_denied; fi
        else report_block "$u" scheduled_job_busy; fi
    else report_block "$u" native_read_only_audit_unverified; fi
    rm -rf -- "$audit_scratch"
fi
owners > "$tmp/after-owners"
while read -r u state rt pid; do echo "AFTER_OWNER $u state=$state runtime=$rt"; done < "$tmp/after-owners"
# Refuse to report completion when any application Python owner remains active.
active_python="$(awk '$2=="active"&&$3=="python"{n++}END{print n+0}' "$tmp/after-owners")"
echo "ENGINE_RUNTIME_AUDIT active_python_units=$active_python blocked=$blocked"
[[ "$blocked" == 0 && "$active_python" == 0 ]]
