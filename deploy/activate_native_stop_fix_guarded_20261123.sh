#!/usr/bin/env bash
# BTC and ETH Demo 1H ONLY: migrate to verified native-stop fix when exchange is flat.
# No arbitrary halt reset, no forced cancel/close, no shared current symlink edits.
set -Eeuo pipefail
umask 077
SHA="${1:?commit SHA}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/native-stop-fix/$SHA/vps-btc-ema-st"
PY="$CURRENT/.venv/bin/python"
OLD_SHA="01bdd7fc630c1ffb67ec976b7ff7197c8645aacb"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -L "$ROOT/current" && -x "$PY" && -f "$STAGE/bot.py" &&
   -L "$STAGE/state" && -L "$STAGE/.env" ]] || {
  echo "STOPFIX_BLOCKED=stage_not_validated"; exit 3;
}
# Source identity checked once before ANY service mutation.
if ! PYTHONPATH="$STAGE" "$PY" - <<'PY'
import inspect
from bot import Bot
src=inspect.getsource(Bot.manage_stop)
assert "verified_amendment_status" in src
assert "immediate_execution_stop_order" in src
assert "demo_execution_snapshot" in src
PY
then echo "STOPFIX_BLOCKED=source_guards_not_loaded"; exit 3;fi

exec 9>"$ROOT/shared/.stop_amendment_guarded_upgrade.lock"
flock -n 9 || { echo "STOPFIX_BLOCKED=concurrent_rollout";exit 3; }
PREVIOUS_CURRENT="$(readlink -f "$ROOT/current")"
echo "STOPFIX_ROLLOUT_UTC=$(date -u +%FT%TZ)"
echo "STOPFIX_CANDIDATE=$SHA"

check_flat() {
  local asset="$1" allow_halt="$2"
  PYTHONPATH="$CURRENT" "$PY" - "$ROOT" "$asset" "$allow_halt" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1]);asset=sys.argv[2];allow=sys.argv[3]=="allow_known"
lane=dotenv_values(root/"shared/lane-env"/f"{asset}_futures.env")
base=dotenv_values(root/"shared/.env")
def require(value,reason):
    if not value: raise SystemExit("STOPFIX_PREFLIGHT_BLOCKED="+asset+"_"+reason)
require(lane.get("MODE")=="demo" and base.get("MODE","demo")=="demo","wrong_mode")
require(lane.get("ASSET")==asset and lane.get("MARKET")=="futures","wrong_lane")
require(str(lane.get("TRADING_ENABLED")).lower()=="true" and
        str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false","not_demo_order_lane")
require(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50","unexpected_profile")
p=root/"shared/state/demo"/f"{asset}_futures_exchange"
require(lane.get("STATE_DIR")==str(p),"state_path_changed")
with sqlite3.connect(f"file:{p/'bot.sqlite3'}?mode=ro",uri=True,timeout=8) as db:
    db.execute("PRAGMA query_only=ON")
    def get(key):
        row=db.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
        return json.loads(row[0]) if row else None
    reason=get("halted")
    allowed=(reason is None or reason=="")
    if reason and allow:
        require(reason=="could_not_confirm_pre_liquidation_stop_edit",
                "unrecognized_halt_reason")
        events=db.execute("SELECT kind,data_json FROM events ORDER BY id DESC LIMIT 35").fetchall()
        kinds=[e[0] for e in events]
        require("position_flat_detected" in kinds and
                "emergency_close_sent" in kinds and
                kinds.index("position_flat_detected")<kinds.index("emergency_close_sent"),
                "emergency_close_not_verified")
        idx=kinds.index("emergency_close_sent")
        require(json.loads(events[idx][1]).get("reason")==reason,"other_emergency_reason")
        allowed=True
    require(allowed,"bot_halted_for_other_reason")
    require(get("strategy_profile")=="ema20_st_1h_100_50","journal_profile_changed")
    require(not any(get(k) for k in ("active","pending","exit_pending")),
            "journal_position_pending_or_exit")
    require(db.execute(
        "SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'"
    ).fetchone()[0]==0,"unknown_order_intents")
    account=get("strategy_exchange_account_id")
    require(bool(account),"journal_account_binding_absent")
require(base.get("DELTA_DEMO_API_KEY") and base.get("DELTA_DEMO_API_SECRET"),
        "demo_credentials_missing")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
            key=base["DELTA_DEMO_API_KEY"],secret=base["DELTA_DEMO_API_SECRET"]))
ident=api.account_identity()
require(ident["margin_mode"]=="portfolio" and str(ident["user_id"])==str(account),
        "exchange_identity_changed")
