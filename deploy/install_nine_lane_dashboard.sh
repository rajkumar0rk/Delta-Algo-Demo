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
exec 9>"$ROOT/shared/.install_nine_lane_dashboard.lock"
flock -n 9 || { echo "Another dashboard upgrade is running"; exit 2; }

all_lanes=(
  BTC_futures_paper15m ETH_futures_paper15m
  BTC_futures ETH_futures
  BTC_options ETH_options
  BTC_options_1h ETH_options_1h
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
echo "PREFLIGHT: Eight strategy bots running; current application release unchanged"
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
    "$APP/.venv/bin/python" -m compileall -q dashboard_v2.py
    MODE=demo TRADING_ENABLED=false DELTA_DEMO_API_KEY='' DELTA_DEMO_API_SECRET='' \
      "$APP/.venv/bin/python" -m pytest -q tests/test_dashboard_v2.py
)

# Test the EXACT new code on loopback port 8766 before touching the existing
# port 8765 dashboard. No exchange calls and no state mutations.
(
    cd "$APP"
    "$APP/.venv/bin/python" -m uvicorn dashboard_v2:app \
        --host 127.0.0.1 --port 8766 --no-access-log --no-proxy-headers \
        > "$ROOT/shared/.dashboard_nine_preview.log" 2>&1
) &
preview=$!
stop_preview(){ kill "$preview" 2>/dev/null || true; wait "$preview" 2>/dev/null || true; }
trap stop_preview EXIT
healthy=false
for n in $(seq 1 20); do
    if curl -fsS --max-time 2 http://127.0.0.1:8766/api/dashboard \
       | "$APP/.venv/bin/python" -c 'import sys,json;d=json.load(sys.stdin);assert d["total_services"]==9 and d["bot_services"]==8 and len(d["lanes"])==8;assert len([x for x in d["lanes"] if x["paper"]])==6' 2>/dev/null; then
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
curl -fsS --max-time 3 -D - -o /dev/null http://127.0.0.1:8766/ \
    | grep -iq "content-security-policy:.*script-src 'self';" || {
      echo "Preview CSP does not allow same-origin external scripts"; exit 4;
    }
stop_preview
trap - EXIT
echo "PREVIEW_OK: nine services found on loopback without touching orders/bots"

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
Description=Delta Demo read-only nine-strategy operations dashboard
[Service]
Type=simple
WorkingDirectory=$APP
Environment=PYTHONUNBUFFERED=1
Environment=MODE=demo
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
       | "$APP/.venv/bin/python" -c 'import sys,json;d=json.load(sys.stdin);assert d["total_services"]==9 and d["bot_services"]==8;assert len(d["lanes"])==8' 2>/dev/null; then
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
    | grep -q 'Delta Demo · Trading Command Center' || { echo "Wrong HTML"; exit 6; }
curl -fsS --max-time 3 http://127.0.0.1:8765/dashboard.js \
    | grep -q 'dashboardJs="ready"' || { echo "Browser script unavailable after deploy"; exit 6; }
echo "DASHBOARD_JS_SERVING_OK localhost=127.0.0.1:8765"
echo "NINE_LANE_DASHBOARD_SUCCESS 127.0.0.1:8765 pinned_commit=$SHA"
echo "ALL_EIGHT_BOTS_UNCHANGED_CURRENT_RELEASE=$old_current"
ok=true
