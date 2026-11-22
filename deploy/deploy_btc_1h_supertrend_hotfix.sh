#!/usr/bin/env bash
# One-time, BTC-only hotfix. Does not change current symlink or restart any other service.
# Requires: previously verified BTC flat, no open BTC orders, no unresolved intents.
set -Eeuo pipefail
umask 077
SHA="$1"
EXPECTED_NEW_BLOB="$2"
[[ "$SHA" =~ ^[0-9a-f]{40}$ && "$EXPECTED_NEW_BLOB" =~ ^[0-9a-f]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
TARGET="$APP/bot.py"
STAGE="$ROOT/shared/btc-1h-hotfix/$SHA"
BACKUPS="$ROOT/shared/btc-1h-hotfix/backups"
OLD_BLOB="5cb274c40ed81ddc4c97f5df501e03a3c9e64b0c"
PY="$APP/.venv/bin/python"
SERVICE="delta-algo-demo@BTC_futures.service"
mkdir -p "$BACKUPS"
exec 9>"$ROOT/shared/.btc_1h_hotfix.lock"
flock -n 9 || { echo "BTC_HOTFIX_BLOCKED=another_deployment_running"; exit 3; }
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -L "$ROOT/current" && -f "$TARGET" && -x "$PY" ]] || { echo "BTC_HOTFIX_BLOCKED=unexpected_app_layout"; exit 3; }
[[ -f "$STAGE/bot.py" && -f "$STAGE/test_hourly_strategy_profile.py" ]] || {
  echo "BTC_HOTFIX_BLOCKED=staged_source_or_tests_missing"; exit 3;
}
if systemctl --user is-active --quiet "$SERVICE"; then
  echo "BTC_HOTFIX_BLOCKED=btc_service_already_running"; exit 4
fi
# No changes to other strategy processes. Capture their states for the final report.
other_services=(ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h)
for name in "${other_services[@]}"; do
  state="$(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
  echo "OTHER_BEFORE $name $state"
