#!/usr/bin/env bash
# Standalone points-only BTC Version C. No changes to any existing bot unit.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}"
[[ "$SHA" =~ ^[a-f0-9]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
STAGE="$ROOT/shared/rsi-version-c/releases/$SHA"
STATE="$ROOT/shared/state/demo/BTC_rsi14_version_c_points"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
UNIT="delta-algo-demo-rsi14-version-c.service"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.rsi_version_c_deploy.lock"
flock -n 9
test -x "$PY"
test -f "$STAGE/rsi_version_c_runner.py"
# This activation only creates a new service. Refuse an unreviewed upgrade.
if systemctl --user is-active --quiet "$UNIT";then
 echo "RSI_C_BLOCKED existing runner already active";exit 3
fi
unit_path="$HOME/.config/systemd/user/$UNIT"
test ! -e "$unit_path" && test ! -L "$unit_path"
mkdir -p -m 700 "$STATE"
test ! -e "$STATE/version_c.sqlite3" || {
 echo "RSI_C_BLOCKED existing journal requires reviewed restart";exit 3; }
lanes=(delta-algo-demo@BTC_futures.service delta-algo-demo@ETH_futures.service
 delta-algo-demo@BTC_futures_paper15m.service delta-algo-demo@ETH_futures_paper15m.service
 delta-algo-demo-dashboard.service)
declare -A before
for lane in "${lanes[@]}";do
 before[$lane]="$(systemctl --user show "$lane" -p MainPID --value)"
done
"$PY" -m pip install --disable-pip-version-check --no-deps --target "$STAGE" 'websocket-client>=1.8,<2'
"$PY" -m compileall -q "$STAGE"
(cd "$STAGE" && "$PY" -m pytest -q tests/test_rsi_version_c.py)
mkdir -p "$HOME/.config/systemd/user"
cat > "$unit_path.tmp" <<EOF
[Unit]
Description=BTC RSI14 Momentum Retest Version C (points-only forward demo)
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/rsi_version_c_runner.py --state-dir $STATE
Environment=PYTHONUNBUFFERED=1
Environment=MODE=demo
Environment=TRADING_ENABLED=false
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
UMask=0077
TimeoutStopSec=15
[Install]
WantedBy=default.target
EOF
chmod 644 "$unit_path.tmp"
mv "$unit_path.tmp" "$unit_path"
systemctl --user daemon-reload
systemctl --user enable --now "$UNIT"
healthy=false
for attempt in $(seq 1 75);do
 if systemctl --user is-active --quiet "$UNIT" && "$PY" - "$STATE" <<'PY'
import sqlite3,json,sys,time
from pathlib import Path
path=Path(sys.argv[1])/"version_c.sqlite3"
try:
    with sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=2) as db:
        hb=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
        age=time.time()-hb["now"]
        assert hb["profile"]=="rsi14_momentum_retest_c" and hb["points_only"]
        assert hb["trading_enabled"] is False and hb["market_data_status"]=="healthy"
        assert hb["execution_transport"]=="websocket" and 0<=age<=8
        print("RSI_C_HEALTHY points_only=True trading_enabled=False heartbeat_age_s="+str(round(age,3)))
except (sqlite3.Error,TypeError,KeyError,ValueError,AssertionError):
    raise SystemExit(1)
PY
 then healthy=true;break;fi
 sleep 2
done
for lane in "${lanes[@]}";do
 [[ "$(systemctl --user show "$lane" -p MainPID --value)" == "${before[$lane]}" ]]
 echo "EXISTING_SERVICE_UNCHANGED $lane"
done
[[ "$healthy" == true ]] || { echo "RSI_C_RUNTIME_NOT_VERIFIED";exit 4; }
echo "RSI_C_POINTS_DEMO_ACTIVE=YES"
echo "RSI_C_EXCHANGE_ORDER_WRITES=NONE"
