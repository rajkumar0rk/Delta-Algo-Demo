#!/usr/bin/env bash
# One-time BTC 1H only recovery after a filled emergency close.
# Switch to verified PRODUCTION PUBLIC data + DEMO private execution runtime.
# Reject unknown exposure; no order placement/cancellation from this script.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
SHA="01bdd7fc630c1ffb67ec976b7ff7197c8645aacb"
STAGE="$ROOT/shared/hybrid-public-feed/$SHA/vps-btc-ema-st"
PY="$CURRENT/.venv/bin/python"
SVC="delta-algo-demo@BTC_futures.service"
DROP="$HOME/.config/systemd/user/delta-algo-demo@BTC_futures.service.d/80-hybrid-public.conf"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.recover_btc_hybrid_feed.lock"
flock -n 9 || { echo "BTC_HYBRID_BLOCKED=concurrent_attempt"; exit 3; }
[[ -x "$PY" && -f "$STAGE/public_market.py" && -L "$STAGE/.env" && -L "$STAGE/state" ]] || {
  echo "BTC_HYBRID_BLOCKED=stage_not_validated"; exit 3;
}
[[ "$(git hash-object "$CURRENT/bot.py")" == "a6b8c68ed22e93e76af19a9df35d38919c987e8a" ]] || {
  echo "BTC_HYBRID_BLOCKED=unexpected_old_source"; exit 3;
}
[[ ! -e "$DROP" ]] || { echo "BTC_HYBRID_BLOCKED=override_already_exists"; exit 3; }
systemctl --user is-active --quiet "$SVC" && {
  echo "BTC_HYBRID_BLOCKED=service_already_active"; exit 3;
}
echo "BTC_HYBRID_AT_UTC $(date -u +%FT%TZ)"
for lane in ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "OTHER_BEFORE $lane $(systemctl --user show "delta-algo-demo@$lane.service" --value -p MainPID)"
done

preflight() {
  local phase="$1"
  PYTHONPATH="$CURRENT" "$PY" - "$ROOT" "$phase" <<'PY'
import json,sqlite3,sys,math,time
from pathlib import Path
from dotenv import dotenv_values
from types import SimpleNamespace
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1]);phase=sys.argv[2]
env=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/BTC_futures.env")
def need(ok,why):
    if not ok:raise SystemExit("BTC_HYBRID_BLOCKED="+why)
need(env.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","not_demo")
need(lane.get("ASSET")=="BTC" and lane.get("MARKET")=="futures","wrong_lane")
need(str(lane.get("TRADING_ENABLED")).lower()=="true" and
     str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false","wrong_execution_mode")
need(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","strategy_changed")
need(lane.get("STATE_DIR")==str(root/"shared/state/demo/BTC_futures_exchange"),
     "journal_path_changed")
p=root/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=7) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    expected="could_not_confirm_pre_liquidation_stop_edit" if phase=="before" else None
    need(get("halted")==expected,"unexpected_halt")
    need(get("strategy_profile")=="ema20_st_1h_100_50","journal_strategy_changed")
    need(not any(get(k) for k in ("active","pending","exit_pending")),
         "unsettled_journal")
    unresolved=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    need(unresolved==0,"unknown_intents")
    events=db.execute("SELECT kind,data_json FROM events ORDER BY id DESC LIMIT 20").fetchall()
    kinds=[k for k,_ in events]
    need("position_flat_detected" in kinds and "emergency_close_sent" in kinds,
         "emergency_close_sequence_unverified")
    close_index=kinds.index("position_flat_detected")
    emergency_index=kinds.index("emergency_close_sent")
    need(close_index<emergency_index,"flat_not_confirmed_after_emergency")
    reason=json.loads(events[emergency_index][1]).get("reason")
    need(reason=="could_not_confirm_pre_liquidation_stop_edit",
         "not_expected_emergency")
    account=get("strategy_exchange_account_id")
need(bool(account),"no_previous_account_binding")
need(bool(env.get("DELTA_DEMO_API_KEY") and env.get("DELTA_DEMO_API_SECRET")),
     "credentials_unavailable")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
 key=env["DELTA_DEMO_API_KEY"],secret=env["DELTA_DEMO_API_SECRET"]))
ident=api.account_identity()
need(ident.get("margin_mode")=="portfolio" and str(ident["user_id"])==str(account),
     "account_or_margin_changed")
product=api.product("BTCUSD")
pid=int(product["id"])
need(position_size(api.position(pid))==0,"btc_exchange_position_not_flat")
orders=result_list(api.open_orders(pid))
need(len(orders)==0,"btc_open_orders")
ticker=api.ticker("BTCUSD")
mark=float(ticker.get("mark_price") or 0)
stamp=float(ticker.get("timestamp") or 0)
if stamp>1e14:stamp/=1e6
elif stamp>1e11:stamp/=1e3
age=time.time()-stamp
need(math.isfinite(mark) and mark>0 and -8<=age<=12,
     "demo_native_stop_mark_not_fresh")
print(f"BTC_HYBRID_PREFLIGHT phase={phase} pos=0 orders=0 unresolved=0 demo_mark_age_s={age:.1f}",flush=True)
PY
}
preflight before

# Verify production market quality without authentication before resuming Demo.
PYTHONPATH="$STAGE" "$PY" - <<'PY'
from public_market import PublicMarket,validate_underlying,validate_futures_quote
client=PublicMarket()
ticker=client.ticker("BTCUSD")
validate_underlying(ticker,"BTCUSD",15)
validate_futures_quote(ticker,"BTCUSD",15,max_spread_pct=.30)
print("BTC_HYBRID_PRODUCTION_FEED_VALIDATED=yes")
PY

# With bot stopped and exchange proven flat, reset ONLY the known persisted halt.
"$PY" - "$ROOT" "$CURRENT/app.py" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]);env=os.environ.copy()
for file in (root/"shared/.env",root/"shared/lane-env/BTC_futures.env"):
    env.update({k:v for k,v in dotenv_values(file).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
               "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],
               env=env,check=True)
PY
preflight after

mkdir -p "$(dirname "$DROP")"
cat > "$DROP.tmp" <<EOF
[Service]
WorkingDirectory=$STAGE
ExecStart=
ExecStart=$PY $STAGE/app.py run
EOF
chmod 644 "$DROP.tmp"
mv -f "$DROP.tmp" "$DROP"
systemctl --user daemon-reload
systemctl --user reset-failed "$SVC"
# Bot can resume DEMO orders ONLY after the authenticated flat preflight.
systemctl --user start "$SVC"
sleep 10
systemctl --user is-active --quiet "$SVC" || {
  echo "BTC_HYBRID_POSTSTART=service_not_active_requires_inspection"; exit 7;
}
"$PY" - "$ROOT" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=7) as db:
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    hb=get("heartbeat") or {}
    age=time.time()-float(hb.get("now") or 0)
    status=hb.get("market_data_source")
    halted=get("halted")
    print(f"BTC_HYBRID_POSTSTART age={age:.1f} source={status} halted={halted!r}",flush=True)
    if age>=25 or age < -8 or halted or status!="india_production_public":
        raise SystemExit("BTC_HYBRID_POSTSTART=unhealthy_requires_inspection")
PY
for lane in ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "OTHER_AFTER $lane $(systemctl --user show "delta-algo-demo@$lane.service" --value -p MainPID)"
done
echo "BTC_HYBRID_RECOVERY_SUCCESS=YES"
echo "EXCHANGE_ORDERS_CHANGED_BY_DEPLOYER=NO"
echo "CURRENT_RELEASE_SYMLINK_CHANGED=NO"
