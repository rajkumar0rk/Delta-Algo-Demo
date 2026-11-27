#!/usr/bin/env bash
# Controlled BTC and ETH Demo 1H ONLY runtime upgrade for V4 journal assurance and transient read recovery.
# No restart with open position, native stop, order or unresolved intent.
# Trading is still Demo only. Never touch six paper bots or shared current.
set -Eeuo pipefail
umask 077
SHA="${1:?expected commit sha}"
[[ "$SHA" =~ ^[a-f0-9]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/operations-v4/$SHA/vps-btc-ema-st"
PY="$CURRENT/.venv/bin/python"
OLD_SHA="62c75e91e7670bbe4a8a3e3b0601926dc368ef27"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -L "$ROOT/current" && -x "$PY" && -f "$STAGE/bot.py" &&
   -f "$STAGE/wallet_audit.py" && -L "$STAGE/state" && -L "$STAGE/.env" ]] || {
  echo "V4_UPGRADE_BLOCKED=unverified_candidate";exit 3; }
exec 9>"$ROOT/shared/.operations_v4_demo_upgrade.lock"
flock -n 9 || { echo "V4_UPGRADE_BLOCKED=another_upgrade_running";exit 3; }
base_current="$(readlink -f "$ROOT/current")"
echo "V4_UPGRADE_AT_UTC=$(date -u +%FT%TZ)"
echo "V4_UPGRADE_CANDIDATE=$SHA"

check_flat() {
  PYTHONPATH="$CURRENT" "$PY" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys
from pathlib import Path
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
from types import SimpleNamespace
root=Path(sys.argv[1]); asset=sys.argv[2]
settings=dotenv_values(root/"shared/.env")
cfg=dotenv_values(root/"shared/lane-env"/f"{asset}_futures.env")
def ok(cond,why):
    if not cond:raise SystemExit("V4_FLAT_BLOCKED="+asset+"_"+why)
ok(settings.get("MODE","demo")=="demo" and cfg.get("MODE")=="demo","not_demo")
ok(cfg.get("ASSET")==asset and cfg.get("MARKET")=="futures","wrong_market")
ok(str(cfg.get("TRADING_ENABLED")).lower()=="true"
   and str(cfg.get("FUTURES_PAPER_ENABLED")).lower()=="false","not_order_lane")
ok(cfg.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","profile_changed")
p=root/"shared/state/demo"/f"{asset}_futures_exchange"
ok(cfg.get("STATE_DIR")==str(p),"unexpected_state_path")
with sqlite3.connect(f"file:{p/'bot.sqlite3'}?mode=ro",uri=True,timeout=6) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    ok(not get("halted"),"already_halted")
    ok(get("strategy_profile")=="ema20_st_1h_100_50","journal_profile_changed")
    ok(not any(get(k) for k in ("active","pending","exit_pending")),
       "open_journal_position_or_intent")
    ok(db.execute(
       "SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'"
       ).fetchone()[0]==0,"unresolved_order_intents")
    bound=get("strategy_exchange_account_id")
ok(bool(bound),"missing_account_binding")
ok(bool(settings.get("DELTA_DEMO_API_KEY") and settings.get("DELTA_DEMO_API_SECRET")),
   "missing_demo_credentials")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
        key=settings["DELTA_DEMO_API_KEY"],secret=settings["DELTA_DEMO_API_SECRET"]))
ident=api.account_identity()
ok(ident.get("margin_mode")=="portfolio" and str(ident.get("user_id"))==str(bound),
   "wrong_margin_or_account")
product=api.product(asset+"USD")
ok(product.get("symbol")==asset+"USD","wrong_demo_product")
pid=int(product["id"])
ok(position_size(api.position(pid))==0,"nonzero_exchange_position")
ok(len(result_list(api.open_orders(pid)))==0,"exchange_orders_present")
print("V4_EXCHANGE_FLAT_CONFIRMED",asset,"position=0 orders=0 intents=0",flush=True)
PY
}

check_heartbeat(){
  "$PY" - "$ROOT" "$1" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
root=Path(sys.argv[1]);asset=sys.argv[2]
p=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=6) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat") or {}
    age=time.time()-float(hb.get("now") or 0)
    status=hb.get("market_data_source")
    halted=get("halted")
    transport=hb.get("execution_transport")
    print("EXECUTION_RUNTIME_HEARTBEAT",asset,"transport="+str(transport),"entries_paused="+str(hb.get("entries_paused")),flush=True)
    print("V4_POSTSTART",asset,f"heartbeat_age_s={age:.1f}",
          f"source={status}",f"halted={bool(halted)}",flush=True)
    wallet=get("wallet_sync_status") or {}
    count=db.execute("SELECT COUNT(*) FROM wallet_transactions").fetchone()[0]
    print("V4_WALLET_POSTSTART",asset,
          "schema="+str(get("wallet_last_attempt_schema")),
          "status="+str(wallet.get("status")),
          "transactions="+str(count),flush=True)
    if age>25 or age < -8 or halted or status!="india_production_public" or transport!="websocket":
        raise SystemExit("V4_POSTSTART_NOT_HEALTHY_"+asset)