product=api.product(asset+"USD")
require(product.get("symbol")==asset+"USD","exchange_product_changed")
pid=int(product["id"])
require(position_size(api.position(pid))==0,"exchange_position_not_flat")
orders=result_list(api.open_orders(pid))
require(len(orders)==0,"exchange_open_orders_present")
print("STOPFIX_EXCHANGE_FLAT_VERIFIED",asset,
      "position=0 orders=0 unknown_intents=0",flush=True)
PY
}

reset_known_halt() {
  local asset="$1"
  "$PY" - "$ROOT" "$CURRENT/app.py" "$asset" <<'PY'
import os,subprocess,sys
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]);asset=sys.argv[3]
env=os.environ.copy()
for file in (root/"shared/.env",root/"shared/lane-env"/f"{asset}_futures.env"):
    env.update({k:v for k,v in dotenv_values(file).items() if v is not None})
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
  "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],check=True,env=env)
PY
}

verify_started() {
  local asset="$1" svc="$2"
  systemctl --user is-active --quiet "$svc" || return 1
  local expected
  expected="$(systemctl --user show "$svc" -p ExecStart --value)"
  [[ "$expected" == *"$STAGE/app.py"* ]] || return 1
  "$PY" - "$ROOT" "$asset" <<'PY'
import sys,time,json,sqlite3
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo"/f"{sys.argv[2]}_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=6) as db:
    db.execute("PRAGMA query_only=ON")
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat") or {}
    age=time.time()-float(hb.get("now") or 0)
    correct=hb.get("market_data_source")=="india_production_public"
    halted=get("halted")
    print("STOPFIX_POSTSTART",sys.argv[2],
          f"age_seconds={age:.1f} production_public={correct} halted={halted!r}")
    if not -8<=age<=25 or not correct or halted:
        raise SystemExit(5)
PY
}

for asset in BTC ETH;do
  svc="delta-algo-demo@${asset}_futures.service"
  drop="$HOME/.config/systemd/user/delta-algo-demo@${asset}_futures.service.d/80-hybrid-public.conf"
  echo "STOPFIX_BEFORE $asset $(systemctl --user is-active "$svc" 2>/dev/null || true)"
  if [[ ! -f "$drop" ]] || ! grep -Fq "hybrid-public-feed/$OLD_SHA/" "$drop";then
    echo "STOPFIX_SKIPPED $asset unexpected_previous_runtime";continue
  fi
  if ! check_flat "$asset" allow_known;then
    echo "STOPFIX_SKIPPED $asset position_order_halt_or_identity_guard";continue
  fi
  oldhalt="$("$PY" - "$ROOT" "$asset" <<'PY'
import json,sqlite3,sys
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo"/f"{sys.argv[2]}_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro") as db:
    r=db.execute("SELECT value FROM kv WHERE key='halted'").fetchone()
    print(json.loads(r[0]) if r else "")
PY
)"
  # Stop may take a final exchange order; do not trust the first flat check.
  systemctl --user stop "$svc"
  if ! check_flat "$asset" allow_known;then
    echo "STOPFIX_BLOCKED_AFTER_STOP $asset exposure_changed; restart_previous_runtime"
    systemctl --user start "$svc" || true
    continue
  fi
  if [[ "$oldhalt" == "could_not_confirm_pre_liquidation_stop_edit" ]];then
    reset_known_halt "$asset"
    if ! check_flat "$asset" none;then
      echo "STOPFIX_BLOCKED $asset reset_not_reconciled";continue
    fi
  fi
  # Write only this bot's systemd override after repeated flat reconciliation.
  backup="$ROOT/shared/stopfix_previous_${asset}_$SHA.conf"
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
  systemctl --user reset-failed "$svc"
  if systemctl --user start "$svc";then
    sleep 10
    if verify_started "$asset" "$svc";then
      echo "STOPFIX_ACTIVATED $asset previous_override_saved"
      continue
    fi
  fi
  # Could have opened a new position immediately on startup. Do NOT
  # unconditionally roll back or cancel anything; inspect exchange first.
  echo "STOPFIX_POSTSTART_FAILED=$asset manual_exchange_inspection_required"
  exit 7
done

echo "STOPFIX_CURRENT_RELEASE_UNCHANGED=$([[ "$(readlink -f "$ROOT/current")" == "$PREVIOUS_CURRENT" ]] && echo YES || echo NO)"
echo "STOPFIX_DIRECT_ORDER_WRITES=NONE"
echo "STOPFIX_ROLLOUT_FINISHED=YES"
