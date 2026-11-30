#!/usr/bin/env bash
# Upgrade ONLY the read-only localhost dashboard to all 9 strategy lanes.
# Never changes the current symlink, any trading unit, bot credentials, orders,
# exchange positions or SQLite journals. Safe preview + rollback.
set -Eeuo pipefail
umask 077
SHA="${1:?Usage: install_nine_lane_dashboard.sh <40-character git SHA>}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid commit SHA"; exit 2; }
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/releases/$SHA/vps-btc-ema-st"
[[ -f "$APP/dashboard_v2.py" && -f "$APP/dashboard_v2.html" ]] || {
    echo "Nine-lane dashboard release absent"; exit 2;
}
[[ -L "$ROOT/current" ]] || { echo "Current bot release symlink must remain untouched"; exit 2; }
[[ -d "$ROOT/shared/lane-env" && -d "$ROOT/shared/state" ]] || {
    echo "Persistent bot config/state absent"; exit 2;
}
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -S "$XDG_RUNTIME_DIR/bus" ]] || { echo "No user systemd bus"; exit 2; }
LOCK="$ROOT/shared/.install_nine_lane_dashboard.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
    # Recovery ONLY for a verified abandoned localhost:8766 dashboard
    # preview. In a previous release, this Python child inherited fd 9,
    # surviving its parent installer and retaining a stale flock forever.
    # Real in-progress installer shells or trading bots must never be killed.
    command -v fuser >/dev/null || { echo "Dashboard lock held; no fuser available"; exit 2; }
    preview_holder=()
    other_holders=()
    for pid in $(fuser "$LOCK" 2>/dev/null || true); do
        [[ "$pid" == "${BASHPID}" ]] && continue
        [[ "$pid" =~ ^[0-9]+$ ]] || continue
        [[ -r "/proc/$pid/cmdline" ]] || continue
        cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline")"
        if [[ "$cmd" == *"/releases/"* && "$cmd" == *"dashboard_v2:app"* \
           && "$cmd" == *"--host 127.0.0.1"* && "$cmd" == *"--port 8766"* ]]; then
            preview_holder+=("$pid")
        else
            other_holders+=("$pid")
        fi
    done
    if [[ "${#preview_holder[@]}" -ne 1 || "${#other_holders[@]}" -ne 0 ]]; then
        echo "Dashboard installation lock held by unknown/in-progress process; refusing takeover" >&2
        exit 2
    fi
    orphan="${preview_holder[0]}"
    # Double-check no user systemd managed bot or dashboard owns this PID.
    for unit in delta-algo-demo-dashboard.service \
        delta-algo-demo@BTC_futures.service \
        delta-algo-demo@ETH_futures.service \
        delta-algo-demo@BTC_futures_paper15m.service \
        delta-algo-demo@ETH_futures_paper15m.service \
        delta-algo-demo@BTC_options.service \
        delta-algo-demo@ETH_options.service \
        delta-algo-demo@BTC_options_1h.service \
        delta-algo-demo@ETH_options_1h.service; do
        running_pid="$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null || true)"
        if [[ "$running_pid" == "$orphan" ]]; then
            echo "Refusing to stop systemd-managed service PID $orphan" >&2
            exit 2
        fi
    done
    # Revalidate the exact process signature before signalling.
    [[ -r "/proc/$orphan/cmdline" ]] || exit 2
    latest_cmd="$(tr '\0' ' ' < "/proc/$orphan/cmdline")"
    [[ "$latest_cmd" == *"dashboard_v2:app"* && "$latest_cmd" == *"--port 8766"* \
        && "$latest_cmd" == *"--host 127.0.0.1"* ]] || exit 2
    echo "RECOVER_ABANDONED_DASHBOARD_PREVIEW pid=$orphan port=8766; no bot affected"
    kill -TERM "$orphan"
    flock -w 8 9 || { echo "Dashboard lock still held after preview cleanup"; exit 2; }
fi

