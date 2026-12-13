#!/usr/bin/env bash
# Read-only primary/fallback diagnosis. Never output credentials or private responses.
set -Eeuo pipefail
umask 077
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
scratch="$(mktemp -d)"
trap 'rm -rf -- "$scratch"' EXIT
ctl(){ systemctl --user "$@"; }
for pair in '8770 delta-algo-demo-market-data.service' '8771 delta-algo-demo-resilient-market-data.service'; do
    read -r port u <<<"$pair"
    pid="$(ctl show "$u" -p MainPID --value)"
    cmd="$(ctl show "$u" -p ExecStart --value)"
    mode=unknown
    case "$cmd" in *native-public-hub*) mode=native-public-hub;; *market-data-hub*) mode=market-data-hub;; *delta-rust-engine*) mode=other-native;; esac
    exe="$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)"
    echo "FEED_OWNER port=$port state=$(ctl show "$u" -p ActiveState --value) mode=$mode exe=${exe##*/} restarts=$(ctl show "$u" -p NRestarts --value)"
    if [[ -x "$exe" && "$exe" == */delta-rust-engine ]]; then echo "FEED_BINARY port=$port sha256=$(sha256sum "$exe" | cut -d' ' -f1) release=$(basename "$(dirname "$(dirname "$exe")")")"; fi
    ss -H -ltnp "sport = :$port" | awk -v p="$port" -v pid="$pid" '{printf "FEED_LISTENER port=%s address=%s own_pid=%s\n",p,$4,(index($0,"pid="pid",")>0?"yes":"no")}'
    for route in /health /healthz /api/health /v2/tickers/BTCUSD /v2/tickers/ETHUSD; do
        rc=0
        http="$(curl --noproxy '*' -s --connect-timeout 2 --max-time 15 -o "$scratch/body" -w '%{http_code} %{time_total}' "http://127.0.0.1:$port$route")" || rc=$?
        echo "FEED_HTTP port=$port route=$route curl_rc=$rc result=$http"
        if [[ "$rc" == 0 && "$http" == 200* ]]; then
            if [[ "$route" == /v2/* ]]; then
                jq -c '{success,has_result:(.result!=null),result_type:(.result|type)}' "$scratch/body" | sed "s/^/FEED_REST port=$port /" || true
            else
                jq -c '{keys:keys,runtime,role,upstream,ages,counts,local_clients,cache_keys}' "$scratch/body" | sed "s/^/FEED_HEALTH port=$port /" || true
            fi
        fi
    done
    # Classify recent journal entries only. Do not print log lines.
    journalctl --user -u "$u" --since '-30 min' --no-pager -o cat >"$scratch/journal" 2>/dev/null || true
    for category in bind upstream_read stale_channel subscription_rejected panic 'Address already in use' 'Too many open files'; do
        echo "FEED_JOURNAL port=$port category=$category count=$(grep -icF "$category" "$scratch/journal" || true)"
    done
    if [[ -x "$(dirname "$exe")/support_probe" ]]; then
        if timeout 145 "$(dirname "$exe")/support_probe" "$port" >"$scratch/probe" 2>&1; then
            grep -E '^PUBLIC_SUBSCRIPTION_PASS' "$scratch/probe" || true
            echo "FEED_PROBE port=$port result=pass"
        else
            grep -E '^PUBLIC_SUBSCRIPTION_FAILED [A-Za-z0-9_:.-]+$' "$scratch/probe" | tail -1 || true
            echo "FEED_PROBE port=$port result=fail"
        fi
    fi
done
