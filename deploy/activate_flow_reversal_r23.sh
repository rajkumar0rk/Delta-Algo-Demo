#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st";STAGE="$ROOT/shared/flow-reversal-r23/releases/$SHA"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
ID=BTC-FLOW-REVERSAL-R23-FROZEN;UNIT="delta-algo-demo-$ID.service";STATE="$ROOT/shared/state/demo/$ID"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.flow_reversal_r23_deploy.lock";flock -n 9
mapfile -t existing < <(systemctl --user list-units --type=service --state=running --no-legend --plain "delta-algo-demo*" | awk '{print $1}' | grep -v "^$UNIT$")
declare -A before
for unit in "${existing[@]}";do before[$unit]="$(systemctl --user show "$unit" -p MainPID --value)";done
if [[ ! -d "$STAGE" ]];then
 mkdir -p -m 700 "$STAGE";cp "$SRC/"*.py "$STAGE/"
 mkdir "$STAGE/tests";cp "$SRC/tests/test_flow_reversal_r23.py" "$SRC/tests/r23_frozen_reference.py" "$STAGE/tests/"
 "$PY" -m pip install --disable-pip-version-check --no-deps --target "$STAGE" 'websocket-client>=1.8,<2'
 "$PY" -m compileall -q "$STAGE"
 (cd "$STAGE" && "$PY" -m pytest -q tests/)
 touch "$STAGE/.validated"
fi
[[ -f "$STAGE/.validated" ]]
mkdir -p -m 700 "$STATE";mkdir -p "$HOME/.config/systemd/user"
file="$HOME/.config/systemd/user/$UNIT"
if [[ -e "$file" ]];then
 [[ -f "$file" && ! -L "$file" ]];grep -Fq -- "--state-dir $STATE" "$file";grep -Fxq "Environment=TRADING_ENABLED=false" "$file";grep -Fq "$ROOT/shared/flow-reversal-r23/releases/" "$file"
else
 [[ ! -e "$STATE/version_c.sqlite3" ]]
 cat > "$file.tmp" <<EOF
[Unit]
Description=BTC Flow Reversal R23 Frozen (public L2 paper only)
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/flow_reversal_r23_runner.py --state-dir $STATE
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
 chmod 644 "$file.tmp";mv "$file.tmp" "$file"
fi
systemctl --user daemon-reload;systemctl --user enable --now "$UNIT"
healthy=false
for attempt in $(seq 1 150);do
 if systemctl --user is-active --quiet "$UNIT" && "$PY" - "$STATE" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
try:
    p=Path(sys.argv[1])/"version_c.sqlite3"
    with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=2) as db:
        h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    c=h["paper_account"]["config"]
    assert h["profile"]=="BTC-FLOW-REVERSAL-R23-FROZEN" and h["trading_enabled"] is False and h["paper"]
    assert c["contracts"]==1 and c["quantity_btc"]==.001 and c["leverage"]==1 and c["starting_capital_usd"]==100
    assert 0<=time.time()-h["now"]<=8 and h["market_data_status"]=="healthy" and h["book_verified"] and h["trades_observed"]>0 and h["flow_metrics"]["index_price"]>0 and h["flow_metrics"]["funding_rate"] is not None
    assert h["flow_metrics"]["volatility_min_count"]==144 and h["flow_metrics"]["volatility_required_s"]==86400
    print("R23_HEALTHY", {k:h.get(k) for k in ("flow_metrics","sample_count","signal_ready","trades_observed")})
except (sqlite3.Error,TypeError,KeyError,ValueError,AssertionError):raise SystemExit(1)
PY
 then healthy=true;break;fi
 sleep 2
done
for unit in "${existing[@]}";do
 [[ "$(systemctl --user show "$unit" -p MainPID --value)" == "${before[$unit]}" ]]
 echo "EXISTING_SERVICE_UNCHANGED $unit"
done
if [[ "$healthy" != true ]];then
 journalctl --user -u "$UNIT" -n 15 --no-pager || true
 echo "R23_RUNTIME_NOT_VERIFIED";exit 4
fi
echo "R23_PAPER_ACTIVE=YES"
echo "R23_EXCHANGE_ORDER_WRITES=NONE"