all_lanes=(
  BTC_futures_paper15m ETH_futures_paper15m
  BTC_futures ETH_futures
)
service_name=delta-algo-demo-dashboard.service
old_current="$(readlink -f "$ROOT/current")"
units_before=()
for lane in "${all_lanes[@]}"; do
    unit="delta-algo-demo@$lane.service"
    systemctl --user is-active --quiet "$unit" || {
        echo "Trading/paper service $unit is not active. Investigate before dashboard rollout."; exit 3;
    }
    units_before+=("$(systemctl --user show "$unit" -p MainPID --value)")
done
rsi_unit=delta-algo-demo-rsi14-version-c.service
systemctl --user is-active --quiet "$rsi_unit"
rsi_pid="$(systemctl --user show "$rsi_unit" -p MainPID --value)"
eth_ids=(eth_rsi14_fixed_trailing eth_rsi14_chandelier eth_rsi14_continuation btc_rsi14_fixed_trailing btc_rsi14_chandelier BTC-OI-EXPANSION-R6-FROZEN btc_rsi14_swing_chandelier_d eth_rsi14_swing_chandelier_d)
declare -A eth_pids
for id in "${eth_ids[@]}";do
 unit="delta-algo-demo-$id.service"
 systemctl --user is-active --quiet "$unit"
 eth_pids[$id]="$(systemctl --user show "$unit" -p MainPID --value)"
done
lead_unit=delta-algo-demo-btc-lead-lag.service
lead_pid="$(systemctl --user show "$lead_unit" -p MainPID --value)"
r19_unit=delta-algo-demo-BTC-FLOW-REVERSAL-R19-FROZEN.service
systemctl --user is-active --quiet "$r19_unit"
r19_pid="$(systemctl --user show "$r19_unit" -p MainPID --value)"
systemctl --user is-active --quiet "$lead_unit"
echo "PREFLIGHT: existing bots and lead-lag service active"
echo "CURRENT_RELEASE $old_current"

# Symlink persistent files into this NEW immutable release. Existing processes
# never execute it; the dashboard needs only read access to the journals.
for name in state lane-env .env; do
    dest="$APP/$name"
    [[ ! -e "$dest" || -L "$dest" ]] || { echo "Unexpected physical $dest"; exit 3; }
    ln -sfn "$ROOT/shared/$name" "$dest"
done
if [[ ! -x "$APP/.venv/bin/python" ]]; then python3 -m venv "$APP/.venv"; fi
"$APP/.venv/bin/python" -m pip install --disable-pip-version-check -q -r "$APP/requirements.txt"
(
    cd "$APP"
    "$APP/.venv/bin/python" -m compileall -q dashboard_v2.py dashboard_v3_data.py operational_assurance.py
    MODE=demo TRADING_ENABLED=false DELTA_DEMO_API_KEY='' DELTA_DEMO_API_SECRET='' \
      "$APP/.venv/bin/python" -m pytest -q tests/test_dashboard_v2.py tests/test_dashboard_v3.py tests/test_operational_assurance.py
)

# Test the EXACT new code on loopback port 8766 before touching the existing
# port 8765 dashboard. No exchange calls and no state mutations.
(
    # A preview must NEVER inherit the long-lived installer flock.
    # exec makes preview=$! the actual uvicorn PID so kill/wait work.
    exec 9>&-
    cd "$APP"
    export DELTA_FUTURES_ONLY=1
    export DELTA_LEAD_LAG_DASHBOARD=1
    export DELTA_R19_DASHBOARD=1
    exec "$APP/.venv/bin/python" -m uvicorn dashboard_v2:app \
        --host 127.0.0.1 --port 8766 --no-access-log --no-proxy-headers
) > "$ROOT/shared/.dashboard_nine_preview.log" 2>&1 &
preview=$!
stop_preview(){ kill "$preview" 2>/dev/null || true; wait "$preview" 2>/dev/null || true; }
trap stop_preview EXIT
healthy=false
for n in $(seq 1 20); do
    if curl -fsS --max-time 2 http://127.0.0.1:8766/api/dashboard \
       | "$APP/.venv/bin/python" -c 'import sys,json;d=json.load(sys.stdin);assert d["total_services"]==17 and d["bot_services"]==16 and len(d["lanes"])==16;assert len([x for x in d["lanes"] if x["paper"]])==14' 2>/dev/null; then
        healthy=true;break
    fi
    sleep 1
