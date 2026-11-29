#!/usr/bin/env bash
# Phase 1: verify hub and migrate flat RSI paper lanes only.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st";STAGE="$ROOT/shared/market-data/releases/$SHA"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.shared_market_data_deploy.lock";flock -n 9
units="$HOME/.config/systemd/user";mkdir -p "$units" "$STAGE"
cp "$SRC/shared_market_data.py" "$SRC/shared_feed_client.py" "$STAGE/"
"$PY" -m pip install --disable-pip-version-check --target "$STAGE" 'aiohttp>=3.11,<4' 'websocket-client>=1.8,<2'
# The current bot venv intentionally lacks websocket-client; use the staged dependency.
PYTHONPATH="$STAGE" "$PY" -c 'import aiohttp,websocket;print("SHARED_PROBE_DEPENDENCIES_OK",websocket.__version__)'
UNIT=delta-algo-demo-market-data.service
unitfile="$units/$UNIT"
if [[ ! -e "$unitfile" ]];then
 cat > "$unitfile.tmp" <<EOF
[Unit]
Description=Shared Delta India public BTC ETH market data (local only)
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/shared_market_data.py
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
UMask=0077
[Install]
WantedBy=default.target
EOF
 chmod 644 "$unitfile.tmp";mv "$unitfile.tmp" "$unitfile"
fi
systemctl --user daemon-reload;systemctl --user enable --now "$UNIT"
ready=false
for n in $(seq 1 45);do
 if curl -fsS --max-time 3 http://127.0.0.1:8770/health | "$PY" -c 'import json,sys,time;h=json.load(sys.stdin);assert all(x["connected"] for x in h["upstream"].values());assert all(h["ages"].get("trades:"+s,999)<5 and h["ages"].get("mark_price:MARK:"+s,999)<5 and h["ages"].get("ob_l1:"+s,999)<8 and h["ages"].get("ticker:"+s,999)<10 for s in ("BTCUSD","ETHUSD"));print("SHARED_FEED_LIVE",h)' ;then ready=true;break;fi
 sleep 2
done
[[ "$ready" == true ]] || { journalctl --user -u "$UNIT" -n 15 --no-pager;exit 4; }
# Verify actual local public REST response and cache hit.
for n in 1 2;do curl -fsS --max-time 15 http://127.0.0.1:8770/v2/products/BTCUSD | "$PY" -c 'import json,sys;v=json.load(sys.stdin);assert v["success"] and v["result"]["symbol"]=="BTCUSD"';done
curl -fsS http://127.0.0.1:8770/health | "$PY" -c 'import json,sys;d=json.load(sys.stdin);assert d["counts"]["rest_hits"]>=1;print("SHARED_REST_CACHE_VERIFIED",d["counts"])'
PYTHONPATH="$STAGE" "$PY" - <<'PY'
import websocket,json,time
for symbol in ("BTCUSD","ETHUSD"):
    w=websocket.create_connection("ws://127.0.0.1:8770/ws",timeout=8)
    try:
        w.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"trades","symbols":[symbol]}]}}))
        m=json.loads(w.recv());assert m["sy"]==symbol and m["type"]=="trades" and float(m["p"])>0
        print("LOCAL_SUBSCRIPTION_VERIFIED",symbol,flush=True)
    finally:w.close()
PY
# Migrate from each actual immutable deployed source, not latest research code.
ids=(BTC_rsi14_version_c btc_rsi14_fixed_trailing btc_rsi14_chandelier btc_rsi14_swing_chandelier_d eth_rsi14_fixed_trailing eth_rsi14_chandelier eth_rsi14_continuation eth_rsi14_swing_chandelier_d)
flat(){
 "$PY" - "$1" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])/"version_c.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=3) as db:
    s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
    assert not any(s.get(k) for k in ("position","pending_entry","pending_exit")),"paper position or pending entry"
    assert "paper_account" in s
