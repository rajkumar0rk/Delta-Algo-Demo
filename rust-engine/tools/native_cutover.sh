#!/usr/bin/env bash
# Per-service native support cutover, never a grouped order-writer migration.
# plan is read-only. apply/rollback require explicit approval and exact evidence.
set -Eeuo pipefail
umask 077
[[ $# == 4 ]] || { echo "usage: native_cutover.sh plan|apply|rollback RELEASE_DIR UNIT APPROVED_PLAN_SHA256" >&2; exit 2; }
action="$1"; release="$(realpath "$2")"; unit="$3"; approval="$4"
[[ "$action" == plan || "$action" == apply || "$action" == rollback ]]
[[ "$unit" =~ ^[a-zA-Z0-9_@.-]+\.service$ ]]
[[ "$release" =~ ^/[a-zA-Z0-9_./-]+$ ]]
[[ -f "$release/SHA256SUMS" && -f "$release/SOURCE_SHA" ]]
sha="$(cat "$release/SOURCE_SHA")"
[[ "$sha" =~ ^[a-f0-9]{40}$ && "${release##*/}" == "$sha" ]]
(
 cd "$release"
 [[ -z "$(find . -type l -print -quit)" ]]
 cmp SHA256SUMS <(find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 sha256sum)
 sha256sum --strict -c SHA256SUMS >/dev/null
)
binary="$release/bin/delta-rust-engine"
journal="$release/bin/journal_parity"
[[ -x "$binary" && -x "$journal" ]]
oneshot=no; port=; route=; options_asset=; options_db=
case "$unit" in
    delta-algo-demo-market-data.service) port=8770; route=/health;;
    delta-algo-demo-resilient-market-data.service) port=8771; route=/health;;
    delta-algo-demo-shared-l2.service) port=8776; route=/health;;
    delta-algo-demo-runtime-observer.service) port=8772; route=/health;;
    delta-algo-demo-paper-execution-ledger.service) port=8773; route=/health;;
    delta-algo-demo-dashboard.service) port=8765; route=/api/health;;
    delta-lead-lag-subaccount1-fill-audit.service) oneshot=yes;;
    delta-algo-demo@BTC_options_1h.service) options_asset=BTC;;
    delta-algo-demo@ETH_options_1h.service) options_asset=ETH;;
    *) echo "unit outside support migration allowlist" >&2; exit 2;;
esac
unitdir="$HOME/.config/systemd/user"
receipt_root="$HOME/delta-algo-demo/native-cutover-receipts"
candidate_file="$release/systemd-candidates/$unit.d/zz-native-support.conf"
[[ -f "$candidate_file" ]]
candidate="$(sed "s|%h/delta-algo-demo/native-support/bin/delta-rust-engine|$binary|g;s|%h/delta-algo-demo/native-support/ui|$release/ui|g" "$candidate_file")"
[[ "$candidate" == *"$binary"* ]]
if [[ -n "$options_asset" ]]; then options_db="$HOME/delta-algo-demo/shared/state/demo/${options_asset}_options_1h/bot.sqlite3"; fi
ctl() { timeout 90 systemctl --user "$@"; }
show() { ctl show "$unit" -p "$1" --value; }
[[ "$(show LoadState)" == loaded ]]
[[ "$(show FragmentPath)" == /* ]]
[[ "$(show UnitFileState)" != masked ]]
[[ -z "$(show ExecStartPre)" && -z "$(show ExecStartPost)" && -z "$(show ExecStop)" && -z "$(show ExecStopPost)" && -z "$(show ExecReload)" ]] || { echo "custom lifecycle hooks require explicit migration" >&2; exit 1; }
[[ "$(show Type)" == simple || "$(show Type)" == exec || "$(show Type)" == oneshot ]]
[[ "$(show Type)" != oneshot || "$oneshot" == yes ]]
[[ "$(show Type)" == oneshot || "$oneshot" == no ]]
# No changes to enablement, timers, service account, or existing drop-ins.
[[ "$(show NeedDaemonReload)" != yes ]]
old_exec="$(show ExecStart)"
[[ "$old_exec" == *python* || "$old_exec" == *".venv/"* || "$action" == rollback ]] || { echo "existing native or unrecognized owner; skip rather than upgrade" >&2; exit 1; }
enabled="$(show UnitFileState)"
status="$(show ActiveState)"
[[ "$status" == active || "$status" == inactive ]]
if [[ "$action" != rollback ]]; then
    [[ "$status" == active && "$oneshot" == no || "$status" == inactive && "$oneshot" == yes ]] || { echo "inactive long-running services are preserved" >&2; exit 1; }
fi
dropdir="$unitdir/$unit.d"
drop="$dropdir/zzzz-native-cutover.conf"
receipt="$receipt_root/$unit/$sha"
# Systemd sorts drop-ins by basename, including across directories. Preserve
# all prior overrides, and choose a strictly later unique name for these two
# known conflicting owners. Never modify or delete an existing override.
if [[ "$unit" == delta-algo-demo-dashboard.service || "$unit" == delta-algo-demo-shared-l2.service ]]; then
    if [[ "$action" == rollback ]]; then
        if [[ -f "$receipt/drop-name" ]]; then
            name="$(cat "$receipt/drop-name")"
            [[ "$name" =~ ^[a-zA-Z0-9_.-]+\.conf$ && "$name" == *native-cutover.conf ]]
            drop="$dropdir/$name"
        fi
    else
        last="$(show DropInPaths | tr ' ' '\n' | awk 'NF{n=split($0,a,"/");print a[n]}' | LC_ALL=C sort | tail -1)"
        if [[ -n "$last" ]]; then
            [[ "$last" =~ ^[a-zA-Z0-9_.-]+\.conf$ && ${#last} -lt 210 ]]
            name="$last.zz-native-cutover.conf"
            drop="$dropdir/$name"
        fi
    fi
fi
plan() {
    printf '%s\n' "source=$sha" "unit=$unit" "drop=${drop##*/}" "state=$status" "enabled=$enabled" "type=$(show Type)" "exec_sha=$(printf '%s' "$old_exec" | sha256sum | cut -d' ' -f1)" "fragment_sha=$(sha256sum "$(show FragmentPath)" | cut -d' ' -f1)" "effective_unit_sha=$(ctl cat "$unit" | sha256sum | cut -d' ' -f1)" "candidate_sha=$(printf '%s' "$candidate" | sha256sum | cut -d' ' -f1)" "release_manifest_sha=$(sha256sum "$release/SHA256SUMS" | cut -d' ' -f1)"
}
if [[ "$action" == plan ]]; then
    # No arbitrary command execution or systemd mutation in plan mode.
    plan
    printf 'APPROVED_PLAN_SHA256=%s\n' "$(plan | sha256sum | cut -d' ' -f1)"
    exit 0
