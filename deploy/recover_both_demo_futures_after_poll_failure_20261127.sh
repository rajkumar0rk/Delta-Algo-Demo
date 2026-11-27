#!/usr/bin/env bash
# Guarded recovery of ONLY the two Delta Demo 1H order-writing futures bots.
# Requires both products FLAT, zero open orders, known halt reasons, no unresolved
# intents, matching account/profile, fresh market ticker. No order writes here;
# the existing bot may begin Demo trading after each verified service start.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/shared/operations-v4/4ac69f8bfb3f4279b2f4307b05f822d2ec680b93/vps-btc-ema-st"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.recover_both_1h_poll_failure.lock"
flock -n 9 || { echo "RECOVERY_BLOCKED=another_attempt_running"; exit 3; }
[[ -L "$ROOT/current" && -x "$APP/.venv/bin/python" ]] || { echo "RECOVERY_BLOCKED=app_path_unexpected"; exit 3; }
[[ "$(git hash-object "$APP/bot.py")" == "0986f61a7532e141edb7449e661f76f7b5ef6a8f" ]] || {
  echo "RECOVERY_BLOCKED=bot_version_not_verified"; exit 3;
}
for asset in BTC ETH; do
  unit="delta-algo-demo@${asset}_futures.service"
  systemctl --user show "$unit" -p ExecStart --value | grep -Fq "$APP/app.py" || { echo "RECOVERY_BLOCKED=unexpected_runtime_$asset"; exit 3; }
done
echo "RECOVERY_AT_UTC $(date -u +%FT%TZ)"
for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "SERVICE_BEFORE $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done

preflight() {
  PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" "$1" "${2:-all}" <<'PY'
import json,sqlite3,sys,time,math
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
from public_market import PublicMarket,validate_underlying
root=Path(sys.argv[1]);phase=sys.argv[2];scope=sys.argv[3]
base=dotenv_values(root/"shared/.env")
def require(cond,reason):
    if not cond:raise SystemExit("RECOVERY_BLOCKED="+reason)
require(base.get("MODE","demo")=="demo","wrong_base_mode")
require(bool(base.get("DELTA_DEMO_API_KEY") and base.get("DELTA_DEMO_API_SECRET")),
        "demo_credentials_unavailable")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
    key=base["DELTA_DEMO_API_KEY"],secret=base["DELTA_DEMO_API_SECRET"]))
identity=api.account_identity()
require(identity.get("margin_mode")=="portfolio","margin_mode_changed")
for asset in (("BTC","ETH") if scope=="all" else (scope,)):
    lane=dotenv_values(root/"shared/lane-env"/f"{asset}_futures.env")
    require(lane.get("MODE","demo")=="demo","lane_not_demo_"+asset)
    require(lane.get("ASSET")==asset and lane.get("MARKET")=="futures","wrong_lane_"+asset)
    require(str(lane.get("TRADING_ENABLED")).lower()=="true"
            and str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false",
            "unexpected_execution_mode_"+asset)
    require(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50",
            "profile_changed_"+asset)
    dbp=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
    require(lane.get("STATE_DIR")==str(dbp.parent),"state_dir_mismatch_"+asset)
    with sqlite3.connect(f"file:{dbp}?mode=ro",uri=True,timeout=8) as db:
        db.execute("PRAGMA query_only=ON")
        def get(k):
            row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
            return json.loads(row[0]) if row else None
        halted=get("halted")
        if phase=="before":
            require(halted=="poll/reconciliation failure; check exchange and restart after inspection",
                    "unexpected_halt_reason_"+asset)
        else:
            # During staged recovery, one lane has been cleared, the other
            # may still have its original known poll failure.
            require(halted in (None,"poll/reconciliation failure; check exchange and restart after inspection"),
                    "unexpected_halt_reason_"+asset)
        require(get("strategy_profile")=="ema20_st_1h_100_50",
                "journal_profile_mismatch_"+asset)
        require(not get("active") and not get("pending") and not get("exit_pending"),
                "journal_has_unresolved_position_"+asset)
        unknown=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
        require(unknown==0,"unresolved_intents_"+asset)
        account=get("strategy_exchange_account_id")
        require(bool(account) and str(account)==str(identity["user_id"]),
                "account_identity_mismatch_"+asset)
        last_error=db.execute("SELECT data_json FROM events WHERE kind='tick_failed' ORDER BY id DESC LIMIT 1").fetchone()
        if last_error:
            try:
                event=json.loads(last_error[0]); msg=str(event.get("error","")).lower()
                cat=event.get("category")
                if isinstance(cat,str) and cat.isascii() and cat.replace("_","").isalnum():print("LAST_TICK_CATEGORY",asset,cat,flush=True)
                categories=[
                    ("market_data_stale",("stale","staleness","aged","outdated")),
                    ("network_or_timeout",("timeout","timed out","connection","transport","dns","unreachable")),
                    ("exchange_http_error",("http 4","http 5","api rejected","rate limit")),
                    ("unexpected_payload",("malformed","keyerror","not found","none")),
                ]
                error_category=next((label for label,parts in categories if any(p in msg for p in parts)),"other")
                print("LAST_TICK_ERROR_CATEGORY",asset,error_category,flush=True)
            except (ValueError,TypeError,AttributeError):pass
    product=api.product(asset+"USD")
    pid=int(product["id"])
    require(product.get("symbol")==asset+"USD","wrong_exchange_product_"+asset)
    current=position_size(api.position(pid))
    orders=result_list(api.open_orders(pid))
    require(current==0 and len(orders)==0,"exchange_exposure_or_open_orders_"+asset)
    validate_underlying(PublicMarket().ticker(asset+"USD"),asset+"USD",15)
    tick=api.ticker(asset+"USD")
    mark=float(tick.get("mark_price") or 0)
    stamp=float(tick.get("timestamp") or 0)
    if stamp>1e14:stamp/=1e6
    elif stamp>1e11:stamp/=1e3
    age=time.time()-stamp
    require(math.isfinite(mark) and mark>0 and -8<=age<=12,
            "market_data_not_fresh_"+asset)
    print(f"RECOVERY_PREFLIGHT_OK phase={phase} asset={asset} position=0 orders=0 "
          f"unresolved=0 ticker_age_s={age:.1f}",flush=True)
