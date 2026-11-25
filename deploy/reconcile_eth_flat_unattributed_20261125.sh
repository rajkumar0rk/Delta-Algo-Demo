#!/usr/bin/env bash
# One-time ETH Demo only: reconcile an ambiguous close to an independently
# verified FLAT exchange position. The closing order's client ID is missing,
# so attribution remains UNKNOWN; it is NEVER called bot-executed.
# This script performs NO exchange order mutations and never touches BTC.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
SVC="delta-algo-demo@ETH_futures.service"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -x "$PY" ]] || { echo "ETH_RECOVERY_BLOCKED=python_missing";exit 3; }
exec 9>"$ROOT/shared/.eth_unattributed_flat_recovery.lock"
flock -n 9 || { echo "ETH_RECOVERY_BLOCKED=another_recovery";exit 3; }
systemctl --user is-active --quiet "$SVC" && {
  echo "ETH_RECOVERY_BLOCKED=service_already_active";exit 3;
}
unit="$(systemctl --user show "$SVC" -p ExecStart --value)"
APP="$(printf '%s' "$unit" | grep -oE '/[^ ;]+/shared/operations-v4/[0-9a-f]{40}/vps-btc-ema-st/app[.]py' | head -n1 || true)"
[[ -n "$APP" ]] || { echo "ETH_RECOVERY_BLOCKED=unexpected_runtime";exit 3; }
APP="${APP%/app.py}"
[[ "$APP" == "$ROOT"/shared/operations-v4/*/vps-btc-ema-st &&
   -f "$APP/delta.py" && -f "$APP/public_market.py" && -L "$APP/state" ]] || {
  echo "ETH_RECOVERY_BLOCKED=staged_source_invalid";exit 3;
}
echo "ETH_RECOVERY_AT_UTC $(date -u +%FT%TZ)"
echo "ETH_RUNTIME=verified_V4"
declare -A BEFORE
for lane in BTC_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h;do
  name="delta-algo-demo@$lane.service"
  BEFORE["$lane"]="$(systemctl --user show "$name" -p MainPID --value)"
  [[ "${BEFORE[$lane]}" =~ ^[1-9][0-9]*$ ]] || {
    echo "ETH_RECOVERY_BLOCKED=other_service_inactive_$lane";exit 3;
  }
done

# All exchange checks, historical matching and journal transaction run in ONE
# Python process. Exchange history alone cannot prove a bot-only exit.
PYTHONPATH="$APP" "$PY" - "$ROOT" "$APP" <<'PY'
import json,sqlite3,sys,time,math,hashlib
from pathlib import Path
from datetime import datetime,timezone
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from public_market import PublicMarket,validate_underlying
from bot import position_size,result_list

root=Path(sys.argv[1]);app=Path(sys.argv[2])
dbpath=root/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
conf=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/ETH_futures.env")
def require(cond,code):
    if not cond:raise SystemExit("ETH_RECOVERY_BLOCKED="+code)
def hash_ref(x):return hashlib.sha256(str(x).encode()).hexdigest()[:10]
require(conf.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","not_demo")
require(lane.get("ASSET")=="ETH" and lane.get("MARKET")=="futures","wrong_lane")
require(lane.get("STATE_DIR")==str(dbpath.parent),"wrong_state_dir")
require(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","wrong_strategy")
require(str(lane.get("TRADING_ENABLED")).lower()=="true" and
        str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false","not_demo_orders")
require(bool(conf.get("DELTA_DEMO_API_KEY") and conf.get("DELTA_DEMO_API_SECRET")),
        "demo_credentials_unavailable")

# First collect immutable facts from stopped lane.
with sqlite3.connect(f"file:{dbpath}?mode=ro",uri=True,timeout=8) as db:
 db.row_factory=sqlite3.Row
 db.execute("PRAGMA query_only=ON")
 def get(k):
    r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
    return json.loads(r[0]) if r else None
 active=get("active");ex=get("exit_pending");halt=get("halted")
 require(halt=="Order result ambiguous; reconcile exchange manually","halt_changed")
 require(isinstance(active,dict) and int(active.get("size") or 0)==-60
         and active.get("side")=="sell","unexpected_active_position")
 require(isinstance(ex,dict) and ex.get("reason")=="protective_stop_disappeared",
         "unexpected_exit_intent")
 require(get("pending") is None,"unexpected_entry_pending")
 require(get("strategy_profile")=="ema20_st_1h_100_50","journal_profile_changed")
 bound=get("strategy_exchange_account_id")
 require(bool(bound),"missing_account_binding")
 intentions=[dict(x) for x in db.execute(
     "SELECT client_id,action,status,created_at,payload_json FROM intents "
     "WHERE status='submitted_or_unknown'")]
 require(len(intentions)==1 and intentions[0]["action"]=="reduce_only_close",
         "unresolved_intent_not_unique_close")
 i=intentions[0]
 payload=json.loads(i["payload_json"])
 require(isinstance(payload,dict) and payload.get("client_order_id")==i["client_id"]
         and payload.get("side")=="buy" and int(payload.get("size",0))==60
         and payload.get("reduce_only") is True and
         payload.get("order_type")=="market_order","unexpected_close_payload")
 require(abs(float(i["created_at"])-float(ex["time"]))<=15,"exit_timing_not_matched")
 events=[dict(x) for x in db.execute(
    "SELECT kind,data_json FROM events ORDER BY id DESC LIMIT 15")]
 known=any(e["kind"]=="halt" and
           json.loads(e["data_json"]).get("reason")==halt for e in events)
 require(known,"missing_matching_halt_event")
 prior_closed=int(get("closed_today") or 0)
 # Preserve original bytes of compared journal states to prevent races.
 baseline={"active":active,"exit_pending":ex,"halted":halt}
print("ETH_JOURNAL_VERIFIED=known_ambiguous_reduce_only_close",flush=True)

api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
     key=conf["DELTA_DEMO_API_KEY"],secret=conf["DELTA_DEMO_API_SECRET"]))
identity=api.account_identity()
require(identity.get("margin_mode")=="portfolio" and
        str(identity.get("user_id"))==str(bound),"wrong_demo_account")
product=api.product("ETHUSD");pid=int(product["id"])
require(product.get("symbol")=="ETHUSD" and
        product.get("contract_type")=="perpetual_futures","wrong_demo_contract")
require(int(payload["product_id"])==pid,"exit_product_not_ETH")

# Read-only order history must prove a 60-contract reduce-only BUY closed
# shortly after this failed intent, even though client id is not recorded.
start=int((float(ex["time"])-3600)*1e6)
history=api.request("GET","/v2/orders/history",params={
  "product_ids":pid,"start_time":start,
  "end_time":int(time.time()*1e6),"page_size":50},auth=True,envelope=True)
rows=history.get("result") if isinstance(history,dict) else None
require(isinstance(rows,list) and len(rows)<=50,"missing_order_history")
require(not (history.get("meta") or {}).get("after"),"order_history_not_exhaustive")
closed=[]
for o in rows:
 if not isinstance(o,dict):continue
 if (o.get("side")=="buy" and int(o.get("size") or 0)==60
     and o.get("unfilled_size") is not None and int(o["unfilled_size"])==0
     and o.get("state")=="closed" and o.get("reduce_only") is True
     and int(o.get("product_id") or 0)==pid):
    closed.append(o)
require(len(closed)==1,"closing_order_not_unique")
order=closed[0]
# A different non-empty client ID would indicate unrelated execution; NEVER
# treat it as a proven bot order or clear an ambiguous intent silently.
require(order.get("client_order_id") in (None,""),
        "closing_order_has_foreign_client_id")
fill_data=api.fills_page(pid,max(0,int((float(ex["time"])-3600)*1e6)))
fills=fill_data.get("result") if isinstance(fill_data,dict) else None
require(isinstance(fills,list),"exchange_fills_unavailable")
buy_fills=[x for x in fills if isinstance(x,dict) and
   str(x.get("order_id"))==str(order["id"]) and x.get("side")=="buy"]
require(buy_fills,"missing_matching_buy_fill")
filled_sum=sum(float(x.get("size") or 0) for x in buy_fills)
require(abs(filled_sum-60)<=0.00001,"exit_fill_size_incomplete")
for f in buy_fills:
 stamp=datetime.fromisoformat(str(f["created_at"]).replace("Z","+00:00")).timestamp()
 require(float(ex["time"])-15<=stamp<=time.time()+2,
         "exit_fill_outside_pending_window")
print("ETH_EXIT_EVIDENCE=exchange_closed_reduce_only_buy_60_with_fill",flush=True)
print("ETH_EXIT_ATTRIBUTION=UNKNOWN_CLIENT_ORDER_ID_MISSING",flush=True)

def verify_flat(phase):
 require(position_size(api.position(pid))==0,phase+"_position_not_flat")
 require(len(result_list(api.open_orders(pid)))==0,phase+"_open_orders")
 # A recent Demo mark is needed before returning to protective-stop service.
 demo=api.ticker("ETHUSD");live=PublicMarket().ticker("ETHUSD")
 validate_underlying(demo,"ETHUSD",15)
 validate_underlying(live,"ETHUSD",15)
 print("ETH_EXCHANGE_PREFLIGHT",phase,
       "flat=yes open_orders=0 demo_mark=fresh production_public=fresh",flush=True)
verify_flat("initial")
time.sleep(1)
verify_flat("before_journal_reconcile")

# Keep a point-in-time SQLite backup before any recovery mutation.
backup=root/"shared"/("eth_ambiguous_exit_pre_recovery_"+str(int(time.time()))+".sqlite3")
with sqlite3.connect(dbpath,timeout=10) as src,sqlite3.connect(backup) as dst:
 src.backup(dst)
backup.chmod(0o600)
print("ETH_JOURNAL_BACKUP_CREATED=YES",flush=True)

with sqlite3.connect(dbpath,timeout=12,isolation_level=None) as db:
 db.execute("PRAGMA busy_timeout=10000")
 db.execute("BEGIN IMMEDIATE")
 def gettxn(k):
    r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
    return json.loads(r[0]) if r else None
 if any(gettxn(k)!=v for k,v in baseline.items()):
    db.execute("ROLLBACK");require(False,"journal_changed_during_recovery")
 statuses=db.execute("SELECT status FROM intents WHERE client_id=?",
    (i["client_id"],)).fetchone()
 if not statuses or statuses[0]!="submitted_or_unknown":
    db.execute("ROLLBACK");require(False,"intent_changed_during_recovery")
 # We are resolving exposure (exchange flat), NOT asserting bot order identity.
 cur=db.execute("UPDATE intents SET status=? WHERE client_id=? AND status=?",
   ("resolved_flat_unattributed",i["client_id"],"submitted_or_unknown"))
 require(cur.rowcount==1,"intent_update_failed")
 for key,value in (("active",None),("exit_pending",None),
                   ("native_stop_verification",None),("halted",None),
                   ("closed_today",prior_closed+1),
                   ("last_unattributed_flat_reconciliation",{
                      "at":time.time(),"symbol":"ETHUSD","contracts":60,
                      "exchange_flat_verified":True,
                      "bot_exit_order_attribution_verified":False,
                      "reason":"client_order_id_missing_from_closed_order"})):
    db.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) "
               "DO UPDATE SET value=excluded.value",
               (key,json.dumps(value,separators=(",",":"))))
 db.execute("INSERT INTO events(level,kind,data_json) VALUES(?,?,?)",
    ("WARN","manual_flat_reconciliation_unattributed",json.dumps({
      "reason":"ambiguous_reduce_only_close",
      "contracts":60,"client_ref":hash_ref(i["client_id"]),
      "exchange_flat":True,"bot_exit_attribution_verified":False})))
 db.execute("COMMIT")
print("ETH_JOURNAL_RECONCILED=flat_no_bot_exit_claim",flush=True)
verify_flat("after_journal_reconcile")
PY

systemctl --user reset-failed "$SVC"
systemctl --user start "$SVC"
sleep 9
systemctl --user is-active --quiet "$SVC" || {
  echo "ETH_RECOVERY_FAILED=service_did_not_start";exit 5;
}
"$PY" - "$ROOT" <<'PY'
import sqlite3,json,time,sys
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=6) as db:
 db.execute("PRAGMA query_only=ON")
 def get(k):
  x=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
  return json.loads(x[0]) if x else None
 hb=get("heartbeat") or {}
 age=time.time()-float(hb.get("now") or 0)
 print("ETH_POSTSTART heartbeat_age_s=%.1f halted=%s feed=%s"%(
   age,bool(get("halted")),hb.get("market_data_source")),flush=True)
 if get("halted") or not -8<=age<=25 or hb.get("market_data_source")!="india_production_public":
  raise SystemExit("ETH_RECOVERY_FAILED=heartbeat_or_halt")
PY
for lane in BTC_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h;do
  now="$(systemctl --user show "delta-algo-demo@$lane.service" -p MainPID --value)"
  [[ "$now" == "${BEFORE[$lane]}" ]] || {
    echo "ETH_RECOVERY_FAILED=other_bot_pid_changed_$lane";exit 6;
  }
done
echo "ETH_ONLY_RECOVERY_SUCCESS=YES"
echo "OTHER_SEVEN_BOT_PROCESSES_UNCHANGED=YES"
echo "EXCHANGE_ORDER_WRITES_BY_RECOVERY_SCRIPT=NONE"
echo "AMBIGUOUS_EXIT_OWNERSHIP_VERIFIED=NO"
