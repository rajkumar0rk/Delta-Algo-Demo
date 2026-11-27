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
# Migrate only this exact existing paper service, and only if flat.
unit_path="$HOME/.config/systemd/user/$UNIT"
mkdir -p -m 700 "$STATE"
if [[ -e "$unit_path" ]];then
 [[ -f "$unit_path" && ! -L "$unit_path" ]]
 grep -Fq "$ROOT/shared/rsi-version-c/releases/" "$unit_path"
 grep -Fq -- "--state-dir $STATE" "$unit_path"
 grep -Fxq "Environment=TRADING_ENABLED=false" "$unit_path"
fi
check_flat(){
 "$PY" - "$STATE" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])/"version_c.sqlite3"
if p.exists():
    with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
        row=db.execute("SELECT payload FROM state WHERE id=1").fetchone()
        assert not row or not json.loads(row[0]).get("position"),"Version C position open; migration blocked"
PY
}
check_flat
lanes=(delta-algo-demo@BTC_futures.service delta-algo-demo@ETH_futures.service
 delta-algo-demo@BTC_futures_paper15m.service delta-algo-demo@ETH_futures_paper15m.service
 delta-algo-demo-dashboard.service)
declare -A before
for lane in "${lanes[@]}";do
 before[$lane]="$(systemctl --user show "$lane" -p MainPID --value)"
done
"$PY" -m pip install --disable-pip-version-check --no-deps --target "$STAGE" 'websocket-client>=1.8,<2'
"$PY" -m compileall -q "$STAGE"
(cd "$STAGE" && "$PY" -m pytest -q tests/test_rsi_version_c.py tests/test_rsi_version_c_paper.py tests/test_rsi_version_c_reorder.py)
if [[ -f "$unit_path" ]];then
 systemctl --user stop "$UNIT"
 if ! check_flat;then systemctl --user start "$UNIT";exit 3;fi
 cp -p "$unit_path" "$ROOT/shared/rsi-version-c/unit-before-$SHA.conf"
 if [[ -f "$STATE/version_c.sqlite3" ]];then
  "$PY" - "$STATE" "$SHA" <<'PY'
import sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])
with sqlite3.connect(p/"version_c.sqlite3") as source,sqlite3.connect(p/("backup-before-"+sys.argv[2]+".sqlite3")) as dest:
    source.backup(dest)
print("RSI_C_PREVIOUS_JOURNAL_BACKED_UP")
PY
 fi
fi
mkdir -p "$HOME/.config/systemd/user"
cat > "$unit_path.tmp" <<EOF
[Unit]
Description=BTC RSI14 Momentum Retest Version C (fixed 5 lots 10x isolated paper)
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
for attempt in $(seq 1 120);do
 if systemctl --user is-active --quiet "$UNIT" && "$PY" - "$STATE" <<'PY'
import sqlite3,json,sys,time
from pathlib import Path
path=Path(sys.argv[1])/"version_c.sqlite3"
try:
    with sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=2) as db:
        hb=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
        age=time.time()-hb["now"]
        assert hb["profile"]=="rsi14_momentum_retest_c" and not hb["points_only"]
        cfg=hb["paper_account"]["config"]
        assert cfg["starting_capital_usd"]==100 and cfg["leverage"]==10 and cfg["contracts"]==5
        assert cfg["quantity_btc"]==.005 and cfg["margin_mode"]=="isolated"
        assert not cfg["auto_margin_topup"] and not cfg["compounding"]
        assert hb["trading_enabled"] is False and hb["market_data_status"]=="healthy"
        assert hb["execution_transport"]=="websocket" and 0<=age<=8
        print("RSI_C_HEALTHY fixed_lots=5 leverage=10 isolated=True trading_enabled=False heartbeat_age_s="+str(round(age,3)))
        print("RSI_C_REORDER_METRICS",{k:hb.get(k) for k in ("reorder_window_s","reordered_trades","late_trades","max_reorder_s","max_emission_age_s","buffered_trades")})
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
if [[ "$healthy" != true ]];then
 "$PY" - "$STATE" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])/"version_c.sqlite3"
if p.exists():
    with sqlite3.connect(f"file:{p}?mode=ro",uri=True) as db:
        for kind,payload in db.execute("SELECT kind,payload FROM events ORDER BY id DESC LIMIT 12"):
            obj=json.loads(payload)
            print("RSI_C_DIAGNOSTIC",kind,{k:obj.get(k) for k in ("reason","error_type","detail","cutoff") if k in obj})
        row=db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()
        if row:
            hb=json.loads(row[0]);print("RSI_C_LAST_HEARTBEAT",hb.get("market_data_status"),hb.get("now"))
PY
 echo "RSI_C_RUNTIME_NOT_VERIFIED";exit 4
fi
echo "RSI_C_FIXED_ISOLATED_PAPER_ACTIVE=YES"
echo "RSI_C_EXCHANGE_ORDER_WRITES=NONE"