fi
[[ "$approval" =~ ^[a-f0-9]{64}$ ]]
[[ "${NATIVE_CUTOVER_APPROVAL:-}" == EXPLICIT_CODE_REVIEWED_CUTOVER ]]
mkdir -p -- "$receipt_root"
exec 9>"$receipt_root/.lock"
flock -n 9
# All writes are scoped to a private receipt and a single new drop-in.
guard_flat() {
    if [[ -n "$options_db" ]]; then "$journal" --options-flat "$options_db" "$options_asset" || return 1; fi
    if [[ "$port" == 8773 ]]; then "$journal" --ledger-flat "$HOME/delta-algo-demo/shared/paper-execution/state/execution.sqlite3" || return 1; fi
}
feed_flat() {
    case "$port" in
        8770|8771|8776)
            local report
            report="$(timeout 80 "$binary" demo-read-preflight "$HOME/delta-algo-demo" 2>/dev/null)" || return 1
            printf '%s\n' "$report" | jq -e -s 'map(select(type=="object"))|last|.subaccount1_verified==true and .subaccount2_verified==true and .subaccount1_nonzero_positions==0 and .subaccount1_open_orders==0' >/dev/null 2>&1
            ;;
        *) return 0;;
    esac
}
health() {
    if [[ "$oneshot" == yes ]]; then
        [[ "$(show ActiveState)" == inactive && "$(show ExecStart)" == *"$binary"* ]]
        return
    fi
    local end=$((SECONDS+300)) pid data
    while ((SECONDS<end)); do
        pid="$(show MainPID)"
        if [[ "$pid" =~ ^[1-9][0-9]*$ && "$(show ActiveState)" == active && "$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)" == "$binary" ]]; then
            if [[ -n "$port" ]]; then
                data="$(curl --noproxy '*' --fail --silent --max-time 8 "http://127.0.0.1:$port$route")" || { sleep 2; continue; }
                if ! jq -e '.runtime=="rust"' <<<"$data" >/dev/null; then sleep 2; continue; fi
                case "$port" in
                    8770|8771|8776)
                        if timeout 145 "$release/bin/support_probe" "$port"; then return 0; fi;;
                    8772)
                        if jq -e '(.metrics.at|type=="number") and (.metrics.error==null) and (.risk.paper_lanes|type=="number") and .indicators.BTC.status=="shadow_ready" and .indicators.ETH.status=="shadow_ready"' <<<"$data" >/dev/null; then return 0; fi;;
                    8773)
                        if jq -e '.model=="observed_executable_l1" and .source_lanes==8 and (.errors|length==0) and .actual_exchange_fills==false and (.lanes|length==8)' <<<"$data" >/dev/null; then return 0; fi;;
                    8765)
                        if curl --noproxy '*' --fail --silent --max-time 15 http://127.0.0.1:8765/api/dashboard | jq -e '.runtime=="rust" and (.lanes|length==19) and (.lanes|all(.state!="journal_error" and .service_state!="unknown"))' >/dev/null; then return 0; fi;;
                    *) return 1;;
                esac
            elif [[ -n "$options_db" ]]; then
                if "$journal" --options-health "$options_db" "$options_asset" "$started_epoch"; then return 0; fi
            fi
        fi
        sleep 2
    done
    return 1
}
recover_prior() {
    ctl stop "$unit" || return 1
    # Do not switch an options writer when it acquired a new paper position.
    # Retain the native owner rather than restore stale state.
    if [[ -e "$drop" ]] && ! guard_flat; then ctl start "$unit" || true; echo "NATIVE_OWNER_RETAINED_FOR_RECONCILIATION" >&2; return 1; fi
    if [[ -e "$drop" || -L "$drop" ]]; then
        [[ -f "$drop" && ! -L "$drop" && "$(sha256sum "$drop" | cut -d' ' -f1)" == "$(cat "$receipt/drop-sha")" ]] || return 1
        rm -- "$drop" || return 1
    fi
    ctl daemon-reload || return 1
    [[ "$(show ExecStart)" == "$(cat "$receipt/prior-exec")" ]] || return 1
    if [[ "$(cat "$receipt/prior-state")" == active ]]; then ctl start "$unit" || return 1; fi
    [[ "$(show UnitFileState)" == "$(cat "$receipt/prior-enabled")" ]] || return 1
    [[ "$(show ActiveState)" == "$(cat "$receipt/prior-state")" ]] || return 1
    printf '%s\n' rolled_back > "$receipt/result"
}
if [[ "$action" == rollback ]]; then
    [[ -d "$receipt" && -f "$drop" && ! -L "$drop" ]]
    [[ "$(cat "$receipt/plan-sha")" == "$approval" && "$(cat "$receipt/source-sha")" == "$sha" ]]
    [[ "$(sha256sum "$drop" | cut -d' ' -f1)" == "$(cat "$receipt/drop-sha")" ]]
    [[ "$(show ExecStart)" == *"$binary"* ]]
    recover_prior
    echo "NATIVE_ROLLBACK_PASS $unit"
    exit 0
