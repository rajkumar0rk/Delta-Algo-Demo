#!/usr/bin/env bash
# Add resilient public hub and shadow observer, then upgrade only flat paper RSI lanes.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
STAGE="$ROOT/shared/market-data/resilient/$SHA"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.resilient_runtime.lock";flock -n 9
units="$HOME/.config/systemd/user";mkdir -p "$units" "$STAGE"
# Do not bring up more processes if the small VPS lacks reasonable memory headroom.
available="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)"
echo "RUNTIME_MEMORY_AVAILABLE_KIB=$available"
[[ "$available" =~ ^[0-9]+$ && "$available" -ge 122880 ]] || { echo "RUNTIME_INSUFFICIENT_MEMORY";exit 3; }
cp "$SRC/"*.py "$STAGE/"
"$PY" -m pip install --disable-pip-version-check --target "$STAGE" 'aiohttp>=3.11,<4' 'websocket-client>=1.8,<2'
PYTHONPATH="$STAGE" "$PY" -c 'import resilient_market_data,runtime_observer,async_paper_journal,resilient_public_client'
install_unit(){
 local name="$1" entry="$2"
 local file="$units/$name.service"
 if [[ ! -e "$file" ]];then
   cat > "$file.tmp" <<EOF
[Unit]
Description=Delta read-only $name
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/$entry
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
 fi
 systemctl --user daemon-reload
 systemctl --user enable --now "$name.service"
}
install_unit delta-algo-demo-resilient-market-data resilient_market_data.py
ready=false
for n in $(seq 1 50);do
 if curl -fsS --max-time 3 http://127.0.0.1:8771/health | "$PY" -c 'import json,sys;h=json.load(sys.stdin);assert h["role"]=="resilient";assert all(x["connected"] for x in h["upstream"].values());assert all(h["ages"].get("trades:"+s,999)<5 and h["ages"].get("mark_price:MARK:"+s,999)<5 and h["ages"].get("ob_l1:"+s,999)<8 and h["ages"].get("ticker:"+s,999)<10 for s in ("BTCUSD","ETHUSD"));print("RESILIENT_HUB_READY",h)' 2>/dev/null;then ready=true;break;fi
 sleep 2
done
[[ "$ready" == true ]] || { journalctl --user -u delta-algo-demo-resilient-market-data.service -n 15 --no-pager;exit 4; }
PYTHONPATH="$STAGE" "$PY" - <<'PY'
import json,websocket
from resilient_public_client import PublicSession
for symbol in ("BTCUSD","ETHUSD"):
    with PublicSession() as s:
        r=s.get("http://127.0.0.1:8771/v2/products/"+symbol,timeout=10)
        assert r.status_code==200 and r.json()["result"]["symbol"]==symbol
    w=websocket.create_connection("ws://127.0.0.1:8771/ws",timeout=8)
    try:
        w.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"trades","symbols":[symbol]}]}}))
        m=json.loads(w.recv());assert m["sy"]==symbol and m["type"]=="trades"
        print("RESILIENT_SUBSCRIPTION_VERIFIED",symbol,flush=True)
    finally:w.close()
PY
install_unit delta-algo-demo-runtime-observer runtime_observer.py
ready=false
for n in $(seq 1 30);do
 if curl -fsS --max-time 3 http://127.0.0.1:8772/health | "$PY" -c 'import json,sys,time;d=json.load(sys.stdin);assert d["risk"]["paper_lanes"]==11 and 0<=time.time()-d["metrics"]["at"]<40;assert d["metrics"]["resources"]["memory_bytes"]["MemAvailable"]>0;print("RUNTIME_OBSERVER_READY",d["risk"])' 2>/dev/null;then ready=true;break;fi
 sleep 2
done
[[ "$ready" == true ]] || { journalctl --user -u delta-algo-demo-runtime-observer.service -n 15 --no-pager;exit 4; }
# Do not restart or modify the original hub, exchange bots, EMA bots, OI bot or dashboard.
preserve=(delta-algo-demo-market-data.service delta-algo-demo@BTC_futures.service delta-algo-demo@ETH_futures.service delta-algo-demo@BTC_futures_paper15m.service delta-algo-demo@ETH_futures_paper15m.service delta-algo-demo-BTC-OI-EXPANSION-R6-FROZEN.service delta-algo-demo-dashboard.service)
declare -A before
for u in "${preserve[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
ids=(BTC_rsi14_version_c btc_rsi14_fixed_trailing btc_rsi14_chandelier btc_rsi14_swing_chandelier_d eth_rsi14_fixed_trailing eth_rsi14_chandelier eth_rsi14_continuation eth_rsi14_swing_chandelier_d)
flat(){
 "$PY" - "$1" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])/"version_c.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=3) as db:
    s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
    assert not any(s.get(k) for k in ("position","pending_entry","pending_exit","setup"))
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
    assert 0<=time.time()-h["now"]<=8 and h["market_data_status"]=="healthy"
    assert h["trading_enabled"] is False and h.get("resilient_public_feed") is True
    assert h.get("public_feed_endpoint")=="ws://127.0.0.1:8771/ws"
