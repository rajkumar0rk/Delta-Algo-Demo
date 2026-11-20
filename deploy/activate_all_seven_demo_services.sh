#!/usr/bin/env bash
# One-time audited 7-service Delta DEMO handover. Never touches real-money LIVE.
#
# Assumes an existing old ETH futures service may be active, but both exchange
# contracts MUST be flat with no orders and all exchange journals empty.
# Stops old ETH only AFTER verifying flat, re-verifies after stop, and restores
# the old release and runner on failure BEFORE any NEW order-writing bot starts.
# Once an order bot starts, do NOT rollback/stale-restart on failure, because
# new exchange positions may already exist. Report and leave it under management.
set -Eeuo pipefail
umask 077
SHA="${1:?Pass the immutable GitHub 40-char commit SHA}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid GitHub SHA"; exit 2; }
ROOT="$HOME/delta-algo-demo"
RELEASE="$ROOT/releases/$SHA"
[[ -f "$RELEASE/deploy/activate.sh" ]] || { echo "Release not uploaded"; exit 2; }
[[ -f "$RELEASE/deploy/configure_demo_strategy_split.sh" ]] || { echo "Release missing split configuration"; exit 2; }
APP="$ROOT/current/vps-btc-ema-st"
[[ -x "$APP/.venv/bin/python" ]] || { echo "Current VPS application/venv missing"; exit 2; }
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.activate_seven_demo_services.lock"
flock -n 9 || { echo "Another seven-service activation is running"; exit 3; }

BASE_RELEASE="$(readlink -f "$ROOT/current")"
[[ -n "$BASE_RELEASE" && -f "$BASE_RELEASE/vps-btc-ema-st/app.py" ]] || {
  echo "Cannot identify previous release"; exit 3;
}
BACKUP="$(mktemp -d "$ROOT/shared/.seven-service-roll-back.XXXXXX")"
chmod 700 "$BACKUP"
for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options; do
    f="$ROOT/shared/lane-env/$lane.env"
    [[ ! -f "$f" ]] || cp -p "$f" "$BACKUP/$lane.env"
done
old_eth_active=false
eth_was_stopped=false
changed_release=false
order_phase=false
success=false

safe_rollback() {
    code=$?
    trap - EXIT
    if [[ "$success" == true ]]; then
        echo "ACTIVATION_COMPLETE: all seven services verified"
        exit 0
    fi
    echo "ACTIVATION_INCOMPLETE; exit code $code" >&2
    if [[ "$order_phase" == true ]]; then
        echo "NO AUTOMATIC ROLLBACK: a new order-writing bot may own an exchange position." >&2
        echo "Inspect Delta exchange positions/stops and active futures services manually." >&2
        exit "$code"
    fi
    if [[ "$eth_was_stopped" == true || "$changed_release" == true ]]; then
        # No new order bot has started; any new paper bots may be stopped.
        for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options; do
            systemctl --user stop "delta-algo-demo@$lane.service" 2>/dev/null || true
        done
        echo "Restoring old configuration and old application release..." >&2
        for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options; do
            f="$ROOT/shared/lane-env/$lane.env"
            if [[ -f "$BACKUP/$lane.env" ]]; then
                cp -p "$BACKUP/$lane.env" "$f"
            else
                rm -f "$f"
            fi
        done
        now="$(readlink -f "$ROOT/current" || true)"
        if [[ "$now" != "$BASE_RELEASE" ]]; then
            ln -sfn "$BASE_RELEASE" "$ROOT/current.next"
            mv -Tf "$ROOT/current.next" "$ROOT/current"
            systemctl --user restart delta-algo-demo-dashboard.service || true
        fi
        if [[ "$old_eth_active" == true ]]; then
            systemctl --user start delta-algo-demo@ETH_futures.service || {
                echo "URGENT: failed to restore former ETH futures runner!" >&2;
            }
        fi
    fi
    exit "$code"
}
trap safe_rollback EXIT