PY
}

# Both must pass first, then recheck the untouched account after each halt reset.
preflight before
for ASSET in BTC ETH; do
  SERVICE="delta-algo-demo@${ASSET}_futures.service"
  if systemctl --user is-active --quiet "$SERVICE"; then
    echo "RECOVERY_BLOCKED=unexpected_running_${ASSET}"; exit 4;
  fi
  # Account and exchange must still be flat, even if another actor traded.
  preflight during "$ASSET"
  "$APP/.venv/bin/python" - "$ROOT" "$APP/app.py" "$ASSET" <<'PY'
import os,subprocess,sys,sqlite3,time
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]);asset=sys.argv[3]
env=os.environ.copy()
for p in (root/"shared/.env",root/"shared/lane-env"/f"{asset}_futures.env"):
    env.update({k:v for k,v in dotenv_values(p).items() if v is not None})
p=root/"shared/state/demo"/f"{asset}_futures_exchange"/"bot.sqlite3"
backup=root/"shared"/f"pre_recovery_20261127_{asset}_{time.time_ns()}.sqlite3"
with sqlite3.connect(p,timeout=8) as src, sqlite3.connect(backup) as dst:src.backup(dst)
backup.chmod(0o600)
print("RECOVERY_JOURNAL_BACKUP",asset,flush=True)
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
 "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],env=env,check=True)
PY
  systemctl --user reset-failed "$SERVICE"
  systemctl --user start "$SERVICE"
  sleep 9
  systemctl --user is-active --quiet "$SERVICE" || {
    echo "RECOVERY_FAILED=${ASSET}_service_not_active"; exit 5;
  }
  "$APP/.venv/bin/python" - "$ROOT" "$ASSET" <<'PY'
import json,sqlite3,time,sys
from pathlib import Path
root=Path(sys.argv[1]);asset=sys.argv[2]
p=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat")
    age=time.time()-hb.get("now",0) if isinstance(hb,dict) else 1e6
    halted=get("halted")
    print(f"RECOVERY_POSTSTART {asset} heartbeat_age_s={age:.1f} halted={halted!r}",flush=True)
    if halted or age>=25:raise SystemExit("RECOVERY_FAILED="+asset+"_unhealthy_state")
PY
  echo "RECOVERY_SERVICE_STARTED=${ASSET}_futures"
done
for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "SERVICE_AFTER $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done
echo "BOTH_DEMO_1H_RECOVERY=SUCCESS"
echo "OTHER_BOTS_TOUCHED=none"
echo "EXCHANGE_ORDERS_CHANGED_BY_RECOVERY_SCRIPT=no"
