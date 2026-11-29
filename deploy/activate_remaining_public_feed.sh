#!/usr/bin/env bash
# Public-feed only rollout; exact existing deployed strategy code copied.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";CURRENT="$ROOT/current/vps-btc-ema-st"
SRC="$ROOT/releases/$SHA/vps-btc-ema-st";PY="$CURRENT/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
units="$HOME/.config/systemd/user"
exec 9>"$ROOT/shared/.remaining_public_feed.lock";flock -n 9
# Both existing hubs must be live before any change.
for port in 8770 8771;do
 curl -fsS --max-time 4 "http://127.0.0.1:$port/health" | "$PY" -c 'import json,sys;d=json.load(sys.stdin);assert all(v["connected"] for v in d["upstream"].values());assert all(d["ages"].get("trades:"+s,999)<5 and d["ages"].get("ob_l1:"+s,999)<8 for s in ("BTCUSD","ETHUSD"));print("HUB_PRECHECK",d["local_clients"])'
done
# Test actual alternate stream without disrupting the primary or active bots.
PROBE="$(mktemp -d "$ROOT/shared/public-probe.XXXXXX")";trap 'rm -rf "$PROBE"' EXIT
"$PY" -m pip install --disable-pip-version-check --no-deps --target "$PROBE" 'websocket-client>=1.8,<2'
PYTHONPATH="$PROBE:$SRC" "$PY" - <<'PY'
import json,websocket,time
from resilient_public_client import StreamFailover
from paper_quote_feed import PaperQuoteFeed
from threading import Event
for symbol in ("BTCUSD","ETHUSD"):
    selector=StreamFailover()
    for expected in ("8771","8770"):
        assert expected in selector.source
        feed=PaperQuoteFeed(symbol,Event())
        w=selector.connect(websocket,timeout=5)
        try:
            w.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"mark_price","symbols":["MARK:"+symbol]},{"name":"ob_l1","symbols":[symbol]},{"name":"ticker","symbols":[symbol]}]}}))
            until=time.monotonic()+15
            while time.monotonic()<until and not feed.latest():feed.accept(json.loads(w.recv()))
            assert feed.latest(),(symbol,expected)
            print("ALTERNATE_FEED_LIVE",symbol,expected,flush=True)
        finally:w.close()
        selector.failed()
PY
check_flat() {
  PYTHONPATH="$CURRENT" "$PY" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys
from pathlib import Path
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
from types import SimpleNamespace
root=Path(sys.argv[1]); asset=sys.argv[2]
settings=dotenv_values(root/"shared/.env")
cfg=dotenv_values(root/"shared/lane-env"/f"{asset}_futures.env")
def ok(cond,why):
    if not cond:raise SystemExit("V4_FLAT_BLOCKED="+asset+"_"+why)
ok(settings.get("MODE","demo")=="demo" and cfg.get("MODE")=="demo","not_demo")
ok(cfg.get("ASSET")==asset and cfg.get("MARKET")=="futures","wrong_market")
ok(str(cfg.get("TRADING_ENABLED")).lower()=="true"
   and str(cfg.get("FUTURES_PAPER_ENABLED")).lower()=="false","not_order_lane")
ok(cfg.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","profile_changed")
p=root/"shared/state/demo"/f"{asset}_futures_exchange"
ok(cfg.get("STATE_DIR")==str(p),"unexpected_state_path")
with sqlite3.connect(f"file:{p/'bot.sqlite3'}?mode=ro",uri=True,timeout=6) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    ok(not get("halted"),"already_halted")
    ok(get("strategy_profile")=="ema20_st_1h_100_50","journal_profile_changed")
    ok(not any(get(k) for k in ("active","pending","exit_pending")),
       "open_journal_position_or_intent")
    ok(db.execute(
       "SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'"
       ).fetchone()[0]==0,"unresolved_order_intents")
    bound=get("strategy_exchange_account_id")
ok(bool(bound),"missing_account_binding")
ok(bool(settings.get("DELTA_DEMO_API_KEY") and settings.get("DELTA_DEMO_API_SECRET")),
   "missing_demo_credentials")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
        key=settings["DELTA_DEMO_API_KEY"],secret=settings["DELTA_DEMO_API_SECRET"]))
ident=api.account_identity()
ok(ident.get("margin_mode")=="portfolio" and str(ident.get("user_id"))==str(bound),
   "wrong_margin_or_account")
