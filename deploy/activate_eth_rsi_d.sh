#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st";STAGE="$ROOT/shared/eth-rsi-d/releases/$SHA"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
ID=eth_rsi14_swing_chandelier_d;UNIT="delta-algo-demo-$ID.service";STATE="$ROOT/shared/state/demo/$ID"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.eth_rsi_d_deploy.lock";flock -n 9
existing=(delta-algo-demo@BTC_futures.service delta-algo-demo@ETH_futures.service delta-algo-demo@BTC_futures_paper15m.service delta-algo-demo@ETH_futures_paper15m.service delta-algo-demo-rsi14-version-c.service delta-algo-demo-eth_rsi14_fixed_trailing.service delta-algo-demo-eth_rsi14_chandelier.service delta-algo-demo-eth_rsi14_continuation.service delta-algo-demo-btc_rsi14_fixed_trailing.service delta-algo-demo-btc_rsi14_chandelier.service delta-algo-demo-BTC-OI-EXPANSION-R6-FROZEN.service delta-algo-demo-btc_rsi14_swing_chandelier_d.service delta-algo-demo-dashboard.service)
declare -A before
for unit in "${existing[@]}";do before[$unit]="$(systemctl --user show "$unit" -p MainPID --value)";done
if [[ ! -d "$STAGE" ]];then
 mkdir -p -m 700 "$STAGE";cp "$SRC/"*.py "$STAGE/"
 mkdir "$STAGE/tests";cp "$SRC/tests/test_eth_rsi_d.py" "$STAGE/tests/"
 "$PY" -m pip install --disable-pip-version-check --no-deps --target "$STAGE" 'websocket-client>=1.8,<2'
 "$PY" -m compileall -q "$STAGE"
 (cd "$STAGE" && "$PY" -m pytest -q tests/)
 touch "$STAGE/.validated"
fi
[[ -f "$STAGE/.validated" ]]
mkdir -p -m 700 "$STATE";mkdir -p "$HOME/.config/systemd/user"
file="$HOME/.config/systemd/user/$UNIT"
if [[ -e "$file" ]];then
 [[ -f "$file" && ! -L "$file" ]];grep -Fq -- "--state-dir $STATE" "$file";grep -Fxq "Environment=TRADING_ENABLED=false" "$file";grep -Fq "$ROOT/shared/eth-rsi-d/releases/" "$file"
else
 [[ ! -e "$STATE/version_c.sqlite3" ]]
 cat > "$file.tmp" <<EOF
[Unit]
Description=ETH RSI D Swing Chandelier (paper only)
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/eth_rsi_d_runner.py --state-dir $STATE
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
    assert h["profile"]=="eth_rsi14_swing_chandelier_d" and h["trading_enabled"] is False and h["paper"]
    assert c["contracts"]==5 and c["quantity_eth"]==.05 and c["leverage"]==10 and c["starting_capital_usd"]==100
    assert 0<=time.time()-h["now"]<=8 and h["market_data_status"]=="healthy" and h["current_atr"]>0 and h["ema4"]>0 and h["execution_transport"]=="websocket"
    print("ETH_RSI_D_HEALTHY", {k:h.get(k) for k in ("current_atr","ema4","tick_size","market_data_status")})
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
 echo "ETH_RSI_D_RUNTIME_NOT_VERIFIED";exit 4
fi
echo "ETH_RSI_D_PAPER_ACTIVE=YES"
echo "ETH_RSI_D_EXCHANGE_ORDER_WRITES=NONE"