PY
}
health(){
 "$PY" - "$1" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
p=Path(sys.argv[1])/"version_c.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=2) as db:
    h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    assert 0<=time.time()-h["now"]<=8 and h["market_data_status"]=="healthy" and h["trading_enabled"] is False and h.get("shared_public_feed") is True
PY
}
for id in "${ids[@]}";do
 lane="delta-algo-demo-$id.service"
 [[ "$id" != BTC_rsi14_version_c ]] || lane=delta-algo-demo-rsi14-version-c.service
 state="$ROOT/shared/state/demo/$id";drop="$units/$lane.d/99-shared-public-feed.conf"
 [[ "$id" != BTC_rsi14_version_c ]] || state="$ROOT/shared/state/demo/BTC_rsi14_version_c_points"
 if [[ -e "$drop" ]];then
    if systemctl --user is-active --quiet "$lane" && health "$state";then echo "SHARED_ALREADY_CONFIGURED_VERIFIED $id";continue;fi
    echo "SHARED_EXISTING_MIGRATION_UNHEALTHY $id";exit 5
 fi
 if ! systemctl --user is-active --quiet "$lane" || ! flat "$state";then echo "SHARED_MIGRATION_SKIPPED $id busy_or_unverified";continue;fi
 pid="$(systemctl --user show "$lane" -p MainPID --value)"
 [[ "$pid" =~ ^[1-9][0-9]*$ ]]
 oldcwd="$(readlink -f "/proc/$pid/cwd")"
 [[ "$oldcwd" == "$ROOT/shared/"*"/releases/"* ]] || { echo "SHARED_MIGRATION_SKIPPED $id unknown_source";continue; }
 target="$ROOT/shared/market-data/clients/$SHA/$id";mkdir -p "$target"
 # Copy only the exact deployed Python code, preserve original dependency dirs.
 cp "$oldcwd/"*.py "$target/"
 cp "$SRC/shared_feed_client.py" "$target/"
 for d in "$oldcwd"/websocket "$oldcwd"/websocket_client*.dist-info;do [[ ! -d "$d" ]] || ln -sfn "$d" "$target/$(basename "$d")";done
 [[ -d "$target/websocket" ]] || ln -sfn "$STAGE/websocket" "$target/websocket"
 "$PY" - "$pid" "$oldcwd" "$target" "$state" <<'PY'
import sys
from pathlib import Path
pid,old,new,state=sys.argv[1:];target=Path(new)
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip("\0").split("\0")
assert len(args)>=4 and args[1].startswith(old+"/") and args[2:4]==["--state-dir",state]
assert all(x and not any(c.isspace() or c in '"\\;%$' for c in x) for x in args)
runner=target/Path(args[1]).name
assert runner.name in ("rsi_version_c_runner.py","btc_rsi_d_runner.py","eth_rsi_d_runner.py")
p=target/"public_market.py";s=p.read_text();before='PRODUCTION_PUBLIC_URL = "https://api.india.delta.exchange"';assert before in s
p.write_text(s.replace(before,"from shared_feed_client import public_rest\nPRODUCTION_PUBLIC_URL = public_rest()"))
p=runner;s=p.read_text();needle="websocket.create_connection(PRODUCTION_WS,timeout=8)";assert s.count(needle)==1
s=s.replace(needle,"websocket.create_connection(public_ws(),timeout=8)")
needle="from paper_quote_feed import PRODUCTION_WS";assert needle in s
s=s.replace(needle,needle+"\nfrom shared_feed_client import public_ws")
needle="return dict(now=time.time(),";assert needle in s
s=s.replace(needle,"return dict(shared_public_feed=True,now=time.time(),",1)
p.write_text(s)
(target/"execstart.txt").write_text(" ".join([args[0],str(runner),*args[2:]]))
PY
 "$PY" -m compileall -q "$target"
 # No open/pending position can cross the migration boundary. A missed
 # historical setup is discarded by the runner's normal gap logic.
 # Roll back only this lane if an unexpected installer error occurs after stop.
 rollback_lane(){
   trap - EXIT
   systemctl --user stop "$lane" || true
   rm -f "$drop";systemctl --user daemon-reload || true
   systemctl --user start "$lane" || true
   echo "SHARED_MIGRATION_ROLLED_BACK $id"
 }
 trap rollback_lane EXIT
 systemctl --user stop "$lane"
 if ! flat "$state";then trap - EXIT;systemctl --user start "$lane";echo "SHARED_MIGRATION_SKIPPED $id changed_during_stop";continue;fi
 mkdir -p "$(dirname "$drop")"
 cat > "$drop" <<EOF
[Service]
WorkingDirectory=$target
ExecStart=
ExecStart=$(cat "$target/execstart.txt")
Environment=DELTA_SHARED_PUBLIC_FEED=1
EOF
 systemctl --user daemon-reload
 ok=false
 if systemctl --user start "$lane";then
    for n in $(seq 1 100);do
       if systemctl --user is-active --quiet "$lane" && health "$state" 2>/dev/null;then ok=true;break;fi
       sleep 2
    done
 fi
 if [[ "$ok" != true ]];then
    rollback_lane;exit 5
 fi
 trap - EXIT
 echo "SHARED_MIGRATION_VERIFIED $id"
done
curl -fsS http://127.0.0.1:8770/health | "$PY" -c 'import json,sys;print("SHARED_MARKET_DATA_FINAL",json.load(sys.stdin))'
echo "SHARED_PHASE_ONE_COMPLETE"
