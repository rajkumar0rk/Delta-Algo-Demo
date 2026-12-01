#!/usr/bin/env bash
# Isolated shared-L2 rollout. No strategy engine edits, real orders or journal resets.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
units="$HOME/.config/systemd/user"
exec 9>"$ROOT/shared/.shared_l2_rollout.lock";flock -n 9 || { echo "L2_BLOCKED=rollout_lock";exit 3; }
headroom(){ awk '/^MemAvailable:/{print $2}' /proc/meminfo; }
[[ "$(headroom)" -ge 196608 ]] || { echo "L2_ROLLOUT_BLOCKED=insufficient_memory";exit 3; }
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
# The shared relay owns its dependencies. Never derive them from a strategy's
# mutable WorkingDirectory. Reuse the verified running relay without restart.
relay=delta-algo-demo-shared-l2.service
file="$units/$relay"
STAGE="$ROOT/shared/l2-relay/$SHA"
committed=false
if [[ -e "$file" ]];then
  systemctl --user is-active --quiet "$relay" || { echo "L2_BLOCKED=relay_inactive";exit 3; }
  live="$(systemctl --user show "$relay" -p WorkingDirectory --value)"
  [[ "$live" == "$ROOT/shared/l2-relay/"* ]] || { echo "L2_BLOCKED=unknown_relay_path";exit 3; }
  cmp -s "$live/shared_l2_relay.py" "$SRC/shared_l2_relay.py" || { echo "L2_BLOCKED=relay_source_differs";exit 3; }
  cmp -s "$live/oi_book.py" "$SRC/oi_book.py" || { echo "L2_BLOCKED=relay_book_source_differs";exit 3; }
  pid="$(systemctl --user show "$relay" -p MainPID --value)"
  # Read only the existing relay's dependency path; no environment dump.
  DEPS="$("$PY" - "$pid" "$ROOT" <<'PY'
from pathlib import Path
import sys
pid,root=sys.argv[1:]
assert pid.isdigit() and int(pid)>0
env=dict(x.split(b"=",1) for x in Path("/proc/"+pid+"/environ").read_bytes().split(bytes([0])) if b"=" in x)
paths=env.get(b"PYTHONPATH",b"").decode().split(":")
assert paths and all(p and Path(p).is_absolute() and Path(p).is_dir() and Path(p).resolve().is_relative_to(Path(root).resolve()) for p in paths)
print(":".join(paths))
PY
)"
  STAGE="$live"
  committed=true
  echo "L2_REUSE_VERIFIED_RUNNING_RELAY"
else
  mkdir -p -m 700 "$STAGE" "$units"
  cp "$SRC/shared_l2_relay.py" "$SRC/oi_book.py" "$STAGE/"
  # New installs have their own dependency directory rather than borrowing a
  # strategy runtime. Existing installed versions remain pinned until verified.
  DEPS="$STAGE/dependencies"
  "$PY" -m pip install --disable-pip-version-check --target "$DEPS" 'aiohttp>=3.9,<4' 'websocket-client>=1.8,<2'
  (cd "$STAGE";PYTHONPATH="$DEPS" "$PY" -c 'import aiohttp,websocket,shared_l2_relay')
cat > "$file.tmp" <<EOF
[Unit]
Description=Shared verified public Delta BTC and ETH L2 relay
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/shared_l2_relay.py
Environment=PYTHONPATH=$DEPS
Environment=PYTHONUNBUFFERED=1
Environment=TRADING_ENABLED=false
Restart=on-failure
RestartSec=30
NoNewPrivileges=true
UMask=0077
[Install]
WantedBy=default.target
EOF
chmod 644 "$file.tmp";mv "$file.tmp" "$file"
systemctl --user daemon-reload
fi
cleanup(){
  if [[ "$committed" != true ]];then
    systemctl --user stop "$relay" || true
    rm -f "$file";systemctl --user daemon-reload || true
  fi
}
trap cleanup EXIT
if [[ "$committed" != true ]];then systemctl --user start "$relay";fi
ready=false
for n in $(seq 1 45);do
  if "$PY" - <<'PY'
import json,urllib.request
with urllib.request.urlopen("http://127.0.0.1:8776/health",timeout=3) as r:h=json.load(r)
print("SHARED_L2_PROBE",h,flush=True)
if h.get("error") in ("HTTP_403","HTTP_429"):raise SystemExit(9)
assert h["connected"] and set(h["symbols"])=={"BTCUSD","ETHUSD"}
for s in h["symbols"].values():
    assert s["book_verified"]
    for k,lim in (("ob_updates",2),("trades",10),("funding_rate",300),("spot_price",300)):
        assert isinstance(s["ages"][k],(int,float)) and 0<=s["ages"][k]<=lim