done
[[ "$healthy" == true ]] || { echo "New dashboard preview health failed; original dashboard untouched"; exit 4; }
# A JSON-only smoke passed last time, yet browser controls were frozen.
# Require the JS asset to be served successfully with a same-origin CSP.
curl -fsS --max-time 3 http://127.0.0.1:8766/dashboard.js \
    | grep -q 'dashboardJs="ready"' || {
      echo "Client dashboard.js did not load from preview; old dashboard untouched"; exit 4;
    }
curl -fsS --max-time 3 http://127.0.0.1:8766/dashboard-v3.js | "$APP/.venv/bin/python" -c 'import sys;assert "dataset.dashboardV3" in sys.stdin.read()' || { echo 'V3 client script unavailable in preview'; exit 4; }
curl -fsS --max-time 3 http://127.0.0.1:8766/dashboard-v3.css | "$APP/.venv/bin/python" -c 'import sys;assert "Delta Command V3" in sys.stdin.read()' || { echo 'V3 stylesheet unavailable in preview'; exit 4; }
curl -fsS --max-time 3 http://127.0.0.1:8766/api/dashboard/v3/incidents | "$APP/.venv/bin/python" -c 'import json,sys;assert isinstance(json.load(sys.stdin)["incidents"],list)' || { echo 'V3 incident endpoint failed in preview'; exit 4; }
curl -fsS --max-time 3 -D - -o /dev/null http://127.0.0.1:8766/ \
    | grep -iq "content-security-policy:.*script-src 'self';" || {
      echo "Preview CSP does not allow same-origin external scripts"; exit 4;
    }
curl -fsS --max-time 3 http://127.0.0.1:8766/dashboard-v4.js | "$APP/.venv/bin/python" -c 'import sys;assert "dataset.dashboardV4" in sys.stdin.read()' || { echo "V4 client unavailable in preview"; exit 4; }
curl -fsS --max-time 3 http://127.0.0.1:8766/dashboard-v4.css | "$APP/.venv/bin/python" -c 'import sys;assert "Delta Command V4" in sys.stdin.read()' || { echo "V4 stylesheet unavailable in preview"; exit 4; }
curl -fsS --max-time 3 http://127.0.0.1:8766/api/dashboard/v4/assurance | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);assert len(d["lanes"])==16 and d["readiness"]["real_money_readiness"]=="NO_GO"' || { echo "V4 assurance API invalid in preview"; exit 4; }
curl -fsS --max-time 5 'http://127.0.0.1:8766/api/dashboard/v3/trades?lane=BTC_rsi14_version_c&kind=trades' | "$APP/.venv/bin/python" -c 'import json,sys;assert "rows" in json.load(sys.stdin)'
stop_preview
trap - EXIT
echo "PREVIEW_OK: fourteen services found on loopback without touching orders/bots"

# Preserve the old dashboard systemd unit and roll it back if upgrade health
# fails. ONLY the DASHBOARD service is restarted. No futures/options service
# unit is changed, stopped or reloaded.
user_units="$HOME/.config/systemd/user"
unit="$user_units/$service_name"
[[ -f "$unit" ]] || { echo "Original dashboard systemd unit missing"; exit 4; }
backup="$(mktemp "$user_units/.nine-dashboard-rollback.XXXXXX")"
cp -p "$unit" "$backup"
swapped=false
ok=false
rollback() {
    exitcode=$?
    trap - EXIT
    if [[ "$ok" == true ]]; then
        rm -f "$backup"
        exit 0
    fi
    if [[ "$swapped" == true ]]; then
        echo "RESTORE_ORIGINAL_DASHBOARD: new UI health check failed" >&2
        cp -p "$backup" "$unit"
        systemctl --user daemon-reload || true
        systemctl --user restart "$service_name" || true
    fi
    rm -f "$backup"
    exit "$exitcode"
}
trap rollback EXIT

