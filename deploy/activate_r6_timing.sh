#!/usr/bin/env bash
# BTC R6 only: frozen engine preserved byte-for-byte; no exchange orders.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.r6_timing_rollout.lock";flock -n 9
ID=BTC-OI-EXPANSION-R6-FROZEN;UNIT="delta-algo-demo-$ID.service";STATE="$ROOT/shared/state/demo/$ID"
pid="$(systemctl --user show "$UNIT" -p MainPID --value)"
[[ "$pid" =~ ^[1-9][0-9]*$ ]]
old="$(readlink -f "/proc/$pid/cwd")"
[[ "$old" == "$ROOT/shared/"* ]]
# Preserve frozen code, and reject unknown deployed engine/runner variants.
"$PY" - "$old" "$SRC" <<'PY'
import ast,sys
from pathlib import Path
old,src=map(Path,sys.argv[1:])
for name in ("oi_expansion.py","oi_expansion_runner.py","oi_book.py"):
    assert ast.dump(ast.parse((old/name).read_text()))==ast.dump(ast.parse((src/name).read_text())),name+" differs from pinned source"
print("R6_FROZEN_SOURCE_PARITY",flush=True)
PY
flat(){
 "$PY" - "$STATE/version_c.sqlite3" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).as_uri()+"?mode=ro",uri=True,timeout=3) as c:
    h=json.loads(c.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    s=json.loads(c.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
    assert h["paper"] and h["trading_enabled"] is False and s["profile"]=="BTC-OI-EXPANSION-R6-FROZEN"
    assert h.get("oi_poll_interval_s")==600
    print("R6_FLAT_GUARD",{"position":bool(s.get("position")),"pending":bool(s.get("pending")),"heartbeat_age_s":round(time.time()-h["now"],2)},flush=True)
    assert not s.get("position") and not s.get("pending")
    assert 0<=time.time()-h["now"]<15
PY
}
# Allow a bounded flat-only opportunity; never close an existing trade.
for attempt in $(seq 1 30);do
  if flat;then break;fi
  if [[ "$attempt" == 30 ]];then echo "R6_ROLLOUT_BLOCKED=position_pending_or_stale";exit 3;fi
  sleep 10
done
[[ "$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)" -ge 196608 ]]
target="$ROOT/shared/r6-timing/$SHA";mkdir -p -m 700 "$target"
cp "$old/"*.py "$target/"
cp "$SRC/oi_expansion_shared_l2_runner.py" "$target/oi_expansion_runner.py"
cp "$SRC/r6_execution_timing.py" "$SRC/rsi_transport.py" "$target/"
cmp "$old/oi_expansion.py" "$target/oi_expansion.py"
PYTHONPATH="$old:$target" "$PY" -m compileall -q "$target"
(cd "$target";PYTHONPATH="$target:$old" "$PY" -c 'import websocket,oi_expansion_runner,r6_execution_timing')
"$PY" - "$pid" "$old" "$target" "$STATE" <<'PY'
from pathlib import Path
import sys
pid,old,new,state=sys.argv[1:]
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
assert len(args)==4 and args[2:]==["--state-dir",state]
assert args[1]==old+"/oi_expansion_runner.py"
assert all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
args[1]=new+"/oi_expansion_runner.py"
(Path(new)/"execstart.txt").write_text(" ".join(args))
PY
# Verify shared relay and ticker timestamp before any restart.
curl -fsS --max-time 5 http://127.0.0.1:8776/health | "$PY" -c 'import json,sys;h=json.load(sys.stdin);s=h["symbols"]["BTCUSD"];assert h["connected"] and s["book_verified"] and all(s["ages"].get(k) is not None and s["ages"][k]<=v for k,v in (("ob_updates",2),("funding_rate",300),("spot_price",300)))'
(cd "$target";DELTA_RESILIENT_PUBLIC_FEED=1 PYTHONPATH="$target:$old" "$PY" -c 'from oi_expansion_runner import poll_oi;print("R6_OI_TIMESTAMP_PREFLIGHT",poll_oi())')
"$PY" - "$STATE/version_c.sqlite3" "$target/pre-migration.sqlite3" <<'PY'
import sqlite3,sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).as_uri()+"?mode=ro",uri=True,timeout=3) as s,sqlite3.connect(sys.argv[2]) as d:s.backup(d)
PY
dropdir="$HOME/.config/systemd/user/$UNIT.d";mkdir -p "$dropdir"
drop="$dropdir/zz-r6-timing.conf";[[ ! -e "$drop" ]]
mapfile -t others < <(systemctl --user list-units --type=service --state=running --no-legend --plain 'delta-algo-demo*' | awk '{print $1}')
declare -A before
for u in "${others[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
systemctl --user stop "$UNIT"
if ! flat;then systemctl --user start "$UNIT";echo "R6_STATE_CHANGED_BEFORE_STOP";exit 3;fi
cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$target
ExecStart=
ExecStart=$(cat "$target/execstart.txt")
Environment=PYTHONPATH=$target:$old
Environment=DELTA_RESILIENT_PUBLIC_FEED=1
Environment=DELTA_OI_POLL_SECONDS=600
Environment=DELTA_SHARED_L2_URL=ws://127.0.0.1:8776/ws
EOF
chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
systemctl --user daemon-reload
started="$(date +%s)"
ok=false
if systemctl --user start "$UNIT";then
 for n in $(seq 1 60);do
    if "$PY" - "$STATE/version_c.sqlite3" "$started" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).as_uri()+"?mode=ro",uri=True,timeout=3) as db:
    h=json.loads(db.execute("select payload from heartbeat where id=1").fetchone()[0])
    assert h["now"]>=float(sys.argv[2]) and 0<=time.time()-h["now"]<=5
    assert h.get("execution_timing_revision")==1 and h.get("shared_l2_relay") is True and h["book_verified"] and h["market_data_status"]=="healthy"
    assert h["oi_poll_interval_s"]==600 and h["trading_enabled"] is False
    print("R6_TIMING_RUNTIME_VERIFIED",{k:h.get(k) for k in ("max_local_queue_ms","max_exchange_book_age_ms","max_journal_ms","oi_age_s","signal_ready")},flush=True)
PY
    then ok=true;break;fi
    sleep 2
 done
fi
if [[ "$ok" != true ]];then
 # New runner warmup is >=10 minutes. Never roll back if it opened a position.
 if flat;then
   systemctl --user stop "$UNIT";rm -f "$drop";systemctl --user daemon-reload
   systemctl --user start "$UNIT";echo "R6_TIMING_ROLLBACK"
 else echo "R6_TIMING_MANUAL_REVIEW_REQUIRED";fi
 exit 5
fi
for u in "${others[@]}";do
 [[ "$u" == "$UNIT" ]] && continue
 [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]] || { echo "R6_OTHER_SERVICE_CHANGED=$u";exit 8; }
done
echo "R6_TIMING_DEPLOYED=YES"