fi
[[ "$(plan | sha256sum | cut -d' ' -f1)" == "$approval" ]]
[[ ! -e "$receipt" && ! -L "$receipt" && ! -e "$drop" && ! -L "$drop" ]]
# Require the operator's actual staging / browser / runtime evidence, not just green CI.
[[ "${NATIVE_SHADOW_ACCEPTED_SOURCE:-}" == "$sha" ]]
guard_flat
mkdir -p -m 700 -- "$(dirname "$receipt")"
mkdir -m 700 -- "$receipt"
printf '%s' "$old_exec" > "$receipt/prior-exec"
printf '%s\n' "$status" > "$receipt/prior-state"
printf '%s\n' "$enabled" > "$receipt/prior-enabled"
printf '%s\n' "$sha" > "$receipt/source-sha"
printf '%s\n' "$approval" > "$receipt/plan-sha"
printf '%s\n' "${drop##*/}" > "$receipt/drop-name"
printf '%s\n' "$candidate" | sha256sum | cut -d' ' -f1 > "$receipt/drop-sha"
printf '%s\n' started > "$receipt/result"
changed=no
phase=precheck
rollback_on_error() {
    local rc=$?
    trap - EXIT
    if [[ "$rc" != 0 ]]; then echo "CUTOVER_FAILURE_PHASE $unit $phase" >&2; fi
    if [[ "$rc" != 0 && "$changed" == yes ]]; then
        if recover_prior; then echo "NATIVE_CUTOVER_ROLLED_BACK $unit" >&2; else echo "ROLLBACK_NOT_VERIFIED $unit" >&2; fi
    fi
    exit "$rc"
}
trap rollback_on_error EXIT
# Recheck owner and inventory immediately before touching the service.
[[ "$(plan | sha256sum | cut -d' ' -f1)" == "$approval" ]]
feed_flat
changed=yes
phase=stop_prior
if [[ "$status" == active ]]; then ctl stop "$unit"; fi
[[ "$(show ActiveState)" == inactive ]]
guard_flat
phase=publish_dropin
mkdir -p -- "$dropdir"
[[ ! -L "$dropdir" ]]
# Atomic publication without replacing any existing drop-in.
tmp="$(mktemp "$dropdir/.native-XXXXXX")"
printf '%s\n' "$candidate" > "$tmp"
ln -- "$tmp" "$drop"
rm -- "$tmp"
phase=reload_native
ctl daemon-reload
phase=effective_exec
if [[ "$(show ExecStart)" != *"$binary"* ]]; then echo "EFFECTIVE_EXEC_OVERRIDE_BLOCKED $unit drop=${drop##*/}" >&2; exit 1; fi
[[ "$(show ExecStart)" != *python* && "$(show ExecStart)" != *".venv/"* ]]
phase=enablement
[[ "$(show UnitFileState)" == "$enabled" ]]
phase=start_native
started_epoch="$(date +%s)"
if [[ "$status" == active ]]; then ctl start "$unit"; fi
phase=verify_health
health
if [[ "$oneshot" == yes ]]; then
    printf '%s\n' native_command_installed_schedule_preserved > "$receipt/result"
    changed=no
    echo "NATIVE_SCHEDULE_PRESERVED $unit (first scheduled execution not yet verified)"
else
    printf '%s\n' verified_owner > "$receipt/result"
    changed=no
    echo "NATIVE_OWNER_HEALTH_PASS $unit"
fi