cat > "$unit" <<EOF
[Unit]
Description=Delta Demo read-only futures-only operations dashboard
[Service]
Type=simple
WorkingDirectory=$APP
Environment=PYTHONUNBUFFERED=1
Environment=MODE=demo
Environment=DELTA_FUTURES_ONLY=1
Environment=DELTA_LEAD_LAG_DASHBOARD=1
Environment=DELTA_R19_DASHBOARD=1
ExecStart=$APP/.venv/bin/python -m uvicorn dashboard_v2:app --host 127.0.0.1 --port 8765 --workers 1 --no-access-log --no-proxy-headers
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
UMask=0077
TimeoutStopSec=15
[Install]
WantedBy=default.target
EOF
chmod 644 "$unit"
swapped=true
systemctl --user daemon-reload
systemctl --user restart "$service_name"
healthy=false
for n in $(seq 1 20); do
    if curl -fsS --max-time 2 http://127.0.0.1:8765/api/dashboard \
       | "$APP/.venv/bin/python" -c 'import sys,json;d=json.load(sys.stdin);assert d["total_services"]==17 and d["bot_services"]==16;assert len(d["lanes"])==16' 2>/dev/null; then
        healthy=true;break
    fi
    sleep 1
done
[[ "$healthy" == true ]] || { echo "Dashboard API failed after restart"; exit 5; }
systemctl --user is-active --quiet "$service_name" || { echo "Dashboard service inactive"; exit 5; }

# Verify every bot kept its ORIGINAL PID and remained active.
for i in "${!all_lanes[@]}"; do
    lane="${all_lanes[$i]}"
    unit="delta-algo-demo@$lane.service"
    systemctl --user is-active --quiet "$unit" || { echo "ALERT: $lane no longer active"; exit 6; }
    new_pid="$(systemctl --user show "$unit" -p MainPID --value)"
    [[ "$new_pid" == "${units_before[$i]}" ]] || {
        echo "ALERT: $lane PID changed outside dashboard rollout; investigate"; exit 6;
    }
    echo "UNCHANGED_BOT $lane active original_pid=$new_pid"
done
[[ "$(readlink -f "$ROOT/current")" == "$old_current" ]] || {
    echo "ALERT: original bot release was modified unexpectedly"; exit 6;
}

# Verify the browser HTML and current runtime data through localhost.
curl -fsS --max-time 3 http://127.0.0.1:8765/ \
    | "$APP/.venv/bin/python" -c 'import sys;assert "<title>Delta Command V4 · Evidence &amp; Trading Operations</title>" in sys.stdin.read()' || { echo "Unexpected V4 HTML title"; exit 6; }
curl -fsS --max-time 3 http://127.0.0.1:8765/dashboard.js \
    | grep -q 'dashboardJs="ready"' || { echo "Browser script unavailable after deploy"; exit 6; }
