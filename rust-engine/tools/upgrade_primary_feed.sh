#!/usr/bin/env bash
# Target only the confirmed old public hub. Use already validated immutable release.
set -Eeuo pipefail
umask 077
root="$HOME/delta-algo-demo"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 8>"$root/native-releases/.deploy.lock"; flock -n 8
u=delta-algo-demo-market-data.service
fallback=delta-algo-demo-resilient-market-data.service
old="$root/native-releases/e29da19ae9f1ea442bba16b7d12381b9c1b98ffc/bin/delta-rust-engine"
release="$root/native-releases/9968da9a5f0d9bb21f80ceb93f4d65d3fe46f247"
bin="$release/bin/delta-rust-engine"
probe="$release/bin/support_probe"
(cd "$release"; [[ "$(cat SOURCE_SHA)" == "${release##*/}" && -z "$(find . -type l -print -quit)" ]]; sha256sum --strict -c SHA256SUMS >/dev/null; cmp SHA256SUMS <(find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 sha256sum))
ctl(){ timeout 90 systemctl --user "$@"; }
show(){ ctl show "$1" -p "$2" --value; }
get(){ curl --noproxy '*' -fsS --connect-timeout 2 --max-time 8 "http://127.0.0.1:$1/health"; }
healthy(){ get "$1" | jq -e --arg role "$2" '.runtime=="rust" and .role==$role and .upstream.trades.connected==true and .upstream.quotes.connected==true and (.ages|length==8) and (.ages|to_entries|all(.value>=0 and .value<5))' >/dev/null; }
owner(){ local p; p="$(show "$1" MainPID)"; [[ "$p" =~ ^[1-9][0-9]*$ ]] && readlink -f "/proc/$p/exe"; }
[[ "$(show "$u" ActiveState)" == active && "$(show "$fallback" ActiveState)" == active ]]
if [[ "$(owner "$u")" == "$bin" ]]; then healthy 8770 primary; timeout 145 "$probe" 8770; echo PRIMARY_ALREADY_UPGRADED; exit 0; fi
[[ "$(owner "$u")" == "$old" && "$(show "$u" ExecStart)" == *"argv[]=$old native-public-hub 8770 primary --public-only ;"* ]]
prior="$(show "$u" ExecStart)"
enabled="$(show "$u" UnitFileState)"
fallback_pid="$(show "$fallback" MainPID)"
[[ -z "$(show "$u" ExecStartPre)" && -z "$(show "$u" ExecStop)" && -z "$(show "$u" ExecStartPost)" && -z "$(show "$u" ExecStopPost)" ]]
[[ "$(show "$u" NeedDaemonReload)" != yes ]]
scratch="$(mktemp -d)"
shadow=""
changed=no; ok=no
dropdir="$HOME/.config/systemd/user/$u.d"
drop=""
cleanup(){
    rc=$?; trap - EXIT
    if [[ -n "$shadow" ]]; then kill "$shadow" 2>/dev/null || true; wait "$shadow" 2>/dev/null || true; fi
    if [[ "$changed" == yes && "$ok" != yes ]]; then
        ctl stop "$u" || true
        if [[ -n "$drop" && -f "$drop" && ! -L "$drop" ]]; then rm -f -- "$drop"; fi
        if ctl daemon-reload && [[ "$(show "$u" ExecStart)" == "$prior" ]] && ctl start "$u"; then echo PRIMARY_PRIOR_OWNER_RESTORED; else echo BLOCKED primary_rollback_failed; rc=1; fi
    fi
    rm -rf -- "$scratch"
    exit "$rc"
}
trap cleanup EXIT
flat(){
    timeout 80 "$bin" demo-read-preflight "$root" >"$scratch/preflight" 2>/dev/null &&
    jq -e -s 'map(select(type=="object"))|last|.subaccount1_verified==true and .subaccount2_verified==true and .subaccount1_nonzero_positions==0 and .subaccount1_open_orders==0 and .orders_enabled==false' "$scratch/preflight" >/dev/null
}
healthy 8771 resilient && timeout 145 "$probe" 8771 || { echo BLOCKED fallback_not_verified; exit 3; }
flat || { echo BLOCKED demo_exposure_not_verified_flat; exit 3; }
# Preserve the exact host-wide public REST budget, if configured.
budget=()
pid="$(show "$u" MainPID)"
while IFS= read -r -d '' item; do
    case "$item" in DELTA_HOST_PUBLIC_BUDGET=*) budget+=("$item");; esac
