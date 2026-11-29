#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
# This was the revision-2 rollout. Revision 3 requires the separate all-flat
# preflight and complete budget/candle activation. Do not install mixed code.
if grep -q "runtime_revision=3" "$SRC/rsi_transport.py";then
 echo "COMMON_V3_STAGED_NOT_ACTIVATED";exit 0
fi
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.common_rsi_runtime.lock";flock -n 9
units="$HOME/.config/systemd/user"
mkdir -p "$ROOT/shared/market-data/seed-cache"
chmod 700 "$ROOT/shared/market-data/seed-cache"
INDICATORS="/dev/shm/delta-algo-demo-$(id -u)-indicators"
mkdir -p -m 700 "$INDICATORS"
[[ -d "$INDICATORS" && ! -L "$INDICATORS" && "$(stat -c %u "$INDICATORS")" == "$(id -u)" ]]
chmod 700 "$INDICATORS"
# Only the isolated subscriber is fault-injected. No live bot or upstream hub
# is stopped. The backup stream must deliver a real, fresh trade.
PROBE="$(mktemp -d "$ROOT/shared/common-probe.XXXXXX")";trap 'rm -rf "$PROBE"' EXIT
"$PY" -m pip install --disable-pip-version-check --no-deps --target "$PROBE" 'websocket-client>=1.8,<2'
PYTHONPATH="$PROBE:$SRC" "$PY" "$SRC/probe_live_failover.py"
rm -rf "$PROBE";trap - EXIT

for port in 8770 8771;do
 curl -fsS --max-time 4 "http://127.0.0.1:$port/health" | "$PY" -c 'import json,sys;d=json.load(sys.stdin);assert all(v["connected"] for v in d["upstream"].values());assert all(d["ages"].get("trades:"+s,999)<5 for s in ("BTCUSD","ETHUSD"));print("COMMON_HUB_READY",d["local_clients"])'
