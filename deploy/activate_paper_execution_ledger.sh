#!/usr/bin/env bash
# Independent read-only paper accounting. Never restarts a strategy bot.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
STAGE="$ROOT/shared/paper-execution/releases/$SHA"
STATE="$ROOT/shared/paper-execution/state"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.paper_execution_ledger.lock";flock -n 9
available="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)"
echo "PAPER_EXECUTION_AVAILABLE_KIB=$available"
[[ "$available" =~ ^[0-9]+$ && "$available" -ge 122880 ]] || { echo "PAPER_EXECUTION_MEMORY_GUARD";exit 3; }
mkdir -p -m 700 "$STAGE" "$STATE"
cp "$SRC/"*.py "$STAGE/"
"$PY" -m pip install --disable-pip-version-check --target "$STAGE" 'aiohttp>=3.11,<4'
PYTHONPATH="$STAGE" "$PY" -c 'import paper_execution_service,paper_execution_ledger'
units="$HOME/.config/systemd/user";mkdir -p "$units"
unit=delta-algo-demo-paper-execution-ledger.service
file="$units/$unit"
if [[ -e "$file" ]];then cp "$file" "$file.backup-$SHA";fi
cat > "$file.tmp" <<EOF
[Unit]
Description=Delta observed quote paper execution ledger (no orders)
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/paper_execution_service.py --source-root $ROOT/shared/state/demo --ledger-db $STATE/execution.sqlite3 --max-positions 8 --max-margin 800
Environment=PYTHONUNBUFFERED=1
Environment=TRADING_ENABLED=false
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
UMask=0077
MemoryMax=128M
[Install]
WantedBy=default.target
EOF
chmod 644 "$file.tmp";mv "$file.tmp" "$file"
systemctl --user daemon-reload;systemctl --user enable "$unit"
systemctl --user restart "$unit"
ok=false
for n in $(seq 1 60);do
 if curl -fsS --max-time 3 http://127.0.0.1:8773/health | "$PY" -c 'import json,sys;d=json.load(sys.stdin);assert len(d["lanes"])==d["source_lanes"]==8 and not d["errors"];assert d["last_scan_age_s"]<5;assert d["actual_exchange_fills"] is False;assert all(x["quote_age_s"] is not None and x["quote_age_s"]<2 and x["mark_age_s"] is not None and x["mark_age_s"]<5 and x["funding_age_s"] is not None and x["funding_age_s"]<300 and x["product_age_s"] is not None and x["product_age_s"]<600 for x in d["market"].values());print("PAPER_EXECUTION_LEDGER_VERIFIED",{"lanes":len(d["lanes"]),"limits":d["limits"],"market":d["market"],"positions":d["positions"]})' 2>/dev/null;then ok=true;break;fi
 sleep 2
done
if [[ "$ok" != true ]];then
 journalctl --user -u "$unit" -n 15 --no-pager
 echo "PAPER_EXECUTION_EVIDENCE_NOT_READY";exit 4
fi
echo "PAPER_EXECUTION_SERVICE_ONLY=YES"
