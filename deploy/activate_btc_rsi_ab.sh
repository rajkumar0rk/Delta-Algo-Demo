#!/usr/bin/env bash
# Create two independent paper-only services. Never restart an existing bot.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
ROOT="$HOME/delta-algo-demo"
SOURCE="$ROOT/releases/$SHA/vps-btc-ema-st"
STAGE="$ROOT/shared/btc-rsi-ab/releases/$SHA"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.btc_rsi_ab_deploy.lock"
flock -n 9
[[ -x "$PY" && -f "$SOURCE/btc_rsi.py" ]]
existing=(delta-algo-demo@BTC_futures.service delta-algo-demo@ETH_futures.service delta-algo-demo@BTC_futures_paper15m.service delta-algo-demo@ETH_futures_paper15m.service delta-algo-demo-rsi14-version-c.service delta-algo-demo-dashboard.service delta-algo-demo-eth_rsi14_fixed_trailing.service delta-algo-demo-eth_rsi14_chandelier.service delta-algo-demo-eth_rsi14_continuation.service)
declare -A before
for unit in "${existing[@]}";do before[$unit]="$(systemctl --user show "$unit" -p MainPID --value)";done
if [[ ! -d "$STAGE" ]];then
 mkdir -p -m 700 "$STAGE"
 cp "$SOURCE/"*.py "$STAGE/"
 mkdir "$STAGE/tests"
 cp "$SOURCE/tests/"test_rsi_version_c*.py "$SOURCE/tests/test_eth_rsi.py" "$SOURCE/tests/test_btc_rsi.py" "$STAGE/tests/"
 "$PY" -m pip install --disable-pip-version-check --no-deps --target "$STAGE" 'websocket-client>=1.8,<2'
 "$PY" -m compileall -q "$STAGE"
 (cd "$STAGE" && "$PY" -m pytest -q tests/)
 touch "$STAGE/.validated"
fi
[[ -f "$STAGE/.validated" ]]
ids=(btc_rsi14_fixed_trailing btc_rsi14_chandelier)
variants=(A B)
mkdir -p "$HOME/.config/systemd/user"
for i in 0 1;do
 id="${ids[$i]}";v="${variants[$i]}"
 unit="delta-algo-demo-$id.service"
 file="$HOME/.config/systemd/user/$unit"
 state="$ROOT/shared/state/demo/$id"
 mkdir -p -m 700 "$state"
 if [[ -e "$file" ]];then
  [[ -f "$file" && ! -L "$file" ]]
  grep -Fq -- "--state-dir $state --btc-variant $v" "$file"
  grep -Fxq "Environment=TRADING_ENABLED=false" "$file"
  grep -Fq "$ROOT/shared/btc-rsi-ab/releases/" "$file"
  echo "BTC_RSI_AB_EXISTING_UNIT_PRESERVED $id"
  continue
 fi
 [[ ! -e "$state/version_c.sqlite3" ]] || { echo "Unowned state: $id";exit 3; }
 cat > "$file.tmp" <<EOF
[Unit]
Description=BTC RSI14 $v independent fixed 5 lots 10x isolated paper
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/rsi_version_c_runner.py --state-dir $state --btc-variant $v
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
done
systemctl --user daemon-reload
for id in "${ids[@]}";do systemctl --user enable --now "delta-algo-demo-$id.service";done
healthy=false
for attempt in $(seq 1 150);do
 if "$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys,time,subprocess
from pathlib import Path
root=Path(sys.argv[1])/"shared/state/demo"
for v,id in zip("AB",("btc_rsi14_fixed_trailing","btc_rsi14_chandelier")):
    p=root/id/"version_c.sqlite3"
    try:
        with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=2) as db:
            h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
        cfg=h["paper_account"]["config"];age=time.time()-h["now"]
        assert h["profile"]==id and h["asset"]=="BTC" and h["symbol"]=="BTCUSD" and h["variant"]==v
        assert h["paper"] and not h["points_only"] and h["trading_enabled"] is False
        assert cfg["contracts"]==5 and cfg["quantity_btc"]==.005 and cfg["contract_value_btc"]==.001
        assert cfg["leverage"]==10 and cfg["starting_capital_usd"]==100 and cfg["margin_mode"]=="isolated"
        assert cfg["auto_margin_topup"] is False and cfg["compounding"] is False
        assert h["market_data_status"]=="healthy" and h["current_atr"]>0 and h["execution_transport"]=="websocket" and 0<=age<=8
        assert subprocess.run(["systemctl","--user","is-active","--quiet","delta-algo-demo-"+id+".service"]).returncode==0
        print("BTC_RSI_AB_HEALTHY",id,"atr="+str(round(h["current_atr"],6)),"wallet="+str(h["paper_account"]["wallet_usd"]),"heartbeat_age_s="+str(round(age,3)),flush=True)
    except (sqlite3.Error,TypeError,KeyError,ValueError,AssertionError):
        raise SystemExit(1)
PY
 then healthy=true;break;fi
 sleep 2
done
for unit in "${existing[@]}";do
 [[ "$(systemctl --user show "$unit" -p MainPID --value)" == "${before[$unit]}" ]]
 echo "EXISTING_SERVICE_UNCHANGED $unit"
done
if [[ "$healthy" != true ]];then
 "$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys
from pathlib import Path
root=Path(sys.argv[1])/"shared/state/demo"
for id in ("btc_rsi14_fixed_trailing","btc_rsi14_chandelier"):
    p=root/id/"version_c.sqlite3"
    if not p.exists():continue
    with sqlite3.connect(f"file:{p}?mode=ro",uri=True) as db:
        for kind,raw in db.execute("SELECT kind,payload FROM events ORDER BY id DESC LIMIT 5"):
            e=json.loads(raw);print("BTC_RSI_AB_DIAGNOSTIC",id,kind,{k:e.get(k) for k in ("reason","error_type","detail") if k in e})
PY
 echo "BTC_RSI_AB_RUNTIME_NOT_VERIFIED";exit 4
fi
echo "BTC_RSI_AB_TWO_PAPER_SERVICES_ACTIVE=YES"
echo "BTC_RSI_AB_EXCHANGE_ORDER_WRITES=NONE"