done
echo "DASHBOARD_BEFORE $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
blob_hash() {
  python3 - "$1" <<'PY'
import hashlib,sys
from pathlib import Path
data=Path(sys.argv[1]).read_bytes()
print(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest())
PY
}
[[ "$(blob_hash "$TARGET")" == "$OLD_BLOB" ]] || {
  echo "BTC_HOTFIX_BLOCKED=unexpected_running_bot_source"; exit 4;
}
[[ "$(blob_hash "$STAGE/bot.py")" == "$EXPECTED_NEW_BLOB" ]] || {
  echo "BTC_HOTFIX_BLOCKED=staged_source_hash_mismatch"; exit 4;
}
# Strictly read-only state and exchange checks; do not expose credentials.
btc_preflight() {
  PYTHONPATH="$APP" "$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1])
shared=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/BTC_futures.env")
def require(cond,msg):
    if not cond:raise SystemExit("BTC_PREFLIGHT_BLOCKED="+msg)
require(shared.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","non_demo_config")
require(lane.get("ASSET")=="BTC" and lane.get("MARKET")=="futures","wrong_lane")
require(lane.get("TRADING_ENABLED")=="true" and lane.get("FUTURES_PAPER_ENABLED")=="false","wrong_execution_mode")
require(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","wrong_strategy")
require(lane.get("STATE_DIR")==str(root/"shared/state/demo/BTC_futures_exchange"),"wrong_state_path")
dbpath=root/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{dbpath}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    require(get("halted")=="opposite_supertrend_flip","unexpected_halt_reason")
    require(not any(get(k) for k in ("active","pending","exit_pending")),"busy_exchange_journal")
    require(get("strategy_profile")=="ema20_st_1h_100_50","journal_strategy_mismatch")
    unknown=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    require(unknown==0,"unknown_order_intents")
    saved_account=get("strategy_exchange_account_id")
key=shared.get("DELTA_DEMO_API_KEY")
secret=shared.get("DELTA_DEMO_API_SECRET")
require(bool(key and secret),"missing_demo_credentials")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key=key,secret=secret))
account=api.account_identity()
require(account.get("margin_mode")=="portfolio","wrong_margin_mode")
require(saved_account is not None and str(account["user_id"])==str(saved_account),"different_exchange_account")
product=api.product("BTCUSD")
pid=int(product["id"])
qty=position_size(api.position(pid))
orders=result_list(api.open_orders(pid))
print(f"BTC_EXCHANGE_CHECK position={qty} open_orders={len(orders)} unresolved={unknown}",flush=True)
require(qty==0 and len(orders)==0,"btc_exchange_not_flat")
print("BTC_PREFLIGHT_OK",flush=True)
PY
}
btc_preflight
# Compile and exercise the corrected module before touching the active release.
"$PY" -m py_compile "$STAGE/bot.py"
BACKUP="$BACKUPS/bot.py.$SHA.$(date -u +%Y%m%dT%H%M%SZ)"
PATCHED=false
START_ATTEMPTED=false
on_exit() {
  code=$?
  trap - EXIT
  if [[ "$code" != 0 && "$PATCHED" == true && "$START_ATTEMPTED" == false ]]; then
    echo "BTC_HOTFIX_ROLLBACK=restoring_source_before_any_service_start"
    cp -p "$BACKUP" "$TARGET.rollback"
    mv -f "$TARGET.rollback" "$TARGET"
  fi
  exit "$code"
}
trap on_exit EXIT
cp -p "$TARGET" "$BACKUP"
install -m 644 "$STAGE/bot.py" "$TARGET.hotfix"
mv -f "$TARGET.hotfix" "$TARGET"
PATCHED=true
[[ "$(blob_hash "$TARGET")" == "$EXPECTED_NEW_BLOB" ]] || {
  echo "BTC_HOTFIX_FAILED=installed_source_hash_mismatch"; exit 5;
}
# Run the full new regression module against the code actually installed on the VPS.
PYTHONPATH="$APP" "$PY" -m pytest -q "$STAGE/test_hourly_strategy_profile.py"
# Revalidate exchange immediately before clearing persisted halt.
btc_preflight
[[ "$(systemctl --user is-active "$SERVICE" 2>/dev/null || true)" != "active" ]] || exit 6
# Ensure reset-halt uses the EXACT same environment/journal as the service.
"$PY" - "$ROOT" "$APP/app.py" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1])
env=os.environ.copy()
for path in (root/"shared/.env",root/"shared/lane-env/BTC_futures.env"):
    env.update({k:v for k,v in dotenv_values(path).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
 "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],env=env,check=True)
PY
# From this point, the bot may place DEMO orders. Never automatically roll back.
START_ATTEMPTED=true
systemctl --user reset-failed "$SERVICE" || true
systemctl --user start "$SERVICE"
sleep 9
systemctl --user is-active --quiet "$SERVICE" || {
  echo "BTC_HOTFIX_FAILED=service_not_active_after_start"; exit 7;
}
"$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    hb=get("heartbeat")
    halted=get("halted")
    age=time.time()-hb["now"] if isinstance(hb,dict) else 9999
    print(f"BTC_AFTER_START heartbeat_age_s={age:.1f} halted={halted!r} active_position={bool(get('active'))}",flush=True)
    if halted or age>=25:raise SystemExit("BTC_HOTFIX_FAILED=unhealthy_journal")
PY
for name in "${other_services[@]}"; do
  state="$(systemctl --user is-active "delta-algo-demo@$name.service" 2>/dev/null || true)"
  echo "OTHER_AFTER $name $state"
done
echo "DASHBOARD_AFTER $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
echo "BTC_HOTFIX_DEPLOYED=$SHA"
echo "BTC_BOT_SOURCE_BLOB=$EXPECTED_NEW_BLOB"
echo "CURRENT_RELEASE_SYMLINK_UNCHANGED=yes"
echo "OTHER_BOT_RESTARTS=none"
