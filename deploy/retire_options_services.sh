#!/usr/bin/env bash
# Retire ONLY paper options units. Keep journals/config/source for historical audit.
set -Eeuo pipefail
ROOT="$HOME/delta-algo-demo"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
futures=(BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m)
options=(BTC_options ETH_options BTC_options_1h ETH_options_1h)
declare -A before
for lane in "${futures[@]}"; do
 unit="delta-algo-demo@$lane.service"
 systemctl --user is-active --quiet "$unit"
 before[$lane]="$(systemctl --user show "$unit" -p MainPID --value)"
done
# Verify all four lane configs before stopping any unit.
"$ROOT/current/vps-btc-ema-st/.venv/bin/python" - "$ROOT" <<'PY'
from pathlib import Path
from dotenv import dotenv_values
import sys
root=Path(sys.argv[1])
for lane in ("BTC_options","ETH_options","BTC_options_1h","ETH_options_1h"):
    cfg=dotenv_values(root/"shared/lane-env"/(lane+".env"))
    assert cfg.get("MODE")=="demo" and cfg.get("MARKET")=="options"
    assert str(cfg.get("TRADING_ENABLED")).lower()=="false",lane
PY
for lane in "${options[@]}";do
 unit="delta-algo-demo@$lane.service"
 systemctl --user disable --now "$unit"
 systemctl --user mask "$unit"
 [[ "$(systemctl --user show "$unit" -p MainPID --value)" == 0 ]]
 [[ "$(systemctl --user is-enabled "$unit" 2>/dev/null || true)" == masked ]]
 echo "OPTIONS_RETIRED $lane inactive masked journals_preserved"
done
for lane in "${futures[@]}";do
 unit="delta-algo-demo@$lane.service"
 systemctl --user is-active --quiet "$unit"
 [[ "$(systemctl --user show "$unit" -p MainPID --value)" == "${before[$lane]}" ]]
 echo "FUTURES_UNCHANGED $lane active"
done
curl -fsS --max-time 10 http://127.0.0.1:8765/api/dashboard | python3 -c 'import sys,json;d=json.load(sys.stdin);assert d["bot_services"]==4 and {x["id"] for x in d["lanes"]}=={"BTC_futures","ETH_futures","BTC_futures_paper15m","ETH_futures_paper15m"};print("FUTURES_ONLY_DASHBOARD_VERIFIED")'
echo "OPTIONS_RETIREMENT_COMPLETE=YES"