PY
}

# Snapshot all OTHER services' PIDs to establish unchanged scope.
all_lanes=(BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m
           BTC_options ETH_options BTC_options_1h ETH_options_1h)
declare -A before
activated=0
for lane in "${all_lanes[@]}";do
  unit="delta-algo-demo@$lane.service"
  before["$lane"]="$(systemctl --user show "$unit" -p MainPID --value)"
  echo "V4_UNIT_BEFORE $lane ${before[$lane]}"
done

for asset in BTC ETH;do
  lane="${asset}_futures"; unit="delta-algo-demo@$lane.service"
  drop="$HOME/.config/systemd/user/delta-algo-demo@$lane.service.d/80-hybrid-public.conf"
  if ! systemctl --user is-active --quiet "$unit";then
    echo "V4_SKIPPED $lane not_active";continue
  fi
  if [[ ! -f "$drop" ]];then
    echo "V4_SKIPPED $lane previous_runtime_unexpected";continue
  fi
  # Permit an upgrade from the original guarded runtime OR a verified V4
  # release directory. Never restart a flatness-unverified lane.
  if ! grep -Fq "native-stop-fix/$OLD_SHA/" "$drop";then
    prior_dir="$(sed -n 's/^WorkingDirectory=//p' "$drop")"
    case "$prior_dir" in
      "$ROOT"/shared/operations-v4/*/vps-btc-ema-st) ;;
      *) echo "V4_SKIPPED $lane previous_runtime_unexpected";continue;;
    esac
    prior_sha="${prior_dir#"$ROOT/shared/operations-v4/"}"
    prior_sha="${prior_sha%/vps-btc-ema-st}"
    if [[ ! "$prior_sha" =~ ^[a-f0-9]{40}$ ||
          ! -f "$prior_dir/bot.py" || ! -L "$prior_dir/state" ||
          ! -L "$prior_dir/.env" ]];then
      echo "V4_SKIPPED $lane prior_release_unverified";continue
    fi
    if [[ "$prior_dir" == "$STAGE" ]];then
      if check_heartbeat "$asset";then activated=$((activated+1));fi
      echo "V4_ALREADY_ACTIVATED $lane";continue
    fi
  fi
  if ! check_flat "$asset";then
    echo "V4_SKIPPED $lane not_flat_or_failed_auth";continue
  fi
  systemctl --user stop "$unit"
  # No gap risk: recheck exchange *after* the old bot stopped, before changes.
  if ! check_flat "$asset";then
    echo "V4_OLD_RUNTIME_RESTART $lane exchange_state_changed"
    systemctl --user start "$unit" || true
    continue
  fi
  backup="$ROOT/shared/v4_previous_${asset}_$SHA.conf"
  cp "$drop" "$backup"
  cat > "$drop.tmp" <<EOF
[Service]
WorkingDirectory=$STAGE
ExecStart=
ExecStart=$PY $STAGE/app.py run
EOF
  chmod 644 "$drop.tmp"
  mv -f "$drop.tmp" "$drop"
  systemctl --user daemon-reload
  systemctl --user reset-failed "$unit"
  if systemctl --user start "$unit";then
    sleep 16
    if systemctl --user is-active --quiet "$unit" && check_heartbeat "$asset";then
      echo "V4_BOT_ACTIVATED $lane"
      activated=$((activated+1))
      continue
    fi
  fi
  # A bot may have placed a valid Demo order right after starting; do not
  # blindly roll back or submit a close. Leave safe state for inspection.
  echo "V4_POSTSTART_REQUIRES_MANUAL_INSPECTION=$lane"
  exit 7
done

for lane in "${all_lanes[@]}";do
  unit="delta-algo-demo@$lane.service"
  after="$(systemctl --user show "$unit" -p MainPID --value)"
  echo "V4_UNIT_AFTER $lane $after"
  case "$lane" in
    BTC_futures|ETH_futures) : ;;
    *) [[ "$after" == "${before[$lane]}" ]] || {
       echo "V4_OTHER_BOT_PID_CHANGED=$lane";exit 8; };;
  esac
done
[[ "$(readlink -f "$ROOT/current")" == "$base_current" ]] || {
 echo "V4_CURRENT_RELEASE_CHANGED_UNEXPECTEDLY";exit 9; }
echo "EXECUTION_RUNTIME_ACTIVATED_COUNT=$activated"
[[ "$activated" == 2 ]] || { echo "EXECUTION_RUNTIME_ROLLOUT_INCOMPLETE";exit 10; }
echo "V4_BOT_ROLLOUT_FINISHED=YES"
echo "V4_DIRECT_ORDER_CHANGES=NONE"
echo "V4_SIX_PAPER_PROCESSES_UNCHANGED=YES"
echo "V4_CURRENT_SYMLINK_UNCHANGED=YES"
