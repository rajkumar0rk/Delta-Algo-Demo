#!/usr/bin/env bash
# Upgrade only the two 15m paper services; no exchange order API or env changes.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/paper-runtime/$SHA/vps-btc-ema-st"
PY="$CURRENT/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.paper_execution_runtime.lock"
flock -n 9
test -x "$PY"
test -f "$STAGE/paper_quote_feed.py"
test ! -e "$STAGE/.env"
cd "$STAGE"
"$PY" -m pip install --disable-pip-version-check --no-deps --target "$STAGE" "websocket-client>=1.8,<2"
"$PY" -m compileall -q .
MODE=demo TRADING_ENABLED=false "$PY" -m pytest -q tests
# Sample production stream over 60 seconds before changing any paper service.
PYTHONPATH="$STAGE" "$PY" - <<'PY'
import time,threading,statistics
from paper_quote_feed import PaperQuoteFeed
feeds={s:PaperQuoteFeed(s,threading.Event()) for s in ("BTCUSD","ETHUSD")}
observed={s:[] for s in feeds}
drops={s:0 for s in feeds}
for f in feeds.values():f.start()
try:
    deadline=time.monotonic()+60
    while time.monotonic()<deadline:
        for s,f in feeds.items():
            rows,dropped=f.drain();drops[s]+=dropped
            observed[s].extend(r[2]["timestamp"] for r in rows)
        time.sleep(.25)
    for s,f in feeds.items():
        rows=observed[s]
        gaps=[b-a for a,b in zip(rows,rows[1:])]
        print("PAPER_WS_PROBE",s,"samples="+str(len(rows)),
              "median_gap_s="+str(round(statistics.median(gaps),3) if gaps else None),
              "max_gap_s="+str(round(max(gaps),3) if gaps else None),
              "dropped="+str(drops[s]),"fresh="+str(bool(f.latest())),flush=True)
        assert len(rows)>=15 and f.latest() and not drops[s],s
finally:
    for f in feeds.values():f.close()
PY
ln -s "$ROOT/shared/.env" "$STAGE/.env"
ln -s "$ROOT/shared/state" "$STAGE/state"
ln -s "$ROOT/shared/lane-env" "$STAGE/lane-env"
ln -s "$CURRENT/.venv" "$STAGE/.venv"

check_lane(){
  "$PY" - "$ROOT" "$1" "$2" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]);asset=sys.argv[2];phase=sys.argv[3]
lane=dotenv_values(root/"shared/lane-env"/f"{asset}_futures_paper15m.env")
p=root/"shared/state/demo"/f"{asset}_futures_paper15m"
assert lane.get("MODE")=="demo" and lane.get("ASSET")==asset and lane.get("MARKET")=="futures"
assert lane.get("TRADING_ENABLED","").lower()=="false" and lane.get("FUTURES_PAPER_ENABLED","").lower()=="true"
assert lane.get("FUTURES_STRATEGY_PROFILE")=="legacy_15m" and lane.get("STATE_DIR")==str(p)
with sqlite3.connect(f"file:{p/'bot.sqlite3'}?mode=ro",uri=True,timeout=6) as db:
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    assert get("strategy_profile")=="legacy_15m" and not get("halted")
    assert not any(get(k) for k in ("active","pending","exit_pending"))
    assert db.execute("SELECT count(*) FROM intents").fetchone()[0]==0
    if phase=="before":
        assert not get("paper_position"),"paper position open"
    else:
        hb=get("heartbeat") or {}
        age=time.time()-float(hb.get("now") or 0)
        print("PAPER_RUNTIME_HEARTBEAT",asset,"age_s="+str(round(age,2)),
              "transport="+str(hb.get("execution_transport")),
              "status="+str(hb.get("market_data_status")),flush=True)
        assert 0<=age<=15 and hb.get("execution_transport")=="websocket"
        assert hb.get("market_data_status")=="healthy" and hb.get("paper") is True
        assert hb.get("trading_enabled") is False
PY
}
lanes=(BTC_futures ETH_futures BTC_options ETH_options BTC_options_1h ETH_options_1h)
declare -A before
for lane in "${lanes[@]}";do
  before["$lane"]="$(systemctl --user show "delta-algo-demo@$lane.service" -p MainPID --value)"
done
dashboard="$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)"
activated=0
for asset in BTC ETH;do
  lane="${asset}_futures_paper15m";unit="delta-algo-demo@$lane.service"
  systemctl --user is-active --quiet "$unit" || { echo "PAPER_SKIPPED $lane inactive";continue; }
  if ! check_lane "$asset" before;then echo "PAPER_SKIPPED $lane journal_guard";continue;fi
  # Preserve paper position state: recheck after stop, restart old code if it changed.
  systemctl --user stop "$unit"
  if ! check_lane "$asset" before;then systemctl --user start "$unit";echo "PAPER_SKIPPED $lane state_changed";continue;fi
  dir="$HOME/.config/systemd/user/$unit.d"
  mkdir -p "$dir"
  drop="$dir/90-paper-execution-runtime.conf"
  if [[ -f "$drop" ]];then cp "$drop" "$ROOT/shared/paper_previous_${asset}_$SHA.conf";fi
  cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$STAGE
ExecStart=
ExecStart=$PY $STAGE/app.py run
EOF
  chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
  systemctl --user daemon-reload
  systemctl --user reset-failed "$unit"
  systemctl --user start "$unit"
  sleep 16
  systemctl --user is-active --quiet "$unit"
  systemctl --user show "$unit" -p ExecStart --value | grep -Fq "$STAGE/app.py"
  check_lane "$asset" after
  echo "PAPER_RUNTIME_ACTIVATED $lane"
  activated=$((activated+1))
done
for lane in "${lanes[@]}";do
  [[ "$(systemctl --user show "delta-algo-demo@$lane.service" -p MainPID --value)" == "${before[$lane]}" ]]
done
[[ "$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)" == "$dashboard" ]]
echo "OTHER_SIX_BOTS_AND_DASHBOARD_UNCHANGED=YES"
# Read current exchange-bot health without credentials or order mutation.
"$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
for asset in ("BTC","ETH"):
    p=Path(sys.argv[1])/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
    with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=6) as db:
        def get(k):
            row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
            return json.loads(row[0]) if row else None
        hb=get("heartbeat") or {}
        print("EXCHANGE_RUNTIME_READONLY",asset,"age_s="+str(round(time.time()-float(hb.get("now",0)),2)),
              "entries_paused="+str(hb.get("entries_paused")),"halted="+str(bool(get("halted"))),
              "transport="+str(hb.get("execution_transport")),flush=True)
PY
echo "PAPER_RUNTIME_ACTIVATED_COUNT=$activated"
[[ "$activated" == 2 ]]