check_flat_account_and_journals() {
  local app="$ROOT/current/vps-btc-ema-st"
  [[ -x "$app/.venv/bin/python" ]] || { echo "Missing Python venv"; return 1; }
  # NEVER log secrets or raw private order records.
  PYTHONPATH="$app" "$app/.venv/bin/python" - "$ROOT/shared/.env" "$ROOT/shared/state" <<'PY'
import sys,json,sqlite3
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[2]); private=Path(sys.argv[1])
env=dotenv_values(private)
def fail(msg):raise SystemExit("FLAT_CHECK_BLOCKED: "+msg)
if env.get("MODE","demo")!="demo":fail("Not Demo account")
k=env.get("DELTA_DEMO_API_KEY");s=env.get("DELTA_DEMO_API_SECRET")
if not (k and s):fail("Missing Demo API keys in private root config")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key=k,secret=s))
if api.account_margin_mode()!="portfolio":
    fail("Current Demo account is not Portfolio Margin")
for asset in ("BTC","ETH"):
    product=api.product(asset+"USD")
    pos=position_size(api.position(int(product["id"])))
    orders=result_list(api.open_orders(int(product["id"])))
    print(f"PRECHECK {asset} position_lots={pos} open_orders={len(orders)}",flush=True)
    if pos or orders:fail(f"{asset} has existing manual or bot exposure")
for f in sorted(root.rglob("bot.sqlite3")):
    with sqlite3.connect(f"file:{f}?mode=ro",uri=True,timeout=10) as cx:
        row=cx.execute("SELECT value FROM kv WHERE key='lane_identity'").fetchone()
        identity=json.loads(row[0]) if row else {}
        if identity.get("execution")!="futures_exchange":continue
        busy=[]
        for name in ("active","pending","exit_pending"):
            r=cx.execute("SELECT value FROM kv WHERE key=?",(name,)).fetchone()
            if r and json.loads(r[0]):busy.append(name)
        unknown=cx.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
        print("JOURNAL",f.relative_to(root),"busy",busy,"unresolved",unknown,flush=True)
        if busy or unknown:fail("Unresolved exchange-order journal "+str(f.relative_to(root)))
print("ACCOUNT_AND_EXCHANGE_JOURNALS_FLAT",flush=True)
PY
}

echo "===== PHASE 1: CURRENT ACCOUNT AND SERVICE PRECHECK ====="
for unit in $(systemctl --user list-units --type=service --state=active \
    'delta-algo-demo@*.service' --no-legend --no-pager | awk '{print $1}'); do
    if [[ "$unit" == "delta-algo-demo@ETH_futures.service" ]]; then
        old_eth_active=true
    else
        echo "Unknown/other bot service is active: $unit. Do not interrupt." >&2
        exit 4
    fi
done
for old in ema-st@BTC_futures.service ema-st@ETH_futures.service; do
    if systemctl is-active --quiet "$old" 2>/dev/null; then
        echo "Legacy service $old active; aborting handover" >&2
        exit 4
    fi
done
check_flat_account_and_journals
echo "===== PHASE 2: HANDOVER OLD FLAT ETH SERVICE ====="
if [[ "$old_eth_active" == true ]]; then
    echo "Stopping old ETH bot ONLY because both products and all journals are verified flat"
    systemctl --user stop delta-algo-demo@ETH_futures.service
    eth_was_stopped=true
    systemctl --user is-active --quiet delta-algo-demo@ETH_futures.service && {
        echo "Old ETH service failed to stop"; exit 5;
    }
fi
# Close race between last old strategy poll and systemd stop.
check_flat_account_and_journals

echo "===== PHASE 3: IMMUTABLE RELEASE DEPLOY AND TEST ====="
bash "$RELEASE/deploy/preflight.sh"
bash "$RELEASE/deploy/activate.sh" "$SHA"
changed_release=true
[[ "$(readlink -f "$ROOT/current")" == "$RELEASE" ]] || {
    echo "Application release was not activated"; exit 6;
}
echo "===== PHASE 4: CONFIGURE 15m PAPER, 1h DEMO ORDER LANES ====="
bash "$ROOT/current/deploy/configure_demo_strategy_split.sh" --check
bash "$ROOT/current/deploy/configure_demo_strategy_split.sh" --apply
check_flat_account_and_journals

