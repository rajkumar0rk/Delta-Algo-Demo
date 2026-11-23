#!/usr/bin/env bash
# One-time per-lane staged activation: live production PUBLIC data, Demo PRIVATE orders.
# Never modifies the shared current release, persistent journals, or exchange orders.
# Demo order-writing lanes migrate ONLY if exchange/journal FLAT before AND after stopping.
set -Eeuo pipefail
umask 077
sha="${1:?expected deployed commit}"
[[ "$sha" =~ ^[a-f0-9]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/hybrid-public-feed/$sha/vps-btc-ema-st"
PY="$CURRENT/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -L "$ROOT/current" && -x "$PY" && -f "$STAGE/public_market.py" && -L "$STAGE/.env" && -L "$STAGE/state" ]] || {
  echo "HYBRID_ACTIVATION_BLOCKED=stage_not_verified"; exit 3;
}
exec 9>"$ROOT/shared/.hybrid_feed_activation.lock"
flock -n 9 || { echo "HYBRID_ACTIVATION_BLOCKED=concurrent_attempt"; exit 3; }
echo "HYBRID_ROLLOUT_AT_UTC $(date -u +%FT%TZ)"
echo "HYBRID_RELEASE_SHA=$sha"
echo "CURRENT_SYMLINK_UNCHANGED=$(readlink -f "$ROOT/current")"
case "$STAGE" in "$ROOT/shared/hybrid-public-feed/"*) :;; *) exit 3;; esac

# No production authenticated API key or trading endpoint is used during rollout.
# Private checks explicitly pin Demo credentials and account identity.
verify_exchange() {
  local asset="$1"
  PYTHONPATH="$CURRENT" "$PY" - "$ROOT" "$asset" <<'PY'
import json,sqlite3,sys
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1]);asset=sys.argv[2]
env=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env"/f"{asset}_futures.env")
def check(condition,reason):
    if not condition:raise SystemExit("HYBRID_DEMO_NOT_FLAT="+asset+"_"+reason)
check(env.get("MODE","demo")=="demo" and lane.get("MODE")=="demo","wrong_mode")
check(lane.get("ASSET")==asset and lane.get("MARKET")=="futures","wrong_lane")
check(str(lane.get("TRADING_ENABLED")).lower()=="true"
      and str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false","wrong_execution_mode")
check(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","profile_changed")
check(lane.get("STATE_DIR")==str(root/"shared/state/demo"/f"{asset}_futures_exchange"),
      "state_dir_changed")
p=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=7) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    check(not get("halted"),"halted")
    check(get("strategy_profile")=="ema20_st_1h_100_50","journal_strategy_changed")
    check(not any(get(k) for k in ("active","pending","exit_pending")),
          "busy_journal")
    unknown=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    check(unknown==0,"unknown_order_intents")
    account=get("strategy_exchange_account_id")
check(bool(account),"missing_journal_account")
check(bool(env.get("DELTA_DEMO_API_KEY") and env.get("DELTA_DEMO_API_SECRET")),
      "missing_demo_auth")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
      key=env["DELTA_DEMO_API_KEY"],secret=env["DELTA_DEMO_API_SECRET"]))
identity=api.account_identity()
check(identity.get("margin_mode")=="portfolio","margin_mode_changed")
check(str(identity["user_id"])==str(account),"account_changed")
product=api.product(asset+"USD")
check(product.get("symbol")==asset+"USD","wrong_demo_product")
pid=int(product["id"])
check(position_size(api.position(pid))==0,"position_not_flat")
orders=result_list(api.open_orders(pid))
check(not orders,"open_orders")
print("HYBRID_DEMO_PREFLIGHT_OK",asset,"position=0 orders=0 unresolved=0",flush=True)
PY
}

override_path() {
  printf '%s\n' "$HOME/.config/systemd/user/delta-algo-demo@$1.service.d/80-hybrid-public.conf"
}
install_override() {
  local lane="$1" file dir
  file="$(override_path "$lane")";dir="$(dirname "$file")"
  mkdir -p "$dir"
  [[ ! -e "$file" ]] || { echo "HYBRID_SKIP $lane existing_override"; return 1; }
  cat > "$file.tmp" <<EOF
[Service]
WorkingDirectory=$STAGE
ExecStart=
ExecStart=$PY $STAGE/app.py run
EOF
  chmod 644 "$file.tmp"
  mv -f "$file.tmp" "$file"
  systemctl --user daemon-reload
}
remove_override() {
  local file
  file="$(override_path "$1")"
  rm -f "$file"
  systemctl --user daemon-reload
}
heartbeat_check() {
  local lane="$1" group="$2"
  "$PY" - "$ROOT" "$lane" "$group" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
root=Path(sys.argv[1]);lane=sys.argv[2];group=sys.argv[3]
folder=lane+"_exchange" if group=="demo" else lane
p=root/"shared/state/demo"/folder/"bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=6) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat") or {}
    age=time.time()-float(hb.get("now") or 0)
    source=hb.get("market_data_source")
    status=hb.get("market_data_status")
    halted=get("halted")
    print(f"HYBRID_POSTSTART lane={lane} group={group} heartbeat_age_s={age:.1f} "
          f"source={source} data_status={status} halted={bool(halted)}",flush=True)
    if age>25 or age< -8 or source!="india_production_public" or halted:
        raise SystemExit("HYBRID_POSTSTART_UNHEALTHY="+lane)