PY
}
migrated=0;skipped=0
for id in "${ids[@]}";do
 lane="delta-algo-demo-$id.service"
 [[ "$id" != BTC_rsi14_version_c ]] || lane=delta-algo-demo-rsi14-version-c.service
 state="$ROOT/shared/state/demo/$id";drop="$units/$lane.d/99-shared-public-feed.conf"
 [[ "$id" != BTC_rsi14_version_c ]] || state="$ROOT/shared/state/demo/BTC_rsi14_version_c_points"
 if [[ ! -f "$drop" ]];then echo "RESILIENT_SKIPPED $id missing_phase_one";skipped=$((skipped+1));continue;fi
 if health "$state" 2>/dev/null;then echo "RESILIENT_ALREADY_VERIFIED $id";migrated=$((migrated+1));continue;fi
 if ! systemctl --user is-active --quiet "$lane" || ! flat "$state" 2>/dev/null;then echo "RESILIENT_SKIPPED $id busy_or_unverified";skipped=$((skipped+1));continue;fi
 pid="$(systemctl --user show "$lane" -p MainPID --value)"
 [[ "$pid" =~ ^[1-9][0-9]*$ ]]
 oldcwd="$(readlink -f "/proc/$pid/cwd")"
 [[ "$oldcwd" == "$ROOT/shared/market-data/clients/"* ]] || { echo "RESILIENT_SKIPPED $id unknown_source";skipped=$((skipped+1));continue; }
 target="$ROOT/shared/market-data/resilient-clients/$SHA/$id";mkdir -p "$target"
 cp "$oldcwd/"*.py "$target/"
 cp "$SRC/runtime_safety.py" "$SRC/resilient_public_client.py" "$SRC/async_paper_journal.py" "$target/"
 ln -sfn "$STAGE/websocket" "$target/websocket"
 "$PY" - "$pid" "$oldcwd" "$target" "$state" <<'PY'
import sys
from pathlib import Path
pid,old,new,state=sys.argv[1:];target=Path(new)
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip("\0").split("\0")
assert len(args)>=4 and args[1].startswith(old+"/") and args[2:4]==["--state-dir",state]
assert all(x and not any(c.isspace() or c in '"\\;%$' for c in x) for x in args)
runner=target/Path(args[1]).name
assert runner.name in ("rsi_version_c_runner.py","btc_rsi_d_runner.py","eth_rsi_d_runner.py")
p=target/"public_market.py";s=p.read_text();needle="self.session = requests.Session()";assert s.count(needle)==1
p.write_text(s.replace("import requests","import requests\nfrom resilient_public_client import PublicSession",1).replace(needle,"self.session = PublicSession()"))
p=runner;s=p.read_text()
def replace(old,new):
    global s
    assert s.count(old)==1,old
    s=s.replace(old,new,1)
replace("from shared_feed_client import public_ws","from shared_feed_client import public_ws\nfrom resilient_public_client import StreamFailover\nfrom runtime_safety import RiskObservation\nfrom async_paper_journal import AsyncPaperJournal")
replace("journal=Journal(args.state_dir)","journal=AsyncPaperJournal(args.state_dir,factory=Journal)")
replace("runner=MinuteStream(engine,journal,pool)","runner=MinuteStream(engine,journal,pool)\n        feed=StreamFailover();shadow=RiskObservation();runner.feed=feed;runner.shadow=shadow")
replace("websocket.create_connection(public_ws(),timeout=8)","feed.connect(websocket,timeout=8)")
replace("return dict(shared_public_feed=True,now=time.time(),","return dict(shared_public_feed=True,resilient_public_feed=True,public_feed_endpoint=self.feed.source,raw_stop_shadow_crossings=self.shadow.crossings,raw_stop_shadow_age_s=self.shadow.max_receive_age_s,now=time.time(),")
replace('at=_timestamp(msg["t"])','at=_timestamp(msg["t"])\n                            shadow.observe(engine.state.get("position"),float(msg["p"]),at,now)')
replace("runner.disconnect()\n                    time.sleep(backoff)","runner.disconnect()\n                    feed.failed()\n                    time.sleep(backoff)")
p.write_text(s)
(target/"execstart.txt").write_text(" ".join([args[0],str(runner),*args[2:]]))
PY
 "$PY" -m compileall -q "$target"
 backup="$drop.backup-$SHA";cp "$drop" "$backup"
 rollback_lane(){
   trap - EXIT
   systemctl --user stop "$lane" || true
   cp "$backup" "$drop";systemctl --user daemon-reload || true
   systemctl --user start "$lane" || true
   echo "RESILIENT_ROLLED_BACK $id"
 }
 trap rollback_lane EXIT
 systemctl --user stop "$lane"
 if ! flat "$state" 2>/dev/null;then trap - EXIT;systemctl --user start "$lane";echo "RESILIENT_SKIPPED $id changed_during_stop";skipped=$((skipped+1));continue;fi
 cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$target
ExecStart=
ExecStart=$(cat "$target/execstart.txt")
Environment=DELTA_SHARED_PUBLIC_FEED=1
EOF
 chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
 systemctl --user daemon-reload;systemctl --user reset-failed "$lane"
 ok=false
 if systemctl --user start "$lane";then
    for n in $(seq 1 100);do
       if systemctl --user is-active --quiet "$lane" && health "$state" 2>/dev/null;then ok=true;break;fi
       sleep 2
    done
 fi
 if [[ "$ok" != true ]];then rollback_lane;exit 5;fi
 trap - EXIT;echo "RESILIENT_MIGRATION_VERIFIED $id";migrated=$((migrated+1))
done
for u in "${preserve[@]}";do
 [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]]
 echo "RESILIENT_UNCHANGED $u"
done
curl -fsS http://127.0.0.1:8772/health | "$PY" -c 'import json,sys;d=json.load(sys.stdin);print("RUNTIME_OBSERVER_FINAL",{"risk":d["risk"],"resources":d["metrics"].get("resources"),"indicators":{k:v["status"] for k,v in d["indicators"].items()}})'
echo "RESILIENT_MIGRATION_COUNTS migrated=$migrated skipped=$skipped"