PY
  then ready=true;break;else rc=$?;[[ "$rc" != 9 ]] || { echo "L2_ROLLOUT_BLOCKED=exchange_handshake_rejected";exit 9; };fi
  sleep 2
done
[[ "$ready" == true ]] || { echo "L2_ROLLOUT_BLOCKED=unverified_shared_feed";exit 5; }
# Exercise the actual client-side validator on snapshots and subsequent deltas.
PYTHONPATH="$STAGE:$DEPS" "$PY" - <<'PY'
import json,time,websocket
from oi_book import DeltaBook
for symbol,index in (("BTCUSD",".DEXBTUSD"),("ETHUSD",".DEETHUSD")):
    ws=websocket.create_connection("ws://127.0.0.1:8776/ws",timeout=5)
    try:
        ws.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":n,"symbols":[symbol]} for n in ("ob_updates","trades","funding_rate")]+[{"name":"spot_price","symbols":[index]}]}}))
        ws.send('{"type":"enable_heartbeat"}')
        book=DeltaBook(symbol);n=0;deadline=time.monotonic()+15
        while n<3 and time.monotonic()<deadline:
            m=json.loads(ws.recv())
            if m.get("type")=="ob_updates":book.update(m);n+=1
        assert n>=3
        print("SHARED_L2_CLIENT_CRC_VERIFIED",symbol,book.seq,flush=True)
    finally:ws.close()
PY
# At this point the relay is proven operational. Keep it active if any service
# is migrated; a failure below must not remove an already-used feed.
systemctl --user enable "$relay"
committed=true
declare -A before=()
mapfile -t all < <(systemctl --user list-units --type=service --state=running --no-legend --plain 'delta-algo-demo*' | awk '{print $1}')
for u in "${all[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
declare -A changed=()
migrated=0;skipped=0;failed=0
ids=(BTC-FLOW-REVERSAL-R19-FROZEN ETH-FLOW-REVERSAL-R19-FROZEN ETH-FLOW-REVERSAL-R23-FROZEN ETH-OI-EXPANSION-R6-FROZEN)
if [[ "${DELTA_L2_BTC_R19_ONLY:-0}" == 1 ]];then ids=(BTC-FLOW-REVERSAL-R19-FROZEN);fi
for id in "${ids[@]}";do
 unit="delta-algo-demo-$id.service"
 state="$ROOT/shared/state/demo/$id"
 pid="$(systemctl --user show "$unit" -p MainPID --value)"
 [[ "$pid" =~ ^[1-9][0-9]*$ ]] || { echo "L2_MIGRATION_SKIP=$id inactive";skipped=$((skipped+1));continue; }
 old="$(readlink -f "/proc/$pid/cwd")"
 [[ "$old" == "$ROOT/shared/"* || "$old" == "$ROOT/releases/"* ]] || { echo "L2_MIGRATION_SKIP=$id unexpected_runtime";skipped=$((skipped+1));continue; }
 case "$id" in
  BTC-FLOW-REVERSAL-*) runner=flow_reversal_r19_runner.py;;
  ETH-OI-EXPANSION-*) runner=eth_oi_expansion_runner.py;;
  ETH-FLOW-REVERSAL-*) runner=eth_flow_reversal_r19_runner.py;;
 esac
 candidate="${runner%_runner.py}_shared_l2_runner.py"
 drop="$units/$unit.d/zz-shared-l2-relay.conf"
 if [[ -f "$drop" ]];then
  if "$PY" - "$state" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
with sqlite3.connect((Path(sys.argv[1])/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
    h=json.loads(db.execute("select payload from heartbeat where id=1").fetchone()[0])
    assert h.get("shared_l2_relay") and h.get("book_verified") and h.get("market_data_status")=="healthy" and 0<=time.time()-h["now"]<=5
PY
  then echo "L2_ALREADY_VERIFIED=$id";migrated=$((migrated+1));continue
  else echo "L2_MIGRATION_SKIP=$id existing_client_unhealthy";skipped=$((skipped+1));continue;fi
 fi
 # Never replace an unknown pinned runtime version.
 if ! cmp -s "$old/$runner" "$SRC/$runner";then
   blob="$(git hash-object "$old/$runner")"
   if [[ "$id" == BTC-FLOW-REVERSAL-R19-FROZEN && "$blob" == f67570470cb8d4716262beee2460f7867d821480 ]];then
     candidate=flow_reversal_r19_legacy_shared_l2_runner.py
     echo "L2_PINNED_LEGACY_SOURCE_VERIFIED=$id"
   else echo "L2_MIGRATION_SKIP=$id pinned_runner_differs_$blob";skipped=$((skipped+1));continue;fi
 fi
 eligible(){
  "$PY" - "$state" "$id" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])/"version_c.sqlite3"
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
    h=json.loads(db.execute("select payload from heartbeat where id=1").fetchone()[0])
    s=json.loads(db.execute("select payload from state where id=1").fetchone()[0])
    assert h["paper"] and h["trading_enabled"] is False and s["profile"]==sys.argv[2]
    # A flat lane may also migrate to reduce duplicate upstream sockets.
    p=s.get("position");pending=s.get("pending")
    # A gap-marked position already must exit on the next executable book
    # under the frozen engine. No synthetic price or manual closure.
    print("L2_POSITION_GUARD",sys.argv[2],{"position":p is not None,"gap":bool(p and p.get("gap")),"pending":bool(pending)},flush=True)
    assert not pending and (p is None or p.get("gap") is True)
PY
 }
 if ! eligible;then echo "L2_MIGRATION_SKIP=$id healthy_or_unsafe";skipped=$((skipped+1));continue;fi
 target="$ROOT/shared/l2-clients/$SHA/$id";mkdir -p -m 700 "$target"
 cp "$old/"*.py "$target/"
 cp "$SRC/$candidate" "$target/$runner"
 if [[ "$id" == *OI-EXPANSION* ]];then cp "$SRC/r6_execution_timing.py" "$SRC/rsi_transport.py" "$target/";fi
 "$PY" - "$pid" "$old" "$target" "$state" <<'PY'