product=api.product(asset+"USD")
ok(product.get("symbol")==asset+"USD","wrong_demo_product")
pid=int(product["id"])
ok(position_size(api.position(pid))==0,"nonzero_exchange_position")
ok(len(result_list(api.open_orders(pid)))==0,"exchange_orders_present")
print("V4_EXCHANGE_FLAT_CONFIRMED",asset,"position=0 orders=0 intents=0",flush=True)
PY
}

check_heartbeat(){
  "$PY" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
root=Path(sys.argv[1]);asset=sys.argv[2]
p=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=6) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat") or {}
    age=time.time()-float(hb.get("now") or 0)
    status=hb.get("market_data_source")
    halted=get("halted")
    transport=hb.get("execution_transport")
    print("EXECUTION_RUNTIME_HEARTBEAT",asset,"transport="+str(transport),"entries_paused="+str(hb.get("entries_paused")),flush=True)
    print("V4_POSTSTART",asset,f"heartbeat_age_s={age:.1f}",
          f"source={status}",f"halted={bool(halted)}",flush=True)
    wallet=get("wallet_sync_status") or {}
    count=db.execute("SELECT COUNT(*) FROM wallet_transactions").fetchone()[0]
    print("V4_WALLET_POSTSTART",asset,
          "schema="+str(get("wallet_last_attempt_schema")),
          "status="+str(wallet.get("status")),
          "transactions="+str(count),flush=True)
    if age>25 or age < -8 or halted or status!="india_production_public" or transport!="websocket":
        raise SystemExit("V4_POSTSTART_NOT_HEALTHY_"+asset)
PY
}


paper_flat(){
 "$PY" - "$1" "$2" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1]);kind=sys.argv[2]
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=3) as db:
    if kind=="oi":
        s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
        assert not any(s.get(k) for k in ("position","pending"))
        assert s["profile"]=="BTC-OI-EXPANSION-R6-FROZEN"
    else:
        def get(k):
            r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
            return json.loads(r[0]) if r else None
        assert get("strategy_profile")=="legacy_15m" and not get("halted")
        assert not any(get(k) for k in ("active","pending","exit_pending","paper_position"))
        assert db.execute("SELECT count(*) FROM intents").fetchone()[0]==0
