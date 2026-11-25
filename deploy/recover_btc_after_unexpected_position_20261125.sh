#!/usr/bin/env bash
# BTC Futures 1H Demo ONLY: guarded recovery from unexpected external position.
# The bot deliberately refused to assume ownership of another actor's BTC lot.
# No exchange mutation is performed by this script. Never touch ETH's live position.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
SVC="delta-algo-demo@BTC_futures.service"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
test -x "$PY" || { echo "BTC_RECOVERY_BLOCKED=venv_not_found"; exit 3; }
exec 9>"$ROOT/shared/.recover_btc_unexpected_position.lock"
flock -n 9 || { echo "BTC_RECOVERY_BLOCKED=parallel_recovery"; exit 3; }
if systemctl --user is-active --quiet "$SVC"; then
  echo "BTC_RECOVERY_BLOCKED=BTC_already_running";exit 3
fi
# Read the exact staged runtime from systemd; the historical current release
# intentionally does NOT include the newer hybrid public-market module.
unit="$(systemctl --user show "$SVC" -p ExecStart --value)"
stage_app="$(printf '%s' "$unit" | grep -oE '/[^ ;]+/shared/operations-v4/[0-9a-f]{40}/vps-btc-ema-st/app[.]py' | head -n 1 || true)"
[[ -n "$stage_app" ]] || {
  echo "BTC_RECOVERY_BLOCKED=unexpected_installed_runtime";exit 3;
}
APP="${stage_app%/app.py}"
[[ "$APP" == "$ROOT"/shared/operations-v4/*/vps-btc-ema-st ]] || {
  echo "BTC_RECOVERY_BLOCKED=runtime_path_mismatch";exit 3;
}
test -f "$APP/public_market.py" && test -f "$APP/delta.py" && test -L "$APP/state" || {
  echo "BTC_RECOVERY_BLOCKED=staged_hybrid_runtime_incomplete";exit 3;
}
echo "BTC_RUNTIME=verified_versioned_operations_v4"
echo "BTC_RECOVERY_UTC $(date -u +%FT%TZ)"
for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "SERVICE_BEFORE $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done
# Snapshot the other seven bot PIDs (ETH may have an open protected position).
declare -A BEFORE
for lane in ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  BEFORE["$lane"]="$(systemctl --user show "delta-algo-demo@$lane.service" -p MainPID --value)"
  [[ "${BEFORE[$lane]}" =~ ^[1-9][0-9]*$ ]] || {
    echo "BTC_RECOVERY_BLOCKED=other_service_inactive_$lane";exit 3;
  }
done

check_flat() {
  local phase="$1"
  PYTHONPATH="$APP" "$PY" - "$ROOT" "$phase" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
from public_market import PublicMarket,validate_underlying

root=Path(sys.argv[1]);phase=sys.argv[2]
conf=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/BTC_futures.env")
def require(cond,code):
    if not cond:raise SystemExit("BTC_RECOVERY_BLOCKED="+phase+"_"+code)

require(conf.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","not_demo")
require(lane.get("ASSET")=="BTC" and lane.get("MARKET")=="futures","wrong_lane")
require(str(lane.get("TRADING_ENABLED")).lower()=="true"
        and str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false","not_demo_order_lane")
require(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","wrong_strategy")
journal=root/"shared/state/demo/BTC_futures_exchange"
require(lane.get("STATE_DIR")==str(journal),"journal_path_changed")
with sqlite3.connect(f"file:{journal/'bot.sqlite3'}?mode=ro",uri=True,timeout=8) as db:
    db.execute("PRAGMA query_only=ON")
    def get(key):
        row=db.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
        return json.loads(row[0]) if row else None
    halted=get("halted")
    expected=("Unexpected position; bot will not take ownership" if phase!="after_reset" else None)
    require(halted==expected,"unexpected_halt_reason")
    require(get("strategy_profile")=="ema20_st_1h_100_50","journal_strategy_mismatch")
    require(not any(get(k) for k in ("active","pending","exit_pending")),"bot_position_or_order_pending")
    require(db.execute(
        "SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'"
    ).fetchone()[0]==0,"unknown_order_intents")
    bound=get("strategy_exchange_account_id")
    require(bool(bound),"account_binding_missing")
    if phase!="after_reset":
        last=db.execute("SELECT kind,data_json FROM events WHERE kind='halt' ORDER BY id DESC LIMIT 1").fetchone()
        require(last is not None,"missing_halt_event")
        detail=json.loads(last[1])
        require(detail.get("reason")==expected and int(detail.get("size",0))!=0,
                "unexpected_halt_event")
require(bool(conf.get("DELTA_DEMO_API_KEY") and conf.get("DELTA_DEMO_API_SECRET")),
        "demo_api_credentials_missing")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
                          key=conf["DELTA_DEMO_API_KEY"],
                          secret=conf["DELTA_DEMO_API_SECRET"]))
ident=api.account_identity()
require(ident.get("margin_mode")=="portfolio" and
        str(ident.get("user_id"))==str(bound),"account_identity_or_margin_changed")
p=api.product("BTCUSD")
require(p.get("symbol")=="BTCUSD" and p.get("contract_type")=="perpetual_futures",
        "unexpected_demo_product")
pid=int(p["id"])
require(position_size(api.position(pid))==0,"exchange_btc_not_flat")
orders=result_list(api.open_orders(pid))
require(len(orders)==0,"exchange_btc_open_orders")
# A fresh authoritative Demo mark is needed for stop/order safety. The signal
# source is the production PUBLIC feed, which carries NO authenticated requests.
demo_ticker=api.ticker("BTCUSD")
live_ticker=PublicMarket().ticker("BTCUSD")
validate_underlying(demo_ticker,"BTCUSD",15)
validate_underlying(live_ticker,"BTCUSD",15)
print(f"BTC_RECOVERY_PREFLIGHT_OK phase={phase} BTC=flat orders=0 unknown_intents=0 demo_ticker=fresh public_signal=fresh",flush=True)
PY
}
check_flat initial
# Re-check immediately before touching persistent halt state. Never reset if
# a manual/other BTC position reappears; NEVER reset another user's orders.
check_flat before_reset
# Only known reason is cleared. No journal position/entry/stop is rewritten.
"$PY" - "$ROOT" "$APP/app.py" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1])
env=os.environ.copy()
for path in (root/"shared/.env",root/"shared/lane-env/BTC_futures.env"):
    env.update({k:v for k,v in dotenv_values(path).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
               "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],
               check=True,env=env)
PY
check_flat after_reset
# The currently installed V4 unit is reused exactly; no deploy or service
# overrides, and no forced close/cancel/order scripts.
systemctl --user reset-failed "$SVC"
systemctl --user start "$SVC"
sleep 11
systemctl --user is-active --quiet "$SVC" || {
  echo "BTC_RECOVERY_POSTSTART=service_not_running";exit 5;
}
"$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    heartbeat=get("heartbeat") or {}
    age=time.time()-float(heartbeat.get("now") or 0)
    halted=get("halted")
    source=heartbeat.get("market_data_source")
    print("BTC_RECOVERY_POSTSTART heartbeat_age_s=%.1f halted=%s source=%s"%(
        age,bool(halted),source),flush=True)
    if halted or not -8<=age<=25 or source!="india_production_public":
        raise SystemExit("BTC_RECOVERY_FAILED=heartbeat_or_feed_unhealthy")
PY
for lane in ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  after="$(systemctl --user show "delta-algo-demo@$lane.service" -p MainPID --value)"
  echo "OTHER_SERVICE_AFTER $lane active=$(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true) pid_unchanged=$([[ "$after" == "${BEFORE[$lane]}" ]] && echo yes || echo no)"
  [[ "$after" == "${BEFORE[$lane]}" ]] || { echo "BTC_RECOVERY_WARNING=other_process_changed_$lane";exit 6; }
done
echo "BTC_ONLY_RECOVERY_SUCCESS=YES"
echo "ETH_AND_SIX_PAPER_BOTS_TOUCHED=NONE"
echo "EXCHANGE_ORDER_MUTATIONS_BY_RECOVERY_SCRIPT=NONE"