import sys
from pathlib import Path
pid,old,new,state=sys.argv[1:]
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip("\0").split("\0")
assert len(args)==4 and args[2:]==["--state-dir",state]
assert args[1].startswith(old+"/") and Path(args[1]).name.endswith("_runner.py")
assert all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
args[1]=str(Path(new)/Path(args[1]).name)
(Path(new)/"execstart.txt").write_text(" ".join(args))
PY
 "$PY" -m compileall -q "$target"
 if ! (cd "$target";PYTHONPATH="$target:$old" "$PY" -c "import websocket;import ${runner%.py}");then
   echo "L2_MIGRATION_SKIP=$id import_failed";skipped=$((skipped+1));continue
 fi
 # Keep a read-only SQLite backup and old unit config; never overwrite journal.
 "$PY" - "$state" "$target" <<'PY'
import sqlite3,sys
from pathlib import Path
src=Path(sys.argv[1])/"version_c.sqlite3";dst=Path(sys.argv[2])/"pre-migration.sqlite3"
with sqlite3.connect(src.as_uri()+"?mode=ro",uri=True,timeout=3) as s,sqlite3.connect(dst) as d:s.backup(d)
PY
 dropdir="$units/$unit.d";mkdir -p "$dropdir"
 drop="$dropdir/zz-shared-l2-relay.conf";[[ ! -e "$drop" ]]
 systemctl --user stop "$unit"
 if ! eligible 2>/dev/null;then
    systemctl --user start "$unit";changed[$unit]=1;echo "L2_MIGRATION_SKIP=$id state_changed";skipped=$((skipped+1));continue
 fi
 cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$target
ExecStart=
ExecStart=$(cat "$target/execstart.txt")
Environment=PYTHONPATH=$target:$old
Environment=DELTA_SHARED_L2_URL=ws://127.0.0.1:8776/ws
EOF
 chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
 systemctl --user daemon-reload
 changed[$unit]=1
 started="$(date +%s)"
 ok=false
 if systemctl --user start "$unit";then
  for n in $(seq 1 45);do
    if "$PY" - "$state" "$id" "$started" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
p=Path(sys.argv[1])/"version_c.sqlite3"
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
    h=json.loads(db.execute("select payload from heartbeat where id=1").fetchone()[0])
    assert h["profile"]==sys.argv[2] and h["paper"] and h["trading_enabled"] is False
    assert h.get("shared_l2_relay") is True and h["now"]>=float(sys.argv[3])
    assert 0<=time.time()-h["now"]<=5 and h["book_verified"] and h["market_data_status"]=="healthy"
    print("L2_MIGRATION_HEALTHY",sys.argv[2],h.get("signal_ready"),flush=True)
PY
    then ok=true;break;fi
    sleep 2
  done
 fi
 if [[ "$ok" != true ]];then
   systemctl --user stop "$unit" || true
   rm -f "$drop";systemctl --user daemon-reload
   systemctl --user start "$unit"
   echo "L2_MIGRATION_ROLLBACK=$id"
   failed=$((failed+1));continue
 fi
 migrated=$((migrated+1))
done
for u in "${all[@]}";do
 [[ "${changed[$u]:-0}" == 1 ]] && continue
 [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]] || { echo "L2_OTHER_PID_CHANGED=$u";exit 8; }
done
echo "L2_MIGRATION_COMPLETE migrated=$migrated skipped=$skipped failed=$failed"
[[ "$migrated" == "${#ids[@]}" ]] || { echo "L2_MIGRATION_PARTIAL=review_skipped_lanes";exit 6; }