curl -fsS --max-time 3 http://127.0.0.1:8765/dashboard-v3.js | "$APP/.venv/bin/python" -c 'import sys;assert "dataset.dashboardV3" in sys.stdin.read()' || { echo "V3 browser script unavailable"; exit 6; }
curl -fsS --max-time 3 http://127.0.0.1:8765/dashboard-v3.css | "$APP/.venv/bin/python" -c 'import sys;assert "Delta Command V3" in sys.stdin.read()' || { echo "V3 browser stylesheet unavailable"; exit 6; }
curl -fsS --max-time 3 http://127.0.0.1:8765/dashboard-v4.js | "$APP/.venv/bin/python" -c 'import sys;assert "dataset.dashboardV4" in sys.stdin.read()' || { echo "V4 browser script unavailable"; exit 6; }
curl -fsS --max-time 3 http://127.0.0.1:8765/dashboard-v4.css | "$APP/.venv/bin/python" -c 'import sys;assert "Delta Command V4" in sys.stdin.read()' || { echo "V4 browser stylesheet unavailable"; exit 6; }
curl -fsS --max-time 3 http://127.0.0.1:8765/api/dashboard/v4/assurance | "$APP/.venv/bin/python" -c 'import json,sys;assert len(json.load(sys.stdin)["lanes"])==16' || { echo "V4 assurance API unavailable"; exit 6; }
echo "DASHBOARD_JS_SERVING_OK localhost=127.0.0.1:8765; V3/V4 assets available"
echo "NINE_LANE_DASHBOARD_SUCCESS 127.0.0.1:8765 pinned_commit=$SHA"
systemctl --user is-active --quiet "$rsi_unit"
[[ "$(systemctl --user show "$rsi_unit" -p MainPID --value)" == "$rsi_pid" ]]
curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);s=next(x for x in d["lanes"] if x["id"]=="BTC_rsi14_version_c");assert s["state"]=="healthy" and s["config"]["LEVERAGE"]==10 and s["config"]["FIXED_LOTS"]==5 and s["paper_cash_usd"] is not None;print("RSI_C_DASHBOARD_VERIFIED",s["state"],s["paper_cash_usd"],s["trades_count"])'
curl -fsS --max-time 5 'http://127.0.0.1:8765/api/dashboard/v3/performance?lane=BTC_rsi14_version_c' | "$APP/.venv/bin/python" -c 'import json,sys;assert json.load(sys.stdin)["source"]=="paper_closed"'
for id in "${eth_ids[@]}";do
 unit="delta-algo-demo-$id.service"
 systemctl --user is-active --quiet "$unit"
 [[ "$(systemctl --user show "$unit" -p MainPID --value)" == "${eth_pids[$id]}" ]]
 curl -fsS --max-time 5 "http://127.0.0.1:8765/api/dashboard/v3/trades?lane=$id&kind=trades" | "$APP/.venv/bin/python" -c 'import json,sys;assert "rows" in json.load(sys.stdin)'
 curl -fsS --max-time 5 "http://127.0.0.1:8765/api/dashboard/v3/performance?lane=$id" | "$APP/.venv/bin/python" -c 'import json,sys;assert json.load(sys.stdin)["source"]=="paper_closed"'
