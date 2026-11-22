#!/usr/bin/env bash
# One-time guarded BTC 1H Demo restart after transient stale public ticker.
# Does not modify or cancel any order, change bot code, or restart other services.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
SVC="delta-algo-demo@BTC_futures.service"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.btc_1h_stale_ticker_recovery.lock"
flock -n 9 || { echo "BTC_RECOVERY_BLOCKED=another_attempt_running"; exit 3; }
[[ -x "$APP/.venv/bin/python" && -L "$ROOT/current" ]] || { echo "BTC_RECOVERY_BLOCKED=unexpected_install"; exit 3; }
[[ "$(git hash-object "$APP/bot.py")" == "a6b8c68ed22e93e76af19a9df35d38919c987e8a" ]] || {
  echo "BTC_RECOVERY_BLOCKED=running_source_mismatch"; exit 4;
}
if systemctl --user is-active --quiet "$SVC"; then
  echo "BTC_ALREADY_ACTIVE"; exit 0
fi
others=(ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h)
for name in "${others[@]}"; do
  echo "BEFORE $name $(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
done
echo "BEFORE dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
check() {
  PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys,time,math
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1]);phase=sys.argv[2]
env=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/BTC_futures.env")
def need(cond,reason):
    if not cond:raise SystemExit("BTC_RECOVERY_BLOCKED="+reason)
need(env.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","not_demo")
need(lane.get("ASSET")=="BTC" and lane.get("MARKET")=="futures","wrong_lane")
need(lane.get("TRADING_ENABLED")=="true" and lane.get("FUTURES_PAPER_ENABLED")=="false","wrong_mode")
need(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","wrong_strategy")
need(lane.get("STATE_DIR")==str(root/"shared/state/demo/BTC_futures_exchange"),"wrong_journal_path")
dbp=root/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{dbp}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    halt=get("halted")
    expected="poll/reconciliation failure; check exchange and restart after inspection" if phase=="before" else None
    need(halt==expected,"unexpected_halt")
    need(get("strategy_profile")=="ema20_st_1h_100_50","journal_profile_mismatch")
    active=get("active")
    need(isinstance(active,dict) and active.get("strategy_profile")=="ema20_st_1h_100_50",
         "no_matching_active_bot_position")
    need(not get("pending") and not get("exit_pending"),"unresolved_entry_or_exit")
    unknown=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    need(unknown==0,"unresolved_order_intents")
    saved_account=get("strategy_exchange_account_id")
need(bool(saved_account),"account_identity_not_saved")
need(bool(env.get("DELTA_DEMO_API_KEY") and env.get("DELTA_DEMO_API_SECRET")),"credentials_missing")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
                          key=env["DELTA_DEMO_API_KEY"],secret=env["DELTA_DEMO_API_SECRET"]))
identity=api.account_identity()
need(str(identity["user_id"])==str(saved_account),"account_changed")
need(identity.get("margin_mode")=="portfolio","margin_mode_changed")
product=api.product("BTCUSD")
pid=int(product["id"])
qty=position_size(api.position(pid))
need(qty==int(active["size"]) and qty!=0,"exchange_position_not_owned_by_journal")
orders=result_list(api.open_orders(pid))
need(len(orders)==1,"expected_single_protective_stop")
order=orders[0]
need(order.get("reduce_only") is True,"stop_not_reduce_only")
need(order.get("stop_order_type")=="stop_loss_order","wrong_stop_type")
need(order.get("stop_trigger_method")=="mark_price","wrong_stop_trigger")
need(order.get("side")==("sell" if qty>0 else "buy"),"wrong_stop_side")
need(int(float(order.get("size",0)))>=abs(qty),"insufficient_stop_size")
need(active.get("stop_id") is not None and int(order["id"])==int(active["stop_id"]),"stop_not_bot_owned")
tick=float(product["tick_size"])
need(math.isfinite(tick) and tick>0,"invalid_tick_size")
stop=float(active["stop"])
need(abs(float(order.get("stop_price") or 0)-stop)<=tick/2+1e-8,"stop_price_changed")
ticker=api.ticker("BTCUSD")
mark=float(ticker.get("mark_price") or 0)
stamp=float(ticker.get("timestamp") or 0)
if stamp>1e14:stamp/=1e6
elif stamp>1e11:stamp/=1e3
age=time.time()-stamp
need(mark>0 and stamp>0 and -8<=age<=12,"market_ticker_still_stale")
need(mark>stop if qty>0 else mark<stop,"mark_already_crossed_native_stop")
print(f"BTC_OWNERSHIP_VERIFIED phase={phase} position={qty} native_stops={len(orders)} mark={mark} stop={stop} ticker_age={age:.1f} unresolved={unknown}",flush=True)
PY
}
check before
"$APP/.venv/bin/python" - "$ROOT" "$APP/app.py" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]);env=os.environ.copy()
for p in (root/"shared/.env",root/"shared/lane-env/BTC_futures.env"):
    env.update({k:v for k,v in dotenv_values(p).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
 "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],env=env,check=True)
PY
check after
systemctl --user reset-failed "$SVC"
systemctl --user start "$SVC"
sleep 9
systemctl --user is-active --quiet "$SVC" || { echo "BTC_RECOVERY_FAILED=service_not_active"; exit 7; }
"$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sqlite3,time,sys
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat")
    age=time.time()-hb.get("now",0) if isinstance(hb,dict) else 9999
    halted=get("halted")
    print(f"BTC_AFTER_START heartbeat_age={age:.1f} halted={halted!r} bot_active={bool(get('active'))}",flush=True)
    if halted or age>25:raise SystemExit("BTC_RECOVERY_FAILED=unhealthy_heartbeat")
PY
for name in "${others[@]}"; do
  echo "AFTER $name $(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
done
echo "AFTER dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
echo "BTC_STALE_TICKER_RECOVERY=SUCCESS"
echo "EXCHANGE_ORDERS_MODIFIED_BY_RECOVERY_SCRIPT=no"