# Validate each exact profile and service mode WITHOUT sending any order.
echo "===== PHASE 5: VALIDATE ALL SIX BOT LANE CONFIGS ====="
for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_futures ETH_futures; do
    (
        set -a
        # shellcheck disable=SC1090
        source "$ROOT/shared/lane-env/$lane.env"
        set +a
        cd "$ROOT/current/vps-btc-ema-st"
        "$ROOT/current/vps-btc-ema-st/.venv/bin/python" - "$lane" <<'PY'
import sys
from config import Config
cfg=Config.read()
lane=sys.argv[1]
if cfg.mode!="demo":raise SystemExit("Not Demo mode")
if lane.endswith("_futures_paper15m"):
    assert cfg.market=="futures" and not cfg.trading and cfg.futures_paper
    assert cfg.futures_strategy_profile=="legacy_15m"
    assert cfg.futures_bar_seconds==900
elif lane.endswith("_futures"):
    assert cfg.market=="futures" and cfg.trading and not cfg.futures_paper
    assert cfg.futures_strategy_profile=="ema20_st_1h_100_50"
    assert cfg.futures_bar_seconds==3600
    assert cfg.margin_mode=="portfolio" and cfg.shared_account_1h_demo_ack
elif lane.endswith("_options"):
    assert cfg.market=="options" and not cfg.trading
else:raise SystemExit("Unexpected lane ID")
print("LANE_VALIDATED",lane,"ASSET",cfg.asset,"MODE",cfg.mode,
      "TF",cfg.futures_bar_seconds if cfg.market=="futures" else "options",
      "ORDER_WRITES",cfg.trading,flush=True)
PY
    )
done

echo "===== PHASE 6: START FOUR PAPER BOTS ====="
for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options; do
    systemctl --user enable --now "delta-algo-demo@$lane.service"
    systemctl --user is-active --quiet "delta-algo-demo@$lane.service" || {
        echo "Paper service failed: $lane"; exit 7;
    }
    echo "STARTED_PAPER_SERVICE $lane"
done

echo "===== PHASE 7: ACTIVATE DEMO ORDER-WRITING FUTURES ====="
# From this point NEVER automatically rollback, as a bot may open orders.
order_phase=true
for lane in BTC_futures ETH_futures; do
    systemctl --user enable --now "delta-algo-demo@$lane.service"
    systemctl --user is-active --quiet "delta-algo-demo@$lane.service" || {
        echo "New Demo order-writing service failed: $lane"; exit 8;
    }
    echo "STARTED_DEMO_ORDER_SERVICE $lane"
done

echo "===== PHASE 8: VERIFY SEVEN RUNNING SERVICES ====="
for attempt in $(seq 1 20); do
    count=0
    for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_futures ETH_futures; do
        if systemctl --user is-active --quiet "delta-algo-demo@$lane.service"; then
            count=$((count+1))
        fi
    done
    if systemctl --user is-active --quiet delta-algo-demo-dashboard.service; then
        count=$((count+1))
    fi
    [[ "$count" == 7 ]] && break
    sleep 2
done
for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_futures ETH_futures; do
    state="$(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
    printf 'FINAL_SERVICE %s %s\n' "$lane" "$state"
    [[ "$state" == "active" ]] || { echo "Failed to keep $lane active"; exit 9; }
done
dash="$(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
printf 'FINAL_SERVICE dashboard %s\n' "$dash"
[[ "$dash" == "active" ]] || { echo "Dashboard is down"; exit 9; }
[[ "$(readlink -f "$ROOT/current")" == "$RELEASE" ]] || { echo "Wrong deployed release"; exit 9; }
echo "DEPLOYED_SHA=$SHA"

# Inspect heartbeat status without outputting any API credentials/order fields.
"$ROOT/current/vps-btc-ema-st/.venv/bin/python" - "$ROOT/shared/state" <<'PY'
import sqlite3,sys,json,time
from pathlib import Path
r=Path(sys.argv[1])
for name in ("BTC_futures_paper15m","ETH_futures_paper15m",
             "BTC_futures_exchange","ETH_futures_exchange","BTC_options","ETH_options"):
    f=r/"demo"/name/"bot.sqlite3"
    if not f.exists():
        print("HEARTBEAT",name,"NO_JOURNAL_CREATED",flush=True)
        continue
    with sqlite3.connect(f"file:{f}?mode=ro",uri=True,timeout=10) as cx:
        row=cx.execute("SELECT value FROM kv WHERE key='heartbeat'").fetchone()
        heart=json.loads(row[0]) if row else None
        halted=cx.execute("SELECT value FROM kv WHERE key='halted'").fetchone()
        halt=json.loads(halted[0]) if halted else None
        age=round(time.time()-heart.get("now",0),1) if isinstance(heart,dict) else None
        print("HEARTBEAT",name,"age_sec",age,"halted",bool(halt),flush=True)
PY
success=true
