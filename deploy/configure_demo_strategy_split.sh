#!/usr/bin/env bash
# Prepare four BTC/ETH futures lanes on the SAME Delta Demo account:
# 15m = PAPER ONLY, 1h = DEMO exchange orders, no subaccounts yet.
#
# NEVER STARTS/RESTARTS/STOPS SERVICES OR PLACES/CANCELS ORDERS.
# --check is the default. --apply changes only lane-env files when both
# BTC/ETH exchange positions and orders are flat and every bot is STOPPED.
set -Eeuo pipefail
umask 077
ACTION="${1:---check}"
[[ "$ACTION" == "--apply" || "$ACTION" == "--check" ]] || {
    echo "Usage: $0 [--check|--apply]" >&2; exit 2;
}
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
LANES="$ROOT/shared/lane-env"
fail(){ echo "SPLIT BLOCKED: $*" >&2; exit 1; }
[[ -f "$APP/config.py" && -x "$APP/.venv/bin/python" ]] || fail "Deployed app/venv missing"
grep -Fq 'SHARED_ACCOUNT_1H_DEMO_ACK' "$APP/config.py" || fail "Deploy the new 15m-paper/1h-order release first"
[[ -f "$ROOT/shared/.env" && -d "$LANES" ]] || fail "Persistent shared config missing"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"

# For a write, refuse switching any open strategy, including future extra
# systemd units. Read-only --check may inspect an active bot without modifying.
if [[ "$ACTION" == "--apply" ]]; then
    active="$(systemctl --user list-units --type=service --state=active \
        'delta-algo-demo@*.service' --no-legend --no-pager | awk '{print $1}' || true)"
    [[ -z "$active" ]] || fail "Active strategy services: $active. Do not switch while running."
    for svc in ema-st@BTC_futures.service ema-st@ETH_futures.service; do
        systemctl is-active --quiet "$svc" 2>/dev/null && fail "Old strategy service $svc is active"
    done
fi

