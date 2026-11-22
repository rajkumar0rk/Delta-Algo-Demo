#!/usr/bin/env bash
# Recover BTC 1H Demo ONLY from a verified filled emergency close.
# Does not change positions, orders, trading strategy, other services, or safety thresholds.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
SERVICE="delta-algo-demo@BTC_futures.service"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.btc_1h_recover_rejected_stop_edit.lock"
flock -n 9 || { echo "BTC_RECOVERY_BLOCKED=another_attempt_running"; exit 3; }
[[ -L "$ROOT/current" && -x "$APP/.venv/bin/python" ]] || {
  echo "BTC_RECOVERY_BLOCKED=unexpected_app_install"; exit 3;
}
[[ "$(git hash-object "$APP/bot.py")" == "a6b8c68ed22e93e76af19a9df35d38919c987e8a" ]] || {
  echo "BTC_RECOVERY_BLOCKED=bot_code_mismatch"; exit 4;
}
if systemctl --user is-active --quiet "$SERVICE"; then
  echo "BTC_ALREADY_RUNNING_NO_CHANGES"; exit 0
fi
others=(ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h)
for name in "${others[@]}"; do
  echo "BEFORE $name $(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
done
echo "BEFORE dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"

verify_btc_flat() {
  PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys,time,math
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1]); phase=sys.argv[2]
shared=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/BTC_futures.env")
def need(ok,why):
    if not ok:raise SystemExit("BTC_RECOVERY_BLOCKED="+why)
need(shared.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","non_demo_environment")
need(lane.get("ASSET")=="BTC" and lane.get("MARKET")=="futures","wrong_lane")
need(str(lane.get("TRADING_ENABLED")).lower()=="true" and
     str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false","not_order_writing_demo")
need(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","wrong_strategy")
need(lane.get("STATE_DIR")==str(root/"shared/state/demo/BTC_futures_exchange"),"wrong_journal")
dbpath=root/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{dbpath}?mode=ro",uri=True,timeout=10) as db:
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    expected="could_not_confirm_pre_liquidation_stop_edit" if phase=="before" else None
    need(get("halted")==expected,"halt_reason_changed")
    need(get("strategy_profile")=="ema20_st_1h_100_50","journal_profile_changed")
    need(not any(get(k) for k in ("active","pending","exit_pending")),"unsettled_position_or_exit")
    unresolved=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    need(unresolved==0,"unresolved_order_intents")
    events=db.execute("SELECT kind,data_json FROM events ORDER BY id DESC LIMIT 15").fetchall()
    kinds=[k for k,_ in events]
    need("position_flat_detected" in kinds and "emergency_close_sent" in kinds,
         "cannot_confirm_normal_emergency_close_sequence")
    who=get("strategy_exchange_account_id")
need(bool(who),"missing_journal_account")
need(bool(shared.get("DELTA_DEMO_API_KEY") and shared.get("DELTA_DEMO_API_SECRET")),"missing_demo_credentials")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
    key=shared["DELTA_DEMO_API_KEY"],secret=shared["DELTA_DEMO_API_SECRET"]))
actual=api.account_identity()
need(str(actual.get("user_id"))==str(who),"account_changed")
need(actual.get("margin_mode")=="portfolio","margin_mode_changed")
product=api.product("BTCUSD")
pid=int(product["id"])
position=position_size(api.position(pid))
orders=result_list(api.open_orders(pid))
need(position==0 and not orders,"btc_exchange_not_flat")
t=api.ticker("BTCUSD")
mark=float(t.get("mark_price") or 0)
stamp=float(t.get("timestamp") or 0)
if stamp>1e14:stamp/=1e6
elif stamp>1e11:stamp/=1e3
age=time.time()-stamp
need(math.isfinite(mark) and mark>0 and -8<=age<=12,"market_ticker_not_fresh")
print(f"BTC_RECOVERY_CHECK phase={phase} position={position} orders={len(orders)} "
      f"unresolved={unresolved} ticker_age={age:.1f}s",flush=True)
PY
}
verify_btc_flat before
# Explicit reset of one known halt using the same two env files as the service.
"$APP/.venv/bin/python" - "$ROOT" "$APP/app.py" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]); env=os.environ.copy()
for p in (root/"shared/.env",root/"shared/lane-env/BTC_futures.env"):
    env.update({k:v for k,v in dotenv_values(p).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
 "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],env=env,check=True)
PY
verify_btc_flat after
systemctl --user reset-failed "$SERVICE"
systemctl --user start "$SERVICE"
sleep 9
systemctl --user is-active --quiet "$SERVICE" || { echo "BTC_RECOVERY_FAILED=service_not_active"; exit 7; }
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
    print(f"BTC_RECOVERY_POSTSTART age={age:.1f} halted={halted!r} active={bool(get('active'))}",flush=True)
    if halted or age>=25:raise SystemExit("BTC_RECOVERY_FAILED=unhealthy_after_start")
PY
for name in "${others[@]}"; do
  echo "AFTER $name $(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
done
echo "AFTER dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
echo "BTC_RECOVERY_SUCCESS=restarted_after_verified_flat"
echo "EXCHANGE_ORDERS_MODIFIED_BY_RECOVERY_SCRIPT=no"
