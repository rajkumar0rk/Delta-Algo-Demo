#!/usr/bin/env bash
# Add only new ETH paper services; preserve all running existing strategy PIDs.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
STAGE="$ROOT/shared/eth-microstructure/releases/$SHA"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.eth_microstructure.lock";flock -n 9
headroom(){ awk '/^MemAvailable:/{print $2}' /proc/meminfo; }
echo "ETH_RESOURCE_BEFORE_KIB=$(headroom)"
# Avoid resource exhaustion; stop rollout rather than disturbing existing bots.
[[ "$(headroom)" -ge 262144 ]] || { echo "ETH_DEPLOY_BLOCKED=insufficient_memory_headroom";exit 3; }
[[ "$(df -Pk "$ROOT" | awk 'END{print $4}')" -ge 524288 ]] || { echo "ETH_DEPLOY_BLOCKED=insufficient_disk";exit 3; }
declare -A before
mapfile -t existing < <(systemctl --user list-units --type=service --state=running --no-legend --plain 'delta-algo-demo*' | awk '{print $1}')
for u in "${existing[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
mkdir -p -m 700 "$STAGE" "$HOME/.config/systemd/user"
cp "$SRC/"*.py "$STAGE/"
"$PY" -m pip install --disable-pip-version-check --target "$STAGE" 'aiohttp>=3.11,<4' 'websocket-client>=1.8,<2'
(cd "$STAGE"; "$PY" -m compileall -q .; "$PY" - <<'PY'
import eth_oi_expansion_runner,eth_flow_reversal_r19_runner,eth_flow_reversal_r23_runner,eth_lead_lag_service
from public_market import PublicMarket
c=PublicMarket()
try:
    p=c.product("ETHUSD")
    assert p["symbol"]=="ETHUSD" and p["contract_type"]=="perpetual_futures" and float(p["contract_value"])==.01 and p["trading_status"]=="operational"
    print("ETH_PRODUCT_VERIFIED",p["symbol"],p["contract_value"],p["tick_size"])
finally:c.session.close()
PY
)
new_units=()
create(){
 local id="$1" runner="$2" state="$3" unit="$4" file="$HOME/.config/systemd/user/$4"
 [[ "$(headroom)" -ge 131072 ]] || { echo "ETH_DEPLOY_BLOCKED=memory_headroom_before_$id";exit 3; }
 if [[ -e "$file" ]];then
   [[ ! -L "$file" ]] && grep -Fxq 'Environment=TRADING_ENABLED=false' "$file" && grep -Fq -- "--state-dir $state" "$file" && grep -Fq "$ROOT/shared/eth-microstructure/releases/" "$file"
 else
   [[ ! -e "$state/version_c.sqlite3" && ! -e "$state/lead_lag.sqlite3" ]]
   mkdir -p -m 700 "$state"
   cat > "$file.tmp" <<EOF
[Unit]
Description=ETH $id public-data paper strategy
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/$runner --state-dir $state
Environment=PYTHONUNBUFFERED=1
Environment=MODE=demo
Environment=TRADING_ENABLED=false
Environment=DELTA_RESILIENT_PUBLIC_FEED=1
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
 systemctl --user daemon-reload
 systemctl --user enable --now "$unit"
 new_units+=("$unit")
 sleep 3
 systemctl --user is-active --quiet "$unit"
 echo "ETH_SERVICE_STARTED=$id"
}
for entry in 'ETH-OI-EXPANSION-R6-FROZEN:eth_oi_expansion_runner.py' 'ETH-FLOW-REVERSAL-R19-FROZEN:eth_flow_reversal_r19_runner.py' 'ETH-FLOW-REVERSAL-R23-FROZEN:eth_flow_reversal_r23_runner.py';do
 id="${entry%%:*}";create "$id" "${entry#*:}" "$ROOT/shared/state/demo/$id" "delta-algo-demo-$id.service"
done
create "Lead-Lag" eth_lead_lag_service.py "$ROOT/shared/state/demo/eth-lead-lag" delta-algo-demo-eth-lead-lag.service
ok=false
for attempt in $(seq 1 90);do
 if "$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys,time,urllib.request
from pathlib import Path
root=Path(sys.argv[1])/"shared/state/demo"
for id in ("ETH-OI-EXPANSION-R6-FROZEN","ETH-FLOW-REVERSAL-R19-FROZEN","ETH-FLOW-REVERSAL-R23-FROZEN"):
    p=root/id/"version_c.sqlite3"
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=2) as db:
        h=json.loads(db.execute("select payload from heartbeat where id=1").fetchone()[0])
        cfg=h["paper_account"]["config"]
        assert h["profile"]==id and h["symbol"]=="ETHUSD" and h["paper"] and h["trading_enabled"] is False
        assert cfg["quantity_eth"]==.01 and cfg["contracts"]==1 and cfg["leverage"]==1
        assert -1<=time.time()-h["now"]<=10 and h["book_verified"] and h["market_data_status"]=="healthy"
        print("ETH_L2_VERIFIED",id,{"signal_ready":h["signal_ready"],"sample_count":h["sample_count"]},flush=True)
with urllib.request.urlopen("http://127.0.0.1:8775/health",timeout=3) as r:h=json.load(r)
assert h["paper_only"] and not h["trading_enabled"] and {x["id"] for x in h["lanes"]}=={"ETH-LEAD-LAG-1M","ETH-LEAD-LAG-L1"}
assert h["config"]["quantity_eth"]==.05 and h["config"]["leverage"]==10
assert h["completed_pairs"]>=1 and h["latest_live"] is not None and all(h["connected"].values()) and 0<=h["loop_age_s"]<2
assert all(isinstance(h["market"].get(k),(int,float)) and 0<=h["market"][k]<=limit for k,limit in (("quote_age_s",2),("mark_age_s",5),("funding_age_s",300),("product_age_s",600)))
f=h["funding_stream"];assert f["subscribed"] and f["connection_accepted"]>=2
print("ETH_LEAD_LAG_VERIFIED",h["market"],flush=True)
PY
 then ok=true;break;fi
 sleep 3
done
for u in "${existing[@]}";do
 [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]] || { echo "EXISTING_PID_CHANGED=$u";exit 8; }
done
[[ "$ok" == true ]] || { echo "ETH_FEED_VERIFICATION_INCOMPLETE";exit 5; }
echo "ETH_RESOURCE_AFTER_KIB=$(headroom)"
echo "ETH_FIVE_PAPER_LANES_VERIFIED=YES"
echo "EXISTING_SERVICES_UNCHANGED=${#existing[@]}"