PY
}
paper_health(){
 "$PY" - "$1" "$2" "$3" <<'PY'
import json,sqlite3,sys,time
p,kind,started=sys.argv[1:]
with sqlite3.connect("file:"+p+"?mode=ro",uri=True,timeout=3) as db:
    h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1" if kind=="oi" else "SELECT value FROM kv WHERE key='heartbeat'").fetchone()[0])
    assert 0<=time.time()-h["now"]<15 and h["now"]>=float(started)
    assert h["market_data_status"]=="healthy" and h["trading_enabled"] is False
    if kind=="oi":assert h["book_verified"] and h["shared_oi_rest"]
    else:assert h["execution_transport"]=="websocket"
PY
}
migrate(){
 local kind="$1" asset="$2" unit="$3" db="$4"
 local drop="$units/$unit.d/99-resilient-public.conf"
 if [[ -f "$drop" ]];then echo "PUBLIC_ALREADY_CONFIGURED $unit";return;fi
 systemctl --user is-active --quiet "$unit" || { echo "PUBLIC_SKIP $unit inactive";return; }
 if [[ "$kind" == exchange ]];then
    check_flat "$asset" || { echo "PUBLIC_SKIP $unit exchange_not_flat";return; }
 else paper_flat "$db" "$kind" || { echo "PUBLIC_SKIP $unit paper_not_flat";return; };fi
 local pid old target
 pid="$(systemctl --user show "$unit" -p MainPID --value)"
 old="$(readlink -f "/proc/$pid/cwd")"
 [[ "$old" == "$ROOT/"* && -f "$old/public_market.py" ]] || { echo "PUBLIC_SKIP $unit unknown_release";return; }
 target="$ROOT/shared/public-rollout/$SHA/$kind-$asset"
 mkdir -p "$target" "$(dirname "$drop")"
 cp "$old/"*.py "$target/"
 for link in .env state lane-env .venv websocket;do
   if [[ -e "$old/$link" ]];then ln -sfn "$(readlink -f "$old/$link")" "$target/$link";fi
 done
 if [[ ! -e "$target/websocket" ]];then
    # persistent dependency directory (probe temp will be removed)
    "$PY" -m pip install --disable-pip-version-check --no-deps --target "$target" 'websocket-client>=1.8,<2'
 fi
 cp "$SRC/runtime_safety.py" "$SRC/resilient_public_client.py" "$SRC/public_market.py" "$target/"
 if [[ "$kind" == ema ]];then cp "$SRC/paper_quote_feed.py" "$target/";fi
 if [[ "$kind" == oi ]];then cp "$SRC/oi_expansion.py" "$SRC/oi_expansion_runner.py" "$target/";fi
 "$PY" - "$pid" "$old" "$target" <<'PY'
import sys
from pathlib import Path
pid,old,new=sys.argv[1:]
args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip("\0").split("\0")
assert len(args)>=3 and args[1].startswith(old+"/")
assert Path(args[1]).name in ("app.py","oi_expansion_runner.py")
assert all(x and not any(c.isspace() or c in '"\\;%$' for c in x) for x in args)
args[1]=str(Path(new)/Path(args[1]).name)
(Path(new)/"execstart.txt").write_text(" ".join(args))
PY
 "$PY" -m compileall -q "$target"
 # The exchange guard includes real DEMO account, orders and native stop
 # evidence. Never restart an open or unresolved exchange position.
 systemctl --user stop "$unit"
 if [[ "$kind" == exchange ]];then
    if ! check_flat "$asset";then systemctl --user start "$unit";echo "PUBLIC_SKIP $unit changed_while_stopping";return;fi
 else
    if ! paper_flat "$db" "$kind";then systemctl --user start "$unit";echo "PUBLIC_SKIP $unit changed_while_stopping";return;fi
 fi
 local started;started="$(date +%s)"
 cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$target
ExecStart=
ExecStart=$(cat "$target/execstart.txt")
Environment=DELTA_RESILIENT_PUBLIC_FEED=1
EOF
 chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
 systemctl --user daemon-reload;systemctl --user reset-failed "$unit"
 local ok=false
 if systemctl --user start "$unit";then
    for n in $(seq 1 50);do
       if systemctl --user is-active --quiet "$unit";then
           if [[ "$kind" == exchange ]];then
               if check_heartbeat "$asset" >/dev/null 2>&1 && "$PY" - "$db" "$started" <<'PY'
import sys,json,sqlite3
with sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True) as c:
    assert json.loads(c.execute("select value from kv where key='heartbeat'").fetchone()[0])["now"]>=float(sys.argv[2])
PY
               then ok=true;break;fi
           elif paper_health "$db" "$kind" "$started" 2>/dev/null;then ok=true;break;fi
       fi
       sleep 2
    done
 fi
 if [[ "$ok" != true ]];then
    # Never stop an exchange bot that may have opened since restart.
    if [[ "$kind" == exchange ]];then echo "PUBLIC_EXCHANGE_INSPECTION_REQUIRED $unit";return 7;fi
    systemctl --user stop "$unit";rm -f "$drop";systemctl --user daemon-reload
    systemctl --user start "$unit";echo "PUBLIC_ROLLBACK $unit";return 5
 fi
 echo "PUBLIC_MIGRATION_VERIFIED $unit"
}
if [[ "${DELTA_OI_ONLY:-0}" != 1 ]];then
for asset in BTC ETH;do migrate ema "$asset" "delta-algo-demo@${asset}_futures_paper15m.service" "$ROOT/shared/state/demo/${asset}_futures_paper15m/bot.sqlite3";done
fi
migrate oi BTC delta-algo-demo-BTC-OI-EXPANSION-R6-FROZEN.service "$ROOT/shared/state/demo/BTC-OI-EXPANSION-R6-FROZEN/version_c.sqlite3"
# Only public REST reads are switched; private API and Demo mark feed remain original.
if [[ "${DELTA_OI_ONLY:-0}" != 1 ]];then
for asset in BTC ETH;do migrate exchange "$asset" "delta-algo-demo@${asset}_futures.service" "$ROOT/shared/state/demo/${asset}_futures_exchange/bot.sqlite3";done
fi
curl -fsS http://127.0.0.1:8772/health | "$PY" -c 'import json,sys;d=json.load(sys.stdin);print("PUBLIC_ROLLOUT_OBSERVER",d["risk"])'
echo "PUBLIC_ROLLOUT_FINISHED"
