#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
STAGE="$ROOT/shared/lead-lag/releases/$SHA";STATE="$ROOT/shared/lead-lag/state"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.lead_lag.lock";flock -n 9
available="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)"
[[ "$available" =~ ^[0-9]+$ && "$available" -ge 122880 ]] || { echo "LEAD_LAG_MEMORY_GUARD";exit 3; }
unit=delta-algo-demo-btc-lead-lag.service
mapfile -t existing < <(systemctl --user list-units --type=service --state=running --no-legend --plain 'delta-algo-demo*' | awk '{print $1}' | grep -v "^$unit$")
declare -A before
for u in "${existing[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
mkdir -p -m 700 "$STAGE" "$STATE"
cp "$SRC/"*.py "$STAGE/"
"$PY" -m pip install --disable-pip-version-check --target "$STAGE" 'aiohttp>=3.11,<4'
PYTHONPATH="$STAGE" "$PY" -c 'import lead_lag_service'
units="$HOME/.config/systemd/user";mkdir -p "$units";file="$units/$unit"
if [[ -f "$file" ]];then
  # A rerun must not restart or replace a running paper position.
  grep -Fxq 'Environment=TRADING_ENABLED=false' "$file"
  echo "LEAD_LAG_EXISTING_UNIT_PRESERVED"
else
  [[ ! -e "$STATE/lead_lag.sqlite3" ]]
  cat > "$file.tmp" <<EOF
[Unit]
Description=BTC cross-exchange lead-lag two independent paper lanes
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/lead_lag_service.py --state-dir $STATE
Environment=PYTHONUNBUFFERED=1
Environment=TRADING_ENABLED=false
Environment=MODE=demo
Environment=DELTA_RESILIENT_PUBLIC_FEED=1
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
UMask=0077
MemoryMax=128M
[Install]
WantedBy=default.target
EOF
  chmod 644 "$file.tmp";mv "$file.tmp" "$file"
fi
systemctl --user daemon-reload;systemctl --user enable --now "$unit"
ok=false
for n in $(seq 1 100);do
 if curl -fsS --max-time 3 http://127.0.0.1:8774/health | "$PY" -c 'import json,sys;d=json.load(sys.stdin);assert d["paper_only"] and not d["trading_enabled"] and len(d["lanes"])==2 and d["loop_age_s"]<2;assert all(d["connected"].values()) and d["completed_pairs"]>=1 and d["latest_live"] is not None;assert all(d["market"][k] is not None for k in ("quote_age_s","mark_age_s","funding_age_s","product_age_s"));print("LEAD_LAG_RUNTIME_VERIFIED",{"lanes":[x["id"] for x in d["lanes"]],"completed_pairs":d["completed_pairs"],"live_signal":d["latest_live"],"market":d["market"],"orders_submitted":False})' 2>/dev/null;then ok=true;break;fi
 sleep 2
done
for u in "${existing[@]}";do
 [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]] || { echo "EXISTING_PID_CHANGED $u";exit 7; }
done
echo "LEAD_LAG_EXISTING_SERVICES_UNCHANGED=${#existing[@]}"
if [[ "$ok" != true ]];then
 curl -fsS --max-time 3 http://127.0.0.1:8774/health || true
 journalctl --user -u "$unit" -n 15 --no-pager || true
 echo "LEAD_LAG_FEED_READINESS_NOT_VERIFIED";exit 4
fi
echo "LEAD_LAG_PAPER_SERVICE_ACTIVE=YES"
