#!/usr/bin/env bash
# ETH Futures 1H ONLY: resume after a VERIFIED normal Supertrend close.
# Never edits other service units, any exchange orders, or the shared release pointer.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
SERVICE="delta-algo-demo@ETH_futures.service"
EXPECTED_BOT_BLOB="a6b8c68ed22e93e76af19a9df35d38919c987e8a"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.recover_eth_1h_normal_exit.lock"
flock -n 9 || { echo "RECOVERY_BLOCKED=another_eth_recovery_running"; exit 3; }
[[ -L "$ROOT/current" && -x "$APP/.venv/bin/python" ]] || {
  echo "RECOVERY_BLOCKED=unexpected_install_layout"; exit 3;
}
if systemctl --user is-active --quiet "$SERVICE"; then
  echo "RECOVERY_BLOCKED=eth_service_already_active"; exit 3
fi
actual_hash="$(git hash-object "$APP/bot.py")"
if [[ "$actual_hash" != "$EXPECTED_BOT_BLOB" ]]; then
  echo "RECOVERY_BLOCKED=normal_exit_source_fix_not_installed"; exit 4
fi
others=(BTC_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h)
for lane in "${others[@]}"; do
  echo "BEFORE $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done
echo "BEFORE dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"

# Read-only journal+live-exchange checks; deliberately do not log credentials.
check_eth() {
  "$APP/.venv/bin/python" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
root=Path(sys.argv[1])
expect_halt=(sys.argv[2]=="halted")
base=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/ETH_futures.env")
def require(ok,why):
    if not ok:raise SystemExit("ETH_RECOVERY_BLOCKED="+why)
require(base.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","not_demo")
require(lane.get("ASSET")=="ETH" and lane.get("MARKET")=="futures","wrong_lane")
require(str(lane.get("TRADING_ENABLED")).lower()=="true" and str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false","wrong_trade_mode")
require(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","wrong_strategy_profile")
require(lane.get("STATE_DIR")==str(root/"shared/state/demo/ETH_futures_exchange"),"wrong_state_dir")
dbpath=root/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{dbpath}?mode=ro",uri=True,timeout=10) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    halted=get("halted")
    print("ETH_JOURNAL_HALT_REASON",repr(halted))
    require(halted==("opposite_supertrend_flip" if expect_halt else None),"unexpected_halt_reason")
    busy=[name for name in ("active","pending","exit_pending") if get(name)]
    require(not busy,"unsettled_journal_"+",".join(busy))
    require(get("strategy_profile")=="ema20_st_1h_100_50","wrong_journal_profile")
    unknown=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    require(unknown==0,"unresolved_order_intents")
    account_saved=get("strategy_exchange_account_id")
require(bool(account_saved),"missing_saved_account_identity")
key=base.get("DELTA_DEMO_API_KEY")
secret=base.get("DELTA_DEMO_API_SECRET")
require(bool(key and secret),"demo_credentials_not_available")
from delta import Delta
from bot import position_size,result_list
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key=key,secret=secret))
who=api.account_identity()
require(str(who["user_id"])==str(account_saved),"account_identity_mismatch")
require(who.get("margin_mode")=="portfolio","wrong_margin_mode")
prod=api.product("ETHUSD")
pid=int(prod["id"])
position=position_size(api.position(pid))
orders=result_list(api.open_orders(pid))
print(f"ETH_EXCHANGE position={position} open_orders={len(orders)} unknown_intents={unknown}")
require(position==0 and not orders,"eth_exposure_or_open_orders")
print("ETH_RECOVERY_PREFLIGHT_OK")
PY
}
check_eth halted
# Reloads the exact persistent ETH lane config, not default/legacy state.
"$APP/.venv/bin/python" - "$ROOT" "$APP/app.py" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1])
env=os.environ.copy()
for path in (root/"shared/.env",root/"shared/lane-env/ETH_futures.env"):
    env.update({k:v for k,v in dotenv_values(path).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
 "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],env=env,check=True)
PY
check_eth cleared
systemctl --user reset-failed "$SERVICE"
# A new bot can issue Demo orders after this point. No automatic rollback/restart loop.
systemctl --user start "$SERVICE"
sleep 9
systemctl --user is-active --quiet "$SERVICE" || {
  echo "ETH_RECOVERY_FAILED=service_not_running"; exit 7;
}
"$APP/.venv/bin/python" - "$ROOT" <<'PY'
import sqlite3,json,time,sys
from pathlib import Path
path=Path(sys.argv[1])/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=8) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat")
    halt=get("halted")
    age=time.time()-hb.get("now",0) if isinstance(hb,dict) else 99999
    print(f"ETH_POSTSTART heartbeat_age_s={age:.1f} halted={halt!r} active_journal_position={bool(get('active'))}",flush=True)
    if halt or age>=25:raise SystemExit("ETH_RECOVERY_FAILED=unhealthy_state")
PY
for lane in "${others[@]}"; do
  echo "AFTER $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done
echo "AFTER dashboard $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
echo "ETH_NORMAL_EXIT_RECOVERY=SUCCESS"
echo "OTHER_SERVICES_TOUCHED=none"