done
flat(){
 "$PY" - "$1" <<'PY'
import json,sqlite3,sys
with sqlite3.connect("file:"+sys.argv[1]+"/version_c.sqlite3?mode=ro",uri=True,timeout=3) as c:
    s=json.loads(c.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
    assert not any(s.get(k) for k in ("position","pending_entry","pending_exit","setup"))
    assert "paper_account" in s
PY
}
health(){
 "$PY" - "$1" "$2" <<'PY'
import json,sqlite3,sys,time
with sqlite3.connect("file:"+sys.argv[1]+"/version_c.sqlite3?mode=ro",uri=True,timeout=3) as c:
    h=json.loads(c.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    assert h["now"]>=float(sys.argv[2]) and 0<=time.time()-h["now"]<10
    assert h["market_data_status"]=="healthy" and h["trading_enabled"] is False
    assert h["common_transport"] is True and h["resilient_public_feed"] is True
    assert h.get("runtime_revision")==2 and h.get("shared_live_indicators_enabled") is True
    assert h.get("receive_time_stop_enabled") is True
    assert h.get("quote_evidence_samples",0)>0
PY
}
ids=(BTC_rsi14_version_c btc_rsi14_fixed_trailing btc_rsi14_chandelier btc_rsi14_swing_chandelier_d eth_rsi14_fixed_trailing eth_rsi14_chandelier eth_rsi14_continuation eth_rsi14_swing_chandelier_d)
done_count=0;skipped=0
for id in "${ids[@]}";do
 lane="delta-algo-demo-$id.service";state="$ROOT/shared/state/demo/$id"
 if [[ "$id" == BTC_rsi14_version_c ]];then lane=delta-algo-demo-rsi14-version-c.service;state="$ROOT/shared/state/demo/BTC_rsi14_version_c_points";fi
 drop="$units/$lane.d/99-shared-public-feed.conf"
 if [[ ! -f "$drop" ]] || ! systemctl --user is-active --quiet "$lane";then echo "COMMON_SKIP $id unexpected_runtime";skipped=$((skipped+1));continue;fi
 if health "$state" 0 2>/dev/null;then echo "COMMON_ALREADY_VERIFIED $id";done_count=$((done_count+1));continue;fi
 if ! flat "$state" 2>/dev/null;then echo "COMMON_SKIP $id busy";skipped=$((skipped+1));continue;fi
 pid="$(systemctl --user show "$lane" -p MainPID --value)"
 old="$(readlink -f "/proc/$pid/cwd")"
 [[ "$old" == "$ROOT/shared/market-data/"* ]] || { echo "COMMON_SKIP $id unexpected_source";skipped=$((skipped+1));continue; }
 target="$ROOT/shared/market-data/common-clients/$SHA/$id";mkdir -p "$target"
 cp "$SRC/"*.py "$target/"
 # Preserve the exact pinned engine files instead of silently upgrading
 # the strategy when an older service uses a different source revision.
 for engine in rsi_version_c.py btc_rsi.py eth_rsi.py btc_rsi_d.py eth_rsi_d.py;do
   if [[ -f "$old/$engine" ]];then
     cp "$old/$engine" "$target/$engine"
     cmp -s "$old/$engine" "$target/$engine"
     echo "COMMON_ENGINE_PRESERVED $id $engine"
     if [[ "$id" == *swing_chandelier_d && "$engine" == btc_rsi_d.py ]];then
       "$PY" - "$old/$engine" "$SRC/$engine" "$target/$engine" <<'PY'
import sys
from pathlib import Path
old,new,target=map(Path,sys.argv[1:])
candidate=new.read_text()
reversed_source=candidate.replace("import math\nimport os\n","import math\n",1).replace("\n        occupied=bool(p or (busy and self.paper and os.environ.get('DELTA_D_BUSY_GUARD')=='1'))","",1).replace("swing=bool(not occupied and","swing=bool(not p and").replace("if occupied or ema is None","if p or ema is None")
assert old.read_text() in (candidate,reversed_source),"unexpected pinned D engine; no silent strategy replacement"
target.write_text(candidate)
print("COMMON_D_BUSY_GUARD_PATCH_VERIFIED")
PY
     fi
   fi
 done
 if [[ -d "$old/websocket" ]];then ln -sfn "$(readlink -f "$old/websocket")" "$target/websocket";else "$PY" -m pip install --disable-pip-version-check --no-deps --target "$target" 'websocket-client>=1.8,<2';fi
 "$PY" - "$pid" "$old" "$target" "$state" <<'PY'
import sys
from pathlib import Path
pid,old,new,state=sys.argv[1:]
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip("\0").split("\0")
assert len(args)>=4 and args[1].startswith(old+"/") and args[2:4]==["--state-dir",state]
assert Path(args[1]).name in ("rsi_version_c_runner.py","btc_rsi_d_runner.py","eth_rsi_d_runner.py")
assert all(x and not any(c.isspace() or c in '"\\;%$' for c in x) for x in args)
args[1]=str(Path(new)/Path(args[1]).name)
(Path(new)/"execstart.txt").write_text(" ".join(args))
PY
 "$PY" -m compileall -q "$target"
 # Validate the actual journal schema and frozen engine identity with a
 # disposable in-memory instance. Read-only SQLite; never save or place orders.
 if ! PYTHONPATH="$target" "$PY" - "$state" "$id" <<'PY'
import json,sqlite3,sys,copy
from pathlib import Path
from rsi_version_c import VersionC
from btc_rsi import BtcRSI
from eth_rsi import EthRSI
from rsi_version_c_runner import MinuteStream,bind_runtime_identity
from btc_rsi_d import VersionD
from btc_rsi_d_runner import MinuteStream as BtcDStream
from eth_rsi_d import EthVersionD
from eth_rsi_d_runner import MinuteStream as EthDStream
path,lane=sys.argv[1:]
with sqlite3.connect("file:"+path+"/version_c.sqlite3?mode=ro",uri=True,timeout=3) as db:
    state=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
    hb=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    cfg=state["paper_account"]["config"]
    # Non-D journals may omit tick size in heartbeat. This is a constructor
    # compatibility check only, not a substitute for live product verification.
    tick=float(hb.get("tick_size") or (.05 if lane.startswith("eth") else .5))
    variant=cfg.get("variant","C")
    if lane=="BTC_rsi14_version_c":e=VersionC(tick,copy.deepcopy(state),paper=True);cls=MinuteStream
    elif lane=="btc_rsi14_swing_chandelier_d":e=VersionD(tick,copy.deepcopy(state),paper=True);cls=BtcDStream
    elif lane=="eth_rsi14_swing_chandelier_d":e=EthVersionD(tick,copy.deepcopy(state),paper=True);cls=EthDStream
    elif lane.startswith("btc"):e=BtcRSI(tick,variant,copy.deepcopy(state));cls=MinuteStream
    else:e=EthRSI(tick,variant,copy.deepcopy(state));cls=MinuteStream
    bind_runtime_identity(e,"ETH" if lane.startswith("eth") else "BTC",variant)
    assert e.paper and e.paper_snapshot()["config"]==cfg
    runner=cls(e,None,None);assert runner.heartbeat("warming")["trading_enabled"] is False
    assert runner.seed_spec()[1]==e.asset
print("COMMON_PINNED_ENGINE_PREFLIGHT_OK",lane)
PY
 then echo "COMMON_SKIP $id incompatible_pinned_engine";skipped=$((skipped+1));continue;fi
 backup="$drop.backup-$SHA";cp "$drop" "$backup"
 rollback(){
   trap - EXIT
   systemctl --user stop "$lane" || true
   cp "$backup" "$drop";systemctl --user daemon-reload || true;systemctl --user start "$lane" || true
   echo "COMMON_ROLLBACK $id"
 }
 trap rollback EXIT
 systemctl --user stop "$lane"
 if ! flat "$state" 2>/dev/null;then trap - EXIT;systemctl --user start "$lane";echo "COMMON_SKIP $id state_changed";skipped=$((skipped+1));continue;fi
 started="$(date +%s)"
 cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$target
ExecStart=
ExecStart=$(cat "$target/execstart.txt")
Environment=DELTA_RESILIENT_PUBLIC_FEED=1
Environment=DELTA_SHARED_SEED_CACHE=$ROOT/shared/market-data/seed-cache
Environment=DELTA_SHARED_INDICATOR_CACHE=$INDICATORS
Environment=DELTA_PAPER_FAST_STOP=1
Environment=DELTA_D_BUSY_GUARD=1
EOF
 chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
 systemctl --user daemon-reload;systemctl --user reset-failed "$lane"
 ok=false
 if systemctl --user start "$lane";then
   for n in $(seq 1 100);do
     if systemctl --user is-active --quiet "$lane" && health "$state" "$started" 2>/dev/null;then ok=true;break;fi
     sleep 2
   done
 fi
 if [[ "$ok" != true ]];then rollback;exit 5;fi
 trap - EXIT
 echo "COMMON_MIGRATION_VERIFIED $id";done_count=$((done_count+1))
done
echo "COMMON_MIGRATION_COUNTS migrated=$done_count skipped=$skipped"
# Retry only previously skipped OI lane. Other four public-data lanes have
# already been migrated; do not restart them or call private APIs again.
for lane in delta-algo-demo@BTC_futures_paper15m.service delta-algo-demo@ETH_futures_paper15m.service delta-algo-demo@BTC_futures.service delta-algo-demo@ETH_futures.service;do
 [[ -f "$units/$lane.d/99-resilient-public.conf" ]] || { echo "COMMON_OTHER_LANE_UNVERIFIED $lane";exit 7; }
done
bash "$ROOT/releases/$SHA/deploy/activate_remaining_public_feed.sh" "$SHA"
curl -fsS http://127.0.0.1:8772/health | "$PY" -c 'import json,sys;d=json.load(sys.stdin);print("COMMON_RUNTIME_FINAL",{"risk":d["risk"],"indicators":{k:v["status"] for k,v in d["indicators"].items()}})'