done
curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);a=[s for s in d["lanes"] if s["id"] in ("eth_rsi14_fixed_trailing","eth_rsi14_chandelier","eth_rsi14_continuation")];assert len(a)==3 and all(s["state"]=="healthy" and s["paper_cash_usd"] is not None and s["paper"] and not s["order_writes"] for s in a);print("ETH_RSI_DASHBOARD_VERIFIED",[(s["id"],s["state"],s["paper_cash_usd"],s["trades_count"]) for s in a])'
curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);a=[s for s in d["lanes"] if s["id"] in ("btc_rsi14_fixed_trailing","btc_rsi14_chandelier")];assert len(a)==2 and all(s["state"]=="healthy" and s["paper_cash_usd"] is not None and s["paper"] and not s["order_writes"] for s in a);print("BTC_RSI_AB_DASHBOARD_VERIFIED",[(s["id"],s["state"],s["paper_cash_usd"],s["trades_count"]) for s in a])'
curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);s=next(s for s in d["lanes"] if s["id"]=="BTC-OI-EXPANSION-R6-FROZEN");assert s["state"]=="healthy" and s["paper_cash_usd"] is not None and s["config"]["LEVERAGE"]==1 and s["config"]["FIXED_LOTS"]==1 and not s["order_writes"];print("OI_DASHBOARD_VERIFIED",s["state"],s["paper_cash_usd"],s["trades_count"],s["oi_metrics"])'
curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);s=next(s for s in d["lanes"] if s["id"]=="btc_rsi14_swing_chandelier_d");assert s["state"]=="healthy" and s["paper_cash_usd"] is not None and s["config"]["LEVERAGE"]==10 and s["config"]["FIXED_LOTS"]==5 and not s["order_writes"] and s["ema4"]>0;print("BTC_RSI_D_DASHBOARD_VERIFIED",s["state"],s["paper_cash_usd"],s["trades_count"])'
curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);s=next(s for s in d["lanes"] if s["id"]=="eth_rsi14_swing_chandelier_d");assert s["state"]=="healthy" and s["paper_cash_usd"] is not None and s["config"]["LEVERAGE"]==10 and s["config"]["QUANTITY_ETH"]==.05 and not s["order_writes"] and s["ema4"]>0;print("ETH_RSI_D_DASHBOARD_VERIFIED",s["state"],s["paper_cash_usd"],s["trades_count"])'
echo "ALL_THIRTEEN_FUTURES_BOTS_UNCHANGED_CURRENT_RELEASE=$old_current"
for id in BTC-LEAD-LAG-1M BTC-LEAD-LAG-L1;do
 curl -fsS --max-time 5 "http://127.0.0.1:8765/api/dashboard/history?lane=$id&kind=trades" | "$APP/.venv/bin/python" -c 'import json,sys;assert "rows" in json.load(sys.stdin)'
 curl -fsS --max-time 5 "http://127.0.0.1:8765/api/dashboard/v3/performance?lane=$id" | "$APP/.venv/bin/python" -c 'import json,sys;assert json.load(sys.stdin)["source"]=="paper_closed"'
done
[[ "$(systemctl --user show "$lead_unit" -p MainPID --value)" == "$lead_pid" ]]
# Require three consecutive genuinely healthy observations, not a single
# transient sample. Keep every original market freshness limit unchanged.
healthy_streak=0
for attempt in $(seq 1 30);do
 if curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);a=[x for x in d["lanes"] if x["id"].startswith("BTC-LEAD-LAG-")];print("LEAD_LAG_HEALTH_SAMPLE",[(x["id"],x["state"],x["heartbeat_age_seconds"],(x.get("lead_lag_metrics") or {}).get("health_reasons")) for x in a]);assert len(a)==2 and all(x["paper"] and not x["order_writes"] and x["paper_cash_usd"] is not None and x["state"]=="healthy" and x["heartbeat_age_seconds"]>=0 for x in a)';then
  healthy_streak=$((healthy_streak+1))
  if [[ "$healthy_streak" -ge 3 ]];then echo "LEAD_LAG_DASHBOARD_VERIFIED three consecutive healthy samples";break;fi
 else healthy_streak=0
 fi
 sleep 2
done
[[ "$healthy_streak" -ge 3 ]] || { echo "LEAD_LAG_HEALTH_UNVERIFIED";exit 7; }
[[ "$(systemctl --user show "$r19_unit" -p MainPID --value)" == "$r19_pid" ]]
curl -fsS --max-time 5 http://127.0.0.1:8765/api/dashboard | "$APP/.venv/bin/python" -c 'import json,sys;d=json.load(sys.stdin);x=next(x for x in d["lanes"] if x["id"]=="BTC-FLOW-REVERSAL-R19-FROZEN");assert x["paper"] and not x["order_writes"] and x["state"]=="healthy" and x["flow_metrics"]["book_verified"] and x["config"]["LEVERAGE"]==1 and x["config"]["FIXED_LOTS"]==1;print("R19_DASHBOARD_VERIFIED",x["state"],x["flow_metrics"])'
curl -fsS --max-time 5 'http://127.0.0.1:8765/api/dashboard/history?lane=BTC-FLOW-REVERSAL-R19-FROZEN&kind=trades' | "$APP/.venv/bin/python" -c 'import json,sys;assert "rows" in json.load(sys.stdin)'
ok=true
