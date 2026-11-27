#!/usr/bin/env bash
# Recover only the specific misclassified ATR halt. Never submit orders.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/operations-v4/$SHA/vps-btc-ema-st"
PY="$CURRENT/.venv/bin/python"
UNIT=delta-algo-demo@ETH_futures.service
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.operations_v4_demo_upgrade.lock"
flock -n 9
[[ -x "$PY" && -f "$STAGE/bot.py" && -L "$STAGE/state" && -L "$STAGE/.env" ]]
if systemctl --user is-active --quiet "$UNIT"; then
 echo "RECOVERY_BLOCKED service already active";exit 3
fi
drop="$HOME/.config/systemd/user/$UNIT.d/80-hybrid-public.conf"
[[ -f "$drop" && ! -L "$drop" ]]
grep -Fq "$ROOT/shared/operations-v4/" "$drop"
lanes=(delta-algo-demo@BTC_futures.service delta-algo-demo@BTC_futures_paper15m.service delta-algo-demo@ETH_futures_paper15m.service delta-algo-demo-rsi14-version-c.service delta-algo-demo-dashboard.service)
declare -A before
for lane in "${lanes[@]}"; do before[$lane]="$(systemctl --user show "$lane" -p MainPID --value)";done
systemctl --user stop "$UNIT"
cd "$STAGE"
"$PY" - "$ROOT" "$SHA" <<'PY'
import json,sqlite3,sys,time,fcntl
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
from signals import stop_crossed
root=Path(sys.argv[1]);sha=sys.argv[2]
env=dotenv_values(root/"shared/.env");lane=dotenv_values(root/"shared/lane-env/ETH_futures.env")
p=root/"shared/state/demo/ETH_futures_exchange"
assert lane["MODE"]=="demo" and lane["ASSET"]=="ETH" and lane["MARKET"]=="futures"
assert lane["TRADING_ENABLED"].lower()=="true" and lane["FUTURES_PAPER_ENABLED"].lower()=="false"
assert lane["STATE_DIR"]==str(p) and lane["FUTURES_STRATEGY_PROFILE"]=="ema20_st_1h_100_50"
# Respect lane-specific credentials if present, consistent with runtime config.
env.update(lane)
with open(p/"runner.lock","a") as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with sqlite3.connect(p/"bot.sqlite3",timeout=5) as db:
        def get(k):
            row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
            return json.loads(row[0]) if row else None
        active=get("active");ex=get("exit_pending");halt=get("halted")
        assert halt=="pre_liquidation_emergency_close" and active and ex
        assert ex["reason"]==halt and active.get("preliq_stop") is None
        assert get("strategy_profile")=="ema20_st_1h_100_50" and not get("pending")
        assert get("liquidation_risk")["source"]=="DISABLED_SHARED_PORTFOLIO_EXPOSURE"
        assert stop_crossed(active["side"],get("execution_ticker")["mark"],active["strategy_atr_stop"])
        assert db.execute("SELECT count(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]==0
        cid,status,payload,created=db.execute("SELECT client_id,status,payload_json,created_at FROM intents WHERE action='reduce_only_close' ORDER BY created_at DESC LIMIT 1").fetchone()
        payload=json.loads(payload)
        side="sell" if active["size"]>0 else "buy"
        assert status=="exchange_confirmed" and abs(created-ex["time"])<30
        assert payload["reduce_only"] is True and payload["side"]==side and int(payload["size"])==abs(active["size"])
        ack=None
        for (raw,) in db.execute("SELECT data_json FROM events WHERE kind='order_ack' ORDER BY id DESC"):
            event=json.loads(raw)
            if event.get("client_id")==cid and event.get("action")=="reduce_only_close":
                ack=event.get("order_id");break
        assert ack is not None,"No exact exchange order acknowledgement"
        api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key=env["DELTA_DEMO_API_KEY"],secret=env["DELTA_DEMO_API_SECRET"]))
        identity=api.account_identity()
        assert str(identity["user_id"])==str(get("strategy_exchange_account_id")) and identity["margin_mode"]=="portfolio"
        product=api.product("ETHUSD");pid=int(product["id"])
        assert product["symbol"]=="ETHUSD" and int(payload["product_id"])==pid
        def flat():
            assert position_size(api.position(pid))==0,"ETH position still open"
            assert not result_list(api.open_orders(pid)),"ETH open order present"
        flat()
        # The client-ID lookup may expire after closure. Match authenticated fills
        # to the exact persisted acknowledgement, not a guessed recent trade.
        rows=[];cursor=None;seen=set()
        for _ in range(40):
            page=api.fills_page(pid,int((ex["time"]-120)*1e6),cursor)
            chunk=page.get("result");assert isinstance(chunk,list)
            rows.extend(chunk)
            after=(page.get("meta") or {}).get("after")
            if not after or not chunk:break
            assert after not in seen;seen.add(after);cursor=after
        else:raise RuntimeError("fill history pagination incomplete")
        matched={str(row["id"]):row for row in rows if str(row.get("order_id"))==str(ack)}
        fills=list(matched.values())
        print("ETH_CLOSE_FILL_EVIDENCE",json.dumps([ {k:r.get(k) for k in ("order_id","size","price","side","fill_type","created_at")} for r in fills]),flush=True)
        assert fills and sum(float(r["size"]) for r in fills)==abs(active["size"]),"Exact closing fill quantity not verified"
        assert all(int(r["product_id"])==pid and r["side"]==side and r.get("fill_type")!="liquidation" and float(r["price"])>0 for r in fills)
        flat()
        backup=p/("backup-before-atr-recovery-"+sha+".sqlite3")
        with sqlite3.connect(backup) as dest:db.backup(dest)
        # Atomic stale-state cleanup, retaining all original intents/events.
        # Re-import exact close fills if absent; audit will deduplicate later.
        with db:
            for r in fills:
                meta=r.get("meta_data") or {}
                db.execute("""INSERT OR IGNORE INTO exchange_fills(fill_id,created_at,side,size,price,commission,liquidation_charge,fill_type,raw_json) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (str(r["id"]),str(r["created_at"]),r["side"],float(r["size"]),float(r["price"]),float(r.get("commission") or 0),float(meta.get("liquidation_fee_in_settling_asset") or 0),str(r.get("fill_type") or ""),json.dumps(r)))
            for k,v in {"active":None,"exit_pending":None,"native_stop_verification":None,"halted":None,
                        "closed_today":int(get("closed_today") or 0)+1,"fills_last_poll":0}.items():
                db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,json.dumps(v)))
            db.execute("INSERT INTO events(level,kind,data_json) VALUES(?,?,?)",("WARN","verified_atr_halt_recovery",json.dumps({"prior_halt":halt,"active":active,"exit_pending":ex,"close_order_id":ack,"fill_count":len(fills),"position_size":0,"open_orders":0,"release":sha})))
        print("ETH_RECOVERY_VERIFIED_FLAT_AND_RECONCILED",flush=True)
PY
cp -p "$drop" "$ROOT/shared/eth_atr_previous_$SHA.conf"
cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$STAGE
ExecStart=
ExecStart=$PY $STAGE/app.py run
EOF
chmod 644 "$drop.tmp";mv "$drop.tmp" "$drop"
systemctl --user daemon-reload
systemctl --user reset-failed "$UNIT"
systemctl --user start "$UNIT"
healthy=false
for attempt in $(seq 1 20);do
 if systemctl --user is-active --quiet "$UNIT" && "$PY" - "$ROOT" <<'PY'
import sqlite3,json,time,sys
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat") or {};age=time.time()-float(hb.get("now",0))
    if get("halted") or not 0<=age<=12 or hb.get("execution_transport")!="websocket" or hb.get("market_data_status")!="healthy" or hb.get("entries_paused") is not False:raise SystemExit(1)
    print("ETH_RUNTIME_HEALTHY",json.dumps({"age_s":round(age,3),"halted":get("halted"),"entries_paused":hb["entries_paused"],"transport":hb["execution_transport"]}))
PY
 then healthy=true;break;fi
 sleep 3
done
for lane in "${lanes[@]}";do
 [[ "$(systemctl --user show "$lane" -p MainPID --value)" == "${before[$lane]}" ]]
 echo "UNCHANGED_SERVICE $lane"
done
[[ "$healthy" == true ]] || { echo "ETH_POSTSTART_NOT_VERIFIED";exit 7; }
echo "ETH_ACTIVATED_WITH_ATR_FIX=YES"
echo "RECOVERY_DIRECT_ORDER_WRITES=NONE"
