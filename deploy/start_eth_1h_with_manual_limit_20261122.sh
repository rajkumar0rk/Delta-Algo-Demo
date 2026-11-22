#!/usr/bin/env bash
# One-time ETH 1H Demo restart with acknowledged foreign manual limit.
# No other services, config files, strategies, positions or orders are modified.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
SVC="delta-algo-demo@ETH_futures.service"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.start_eth_with_manual_order.lock"
flock -n 9 || { echo "ETH_START_BLOCKED=another_recovery_running"; exit 3; }
[[ -x "$APP/.venv/bin/python" && -L "$ROOT/current" ]] || { echo "ETH_START_BLOCKED=unexpected_app"; exit 3; }
[[ "$(git hash-object "$APP/bot.py")" == "a6b8c68ed22e93e76af19a9df35d38919c987e8a" ]] || {
  echo "ETH_START_BLOCKED=missing_verified_exit_patch"; exit 4;
}
if systemctl --user is-active --quiet "$SVC"; then
  echo "ETH_SERVICE_ALREADY_ACTIVE"; exit 0
fi
other=(BTC_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h)
for name in "${other[@]}"; do
  echo "BEFORE $name $(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
done
echo "BEFORE dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
check() {
  PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1]); phase=sys.argv[2]
env=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/ETH_futures.env")
def need(cond,why):
    if not cond:raise SystemExit("ETH_START_BLOCKED="+why)
need(env.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","not_demo")
need(lane.get("ASSET")=="ETH" and lane.get("MARKET")=="futures","wrong_lane")
need(lane.get("TRADING_ENABLED")=="true" and lane.get("FUTURES_PAPER_ENABLED")=="false","wrong_execution")
need(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","wrong_strategy")
need(lane.get("STATE_DIR")==str(root/"shared/state/demo/ETH_futures_exchange"),"wrong_journal")
dbpath=root/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{dbpath}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    halted=get("halted")
    known_reasons=("Unexpected position; bot will not take ownership",
                   "Exchange not flat/clean at new entry candle")
    need(halted in known_reasons if phase=="before" else halted is None,
         "unexpected_halt_reason")
    need(get("strategy_profile")=="ema20_st_1h_100_50","journal_profile_mismatch")
    need(not any(get(k) for k in ("active","pending","exit_pending")),"journal_position_or_exit_pending")
    unresolved=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    need(unresolved==0,"unknown_order_intents")
    saved_account=get("strategy_exchange_account_id")
need(bool(saved_account),"missing_saved_account_id")
need(bool(env.get("DELTA_DEMO_API_KEY") and env.get("DELTA_DEMO_API_SECRET")),"missing_credentials")
api=Delta(SimpleNamespace(
    base_url="https://cdn-ind.testnet.deltaex.org",
    key=env["DELTA_DEMO_API_KEY"],secret=env["DELTA_DEMO_API_SECRET"]))
ident=api.account_identity()
need(str(ident["user_id"])==str(saved_account),"different_exchange_account")
need(ident.get("margin_mode")=="portfolio","margin_mode_changed")
product=api.product("ETHUSD")
pid=int(product["id"])
pos=position_size(api.position(pid))
orders=result_list(api.open_orders(pid))
need(pos==0,"manual_eth_position_open")
need(len(orders)<=1,"multiple_eth_orders")
if halted=="Exchange not flat/clean at new entry candle":
    need(len(orders)==0,"manual_order_still_present")
if orders:
    o=orders[0]
    need(o.get("side")=="buy","unexpected_order_side")
    need(o.get("order_type")=="limit_order","unexpected_order_type")
    need(int(float(o.get("size",0)))==10,"unexpected_order_size")
    need(abs(float(o.get("limit_price",0))-1670)<0.00001,"unexpected_order_price")
    need(o.get("reduce_only") is not True,"unexpected_reduce_only")
    need(not o.get("client_order_id"),"order_has_nonmanual_client_id")
print(f"ETH_PRECHECK phase={phase} position={pos} manual_open_limit_orders={len(orders)} unresolved={unresolved}",flush=True)
PY
}
check before
# This resets only the known stale ETH halt; no order writes.
"$APP/.venv/bin/python" - "$ROOT" "$APP/app.py" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]); env=os.environ.copy()
for p in (root/"shared/.env",root/"shared/lane-env/ETH_futures.env"):
    env.update({k:v for k,v in dotenv_values(p).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
 "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],env=env,check=True)
PY
check after
systemctl --user reset-failed "$SVC"
systemctl --user start "$SVC"
sleep 9
systemctl --user is-active --quiet "$SVC" || { echo "ETH_START_FAILED=service_not_active"; exit 6; }
"$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    heartbeat=get("heartbeat")
    age=(time.time()-heartbeat.get("now",0)) if isinstance(heartbeat,dict) else 99999
    halted=get("halted")
    print(f"ETH_POST_START heartbeat_age={age:.1f} halted={halted!r} active={bool(get('active'))}",flush=True)
    if age>25 or halted:raise SystemExit("ETH_START_FAILED=stale_or_halted")
PY
for name in "${other[@]}"; do
  echo "AFTER $name $(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
done
echo "AFTER dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
echo "ETH_SERVICE_RESTARTED=SUCCESS"
echo "MANUAL_ORDER_UNTOUCHED=yes"
echo "SAFETY_BEHAVIOR=bot_will_halt_if_manual_order_fills_or_conflicting_signal_occurs"