PY
}

ALL=(BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h)
for lane in "${ALL[@]}"; do
  echo "HYBRID_BEFORE $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done

# PAPER: read-only/no order-writing. Preserve position/wallet/trade journals.
# Options with an existing Demo-contract paper position are deferred, since
# production contracts may differ. Futures 15M migration is marked MIXED-SOURCE
# in the resulting closed trade (no fabricated price or journal reset).
for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  svc="delta-algo-demo@$lane.service"
  if ! systemctl --user is-active --quiet "$svc"; then
    echo "HYBRID_PAPER_SKIPPED $lane service_not_running";continue
  fi
  if [[ "$lane" == *_options* ]]; then
    if ! "$PY" - "$ROOT" "$lane" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo"/sys.argv[2]/"bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    r=db.execute("SELECT value FROM kv WHERE key='paper_position'").fetchone()
    if r and json.loads(r[0]):raise SystemExit(4)
PY
    then
      echo "HYBRID_PAPER_SKIPPED $lane legacy_options_position_active";continue
    fi
  fi
  if [[ -e "$(override_path "$lane")" ]]; then
    echo "HYBRID_PAPER_SKIPPED $lane unexpected_existing_override";continue
  fi
  systemctl --user stop "$svc"
  install_override "$lane" || { systemctl --user start "$svc" || true;exit 5; }
  if systemctl --user start "$svc"; then
    sleep 7
    if systemctl --user is-active --quiet "$svc" && heartbeat_check "$lane" paper; then
      echo "HYBRID_PAPER_ACTIVATED $lane"
      continue
    fi
  fi
  # Paper only: safe restore original execution path, without editing journal.
  echo "HYBRID_PAPER_RESTORING_OLD_RUNTIME $lane"
  systemctl --user stop "$svc" || true
  remove_override "$lane"
  systemctl --user start "$svc" || true
  echo "HYBRID_PAPER_ACTIVATION_FAILED=$lane"
done

# DEMO ORDER WRITERS: never switch beneath an open account position/order.
for asset in BTC ETH; do
  lane="${asset}_futures";svc="delta-algo-demo@$lane.service"
  if ! systemctl --user is-active --quiet "$svc"; then
    echo "HYBRID_DEMO_SKIPPED $lane not_active";continue
  fi
  if [[ -e "$(override_path "$lane")" ]]; then
    echo "HYBRID_DEMO_SKIPPED $lane existing_override";continue
  fi
  if ! verify_exchange "$asset"; then
    echo "HYBRID_DEMO_SKIPPED $lane not_flat_preflight";continue
  fi
  systemctl --user stop "$svc"
  # Revalidate AFTER stop: a signal could enter between first check and stop.
  if ! verify_exchange "$asset"; then
    echo "HYBRID_DEMO_RESTART_OLD $lane position_or_order_changed_during_stop"
    systemctl --user start "$svc" || true
    continue
  fi
  install_override "$lane"
  if systemctl --user start "$svc"; then
    sleep 9
    if systemctl --user is-active --quiet "$svc" && heartbeat_check "$lane" demo; then
      echo "HYBRID_DEMO_ACTIVATED $lane"
      continue
    fi
  fi
  # Since the new Demo bot may have sent an order after restart, NEVER
  # automatically revert runtime when new ownership cannot be proven flat.
  echo "HYBRID_DEMO_POSTSTART_REQUIRES_MANUAL_INSPECTION=$lane"
  exit 8
done
for lane in "${ALL[@]}"; do
  echo "HYBRID_AFTER $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done
echo "HYBRID_CURRENT_SYMLINK_CHANGED=NO"
echo "HYBRID_ORDER_CHANGES_BY_DEPLOYER=NONE"
echo "HYBRID_ROLLOUT_COMPLETED=YES"