# Read-only SQLite journal check; never rewrite or reset existing positions.
"$APP/.venv/bin/python" - "$ROOT/shared/state" "$ACTION" <<'PY'
import json,sqlite3,sys
from pathlib import Path
root=Path(sys.argv[1]); action=sys.argv[2]
for asset in ("BTC","ETH"):
    p=root/"demo"/f"{asset}_futures_exchange"/"bot.sqlite3"
    if not p.exists():
        print(f"JOURNAL {asset}: none")
        continue
    with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
        active=[]
        for field in ("active","pending","exit_pending"):
            row=db.execute("SELECT value FROM kv WHERE key=?",(field,)).fetchone()
            if row and json.loads(row[0]):active.append(field)
        unresolved=db.execute(
            "SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
        print(f"JOURNAL {asset}: active={active} unresolved={unresolved}")
        if action=="--apply" and (active or unresolved):
            raise SystemExit("SPLIT BLOCKED: reconcile existing exchange-order journal first")
PY

# Verify actual DEMO exchange account mode, positions and native open orders
# BEFORE changing either lane file. A manual trade is explicitly unowned.
# Never print credentials. Options and manual orders are not touched.
PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT/shared/.env" "$ACTION" <<'PY'
import sys
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
cfg=dotenv_values(sys.argv[1]); action=sys.argv[2]
def fail(s):raise SystemExit("SPLIT BLOCKED: "+s)
if str(cfg.get("MODE","demo")).lower()!="demo":fail("Only MODE=demo supported")
if str(cfg.get("MARGIN_MODE","portfolio")).lower()!="portfolio":fail("Expected current Portfolio Margin")
if str(cfg.get("PORTFOLIO_MARGIN_CONFIRMED","false")).lower() not in ("true","1","yes"):
    fail("PORTFOLIO_MARGIN_CONFIRMED must be true")
key=cfg.get("DELTA_DEMO_API_KEY")
secret=cfg.get("DELTA_DEMO_API_SECRET")
if not key or not secret:fail("Delta DEMO credentials missing in shared/.env")
api=Delta(SimpleNamespace(
    base_url="https://cdn-ind.testnet.deltaex.org",key=key,secret=secret))
account=api.account_identity()
if account["margin_mode"]!="portfolio":
    fail("Authenticated Delta Demo account is not in Portfolio Margin")
print("AUTHENTICATED DEMO ACCOUNT ID",account["user_id"],"MARGIN",account["margin_mode"])
for asset in ("BTC","ETH"):
    symbol=asset+"USD"
    prod=api.product(symbol)
    pid=int(prod["id"])
    pos=api.position(pid)
    qty=position_size(pos)
    orders=result_list(api.open_orders(pid))
    print(f"{symbol} EXCHANGE POSITION {qty} OPEN_ORDERS {len(orders)}")
    if action=="--apply" and (qty!=0 or orders):
        fail(f"{symbol} has manual or bot position/orders; cannot switch profile")
print("READ-ONLY CHECK COMPLETE. No order or service operations executed.")
PY
if [[ "$ACTION" == "--check" ]]; then
    echo "CHECK ONLY: no configuration changed; use --apply ONLY when all lanes are inactive and flat."
    exit 0
fi

# Never modify shared/.env or credentials. Store a backup for each existing
# lane file; four atomic file replacements are only done after every check.
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
for asset in BTC ETH; do
    lower="${asset,,}"
    paper="$LANES/${asset}_futures_paper15m.env"
    order="$LANES/${asset}_futures.env"
    for file in "$paper" "$order"; do
        [[ ! -e "$file" ]] || cp -p "$file" "$file.backup-$stamp"
    done
    paper_tmp="$(mktemp "$LANES/.${asset}_paper15m.XXXXXX")"
    cat > "$paper_tmp" <<EOF
# 15m EMA20/ST legacy strategy; NO exchange order writes
MODE=demo
ASSET=$asset
MARKET=futures
TRADING_ENABLED=false
FUTURES_PAPER_ENABLED=true
FUTURES_STRATEGY_PROFILE=legacy_15m
STRATEGY_INSTANCE_ID=${lower}_paper15m
MARGIN_MODE=portfolio
STATE_DIR=$ROOT/shared/state/demo/${asset}_futures_paper15m
EOF
    chmod 600 "$paper_tmp"
    order_tmp="$(mktemp "$LANES/.${asset}_order1h.XXXXXX")"
    cat > "$order_tmp" <<EOF
# 1h EMA20/ST demo exchange orders on CURRENT shared Portfolio Margin account
# Not isolated-margin/backtest parity. SAME-PRODUCT manual orders/positions blocked.
MODE=demo
ASSET=$asset
MARKET=futures
TRADING_ENABLED=true
FUTURES_PAPER_ENABLED=false
FUTURES_STRATEGY_PROFILE=ema20_st_1h_100_50
STRATEGY_INSTANCE_ID=${lower}_ema20st_1h
MARGIN_MODE=portfolio
PORTFOLIO_MARGIN_CONFIRMED=true
DEDICATED_SUBACCOUNT_CONFIRMED=false
SHARED_ACCOUNT_1H_DEMO_ACK=true
EXPECTED_DELTA_ACCOUNT_ID=
MAIN_MANUAL_DELTA_ACCOUNT_ID=
PRELIQ_STOP_ENABLED=true
MARGIN_PER_TRADE_USD=10
LEVERAGE=100
STATE_DIR=$ROOT/shared/state/demo/${asset}_futures_exchange
EOF
    chmod 600 "$order_tmp"
    mv -f "$paper_tmp" "$paper"
    mv -f "$order_tmp" "$order"
    echo "CONFIGURED $asset: 15m PAPER ($paper) + 1h DEMO ORDER-ENABLED ($order)"
done

# Existing *_options.env files may have TRADING_ENABLED=true from older
# setup experiments. Options always run QUOTE-BASED PAPER and Config.read()
# intentionally rejects options exchange orders. Preserve their STATE_DIR,
# custom quote limits and paper trade journal; update only the five required
# mode/ownership keys. Do not print or remove any private values.
for asset in BTC ETH; do
    file="$LANES/${asset}_options.env"
    if [[ -f "$file" ]]; then
        cp -p "$file" "$file.backup-$stamp"
    fi
    tmp="$(mktemp "$LANES/.${asset}_options.env.tmp.XXXXXX")"
    if [[ -f "$file" ]]; then
        grep -Ev '^[[:space:]]*(MODE|ASSET|MARKET|TRADING_ENABLED|FUTURES_PAPER_ENABLED)[[:space:]]*=' "$file" > "$tmp" || true
    fi
    cat >> "$tmp" <<EOF

# Options are always quote-based PAPER; never exchange order-writing.
MODE=demo
ASSET=$asset
MARKET=options
TRADING_ENABLED=false
FUTURES_PAPER_ENABLED=true
EOF
    chmod 600 "$tmp"
    mv -f "$tmp" "$file"
    echo "CONFIGURED $asset OPTIONS: read-only quote-based paper, existing state/settings preserved"
done
echo "SUCCESS: six lane files configured, all services remain STOPPED."
echo "Run doctor/status and inspect native exchange orders before manually starting."
echo "15m paper units: delta-algo-demo@BTC_futures_paper15m and @ETH_futures_paper15m"
echo "1h order units: delta-algo-demo@BTC_futures and @ETH_futures"
