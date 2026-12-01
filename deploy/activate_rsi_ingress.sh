#!/usr/bin/env bash
# Only replace revision-3 RSI transport; preserve exact strategy and settings.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.rsi_ingress_rollout.lock";flock -n 9
ids=(BTC_rsi14_version_c_points btc_rsi14_fixed_trailing btc_rsi14_chandelier btc_rsi14_swing_chandelier_d eth_rsi14_fixed_trailing eth_rsi14_chandelier eth_rsi14_continuation eth_rsi14_swing_chandelier_d)
done_count=0;skipped=0;failed=0
for id in "${ids[@]}";do
  unit="delta-algo-demo-$id.service"
  [[ "$id" != BTC_rsi14_version_c_points ]] || unit=delta-algo-demo-rsi14-version-c.service
  state="$ROOT/shared/state/demo/$id"
  pid="$(systemctl --user show "$unit" -p MainPID --value)"
  if [[ ! "$pid" =~ ^[1-9][0-9]*$ ]];then echo "RSI_SKIP=$id inactive";skipped=$((skipped+1));continue;fi
  old="$(readlink -f "/proc/$pid/cwd")"
  if [[ "$old" != "$ROOT/shared/"* || ! -f "$old/rsi_transport.py" ]];then echo "RSI_SKIP=$id unexpected_runtime";skipped=$((skipped+1));continue;fi
  flat(){
    "$PY" - "$state" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
with sqlite3.connect((Path(sys.argv[1])/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
    s=json.loads(db.execute("select payload from state where id=1").fetchone()[0])
    h=json.loads(db.execute("select payload from heartbeat where id=1").fetchone()[0])
    assert h["trading_enabled"] is False and h.get("runtime_revision") in (2,3)
    assert not any(s.get(k) for k in ("position","pending","pending_entry","pending_exit","setup"))
    assert 0<=time.time()-h["now"]<15
PY
  }
  healthy(){
    "$PY" - "$state" "$1" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
with sqlite3.connect((Path(sys.argv[1])/"version_c.sqlite3").as_uri()+"?mode=ro",uri=True,timeout=3) as db:
    h=json.loads(db.execute("select payload from heartbeat where id=1").fetchone()[0])
    assert h["trading_enabled"] is False and h.get("runtime_revision")==3 and h.get("isolated_trade_ingress") is True
    assert 0<=time.time()-h["now"]<=10 and h["now"]>=float(sys.argv[2])
    assert h.get("market_data_status")=="healthy" and h.get("receive_time_stop_enabled") is True and h.get("gap_quote_stop_enabled") is True
    print("RSI_INGRESS_HEALTHY",{k:h.get(k) for k in ("public_feed_endpoint","max_processing_queue_s","max_dispatch_age_s","transport_gap_count")},flush=True)
PY
  }
  if cmp -s "$old/rsi_transport.py" "$SRC/rsi_transport.py" && healthy 0;then echo "RSI_ALREADY_VERIFIED=$id";done_count=$((done_count+1));continue;fi
  blob="$(git hash-object "$old/rsi_transport.py")"
  if [[ "$blob" != f2cb2e3be1b2ce9bf4b790e063d8483be27f60b6 && "$blob" != 89e8377e43339821cd7d085e1ef0cbde6d80ca6b ]];then echo "RSI_SKIP=$id incompatible_transport_$blob";skipped=$((skipped+1));continue;fi
  if ! flat 2>/dev/null;then echo "RSI_SKIP=$id busy_or_stale";skipped=$((skipped+1));continue;fi
  target="$ROOT/shared/rsi-ingress/$SHA/$id";mkdir -p -m 700 "$target"
  cp "$old/"*.py "$target/"
  # Version 2 lacks gap_quote_stop and latest_exit_quote. Upgrade the matched
  # transport + evidence modules together, without replacing engine/runner.
  if [[ "$blob" == 89e8377e43339821cd7d085e1ef0cbde6d80ca6b ]];then
    [[ "$(git hash-object "$old/paper_fast_stop.py")" == 27730f93af305109e30c7855283c4d5e1d29bc04 ]] || { echo "RSI_SKIP=$id unexpected_fast_stop";skipped=$((skipped+1));continue; }
  fi
  cp "$SRC/rsi_transport.py" "$SRC/paper_fast_stop.py" "$SRC/paper_quote_evidence.py" "$target/"
  for engine in rsi_version_c.py btc_rsi.py eth_rsi.py btc_rsi_d.py eth_rsi_d.py;do
    if [[ -f "$old/$engine" ]];then cmp "$old/$engine" "$target/$engine";fi
  done
  if ! (cd "$target";PYTHONPATH="$target:$old" "$PY" -c 'import websocket,rsi_transport');then echo "RSI_SKIP=$id import_failed";skipped=$((skipped+1));continue;fi
  "$PY" - "$pid" "$old" "$target" "$state" <<'PY'
from pathlib import Path
import sys
pid,old,new,state=sys.argv[1:]
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
assert len(args)>=4 and args[2:4]==["--state-dir",state]
assert args[1].startswith(old+"/") and Path(args[1]).name in ("rsi_version_c_runner.py","btc_rsi_d_runner.py","eth_rsi_d_runner.py")
assert all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
args[1]=new+"/"+Path(args[1]).name
(Path(new)/"execstart.txt").write_text(" ".join(args))
PY
  "$PY" -m compileall -q "$target"
  dropdir="$HOME/.config/systemd/user/$unit.d";mkdir -p "$dropdir"
  drop="$dropdir/zz-rsi-ingress.conf";[[ ! -e "$drop" ]]
  systemctl --user stop "$unit"
  if ! flat 2>/dev/null;then systemctl --user start "$unit";echo "RSI_SKIP=$id state_changed";skipped=$((skipped+1));continue;fi
  cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$target
ExecStart=
ExecStart=$(cat "$target/execstart.txt")
Environment=PYTHONPATH=$target:$old
Environment=DELTA_PAPER_GAP_QUOTE_STOP=1
EOF
  chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
  systemctl --user daemon-reload
  started="$(date +%s)";ok=false
  if systemctl --user start "$unit";then
    for n in $(seq 1 75);do
      if healthy "$started" 2>/dev/null;then ok=true;break;fi
      sleep 2
    done
  fi
  if [[ "$ok" == true ]];then echo "RSI_MIGRATION_VERIFIED=$id";done_count=$((done_count+1));continue;fi
  if flat 2>/dev/null;then
    systemctl --user stop "$unit";rm -f "$drop";systemctl --user daemon-reload;systemctl --user start "$unit"
    echo "RSI_ROLLBACK=$id"
  else echo "RSI_MANUAL_REVIEW=$id not_flat_or_stale";fi
  failed=$((failed+1))
done
echo "RSI_MIGRATION_COMPLETE migrated=$done_count skipped=$skipped failed=$failed"
[[ "$done_count" == 8 ]]