done <"/proc/$pid/environ"
if ss -H -ltn 'sport = :9770' | grep -q .; then echo BLOCKED shadow_port_busy; exit 3; fi
env -i HOME="$HOME" PATH=/usr/bin:/bin "${budget[@]}" nice -n 15 "$bin" native-public-hub 9770 primary --public-only >"$scratch/shadow.log" 2>&1 & shadow=$!
ready=no
for i in {1..40}; do
    kill -0 "$shadow" 2>/dev/null || break
    if healthy 9770 primary; then ready=yes; break; fi
    sleep 2
done
[[ "$ready" == yes ]] && timeout 145 "$probe" 9770 || { echo BLOCKED candidate_live_probe_failed; exit 3; }
# Repeat HTTP responses to check that the corrected request handling works.
for i in {1..10}; do get 9770 | jq -e '.runtime=="rust" and .role=="primary"' >/dev/null; done
kill "$shadow"; wait "$shadow" || true; shadow=""
echo PRIMARY_SHADOW_HTTP_AND_STREAM_PASS
healthy 8771 resilient && flat || { echo BLOCKED fallback_or_exposure_changed; exit 3; }
[[ "$(show "$u" ExecStart)" == "$prior" && "$(show "$fallback" MainPID)" == "$fallback_pid" ]]
last="$(show "$u" DropInPaths | tr ' ' '\n' | awk 'NF{n=split($0,a,"/");print a[n]}' | LC_ALL=C sort | tail -1)"
if [[ -n "$last" ]]; then [[ "$last" =~ ^[A-Za-z0-9_.-]+\.conf$ && ${#last} -lt 210 ]]; name="$last.zz-primary-http-repair.conf"; else name=zz-primary-http-repair.conf; fi
drop="$dropdir/$name"
mkdir -p "$dropdir"; [[ ! -L "$dropdir" && ! -e "$drop" && ! -L "$drop" ]]
echo PRIMARY_CUTOVER_BEGIN
changed=yes
ctl stop "$u"
[[ "$(show "$u" ActiveState)" == inactive ]]
tmp="$(mktemp "$dropdir/.primary-repair.XXXXXXXX")"
printf '[Service]\nExecStart=\nExecStart=%s native-public-hub 8770 primary --public-only\n' "$bin" >"$tmp"
chmod 0644 "$tmp"; ln -- "$tmp" "$drop"; rm -- "$tmp"
ctl daemon-reload
[[ "$(show "$u" ExecStart)" == *"argv[]=$bin native-public-hub 8770 primary --public-only ;"* && "$(show "$u" UnitFileState)" == "$enabled" ]]
ctl start "$u"
ready=no
for i in {1..45}; do
    if [[ "$(owner "$u" || true)" == "$bin" ]] && healthy 8770 primary; then ready=yes; break; fi
    sleep 2
done
[[ "$ready" == yes ]]
timeout 145 "$probe" 8770
for i in {1..15}; do healthy 8770 primary; sleep 1; done
healthy 8771 resilient
[[ "$(show "$fallback" MainPID)" == "$fallback_pid" && "$(show "$u" ActiveState)" == active ]]
ok=yes
echo PRIMARY_HTTP_REPAIR_VERIFIED port=8770 BTC_channels=4 ETH_channels=4 fallback_unchanged=true
