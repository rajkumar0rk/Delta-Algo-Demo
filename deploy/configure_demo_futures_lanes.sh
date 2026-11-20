#!/usr/bin/env bash
# Configure BTC/ETH FUTURES lane files for REAL DELTA DEMO exchange order writes.
# This does not execute any order, start/restart systemd services, or change shared credentials.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
LANES="$ROOT/shared/lane-env"
fail(){ echo "LANE CONFIG BLOCKED: $*" >&2; exit 1; }

[[ -f "$APP/config.py" && -x "$APP/.venv/bin/python" ]] || fail "Current VPS application/venv missing; deploy main first"
grep -q 'PORTFOLIO_MARGIN_CONFIRMED' "$APP/config.py" || fail "VPS still has older Isolated-only release. Deploy updated main first."
grep -q 'ETH_PRELIQ_BUFFER_USD' "$APP/config.py" || fail "VPS release lacks fixed ETH 0.20 buffer. Deploy updated main first."
[[ -f "$ROOT/shared/.env" && -d "$LANES" ]] || fail "Persistent private configs missing"

# Do not mutate files while any exchange futures bot could have loaded earlier values.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
for svc in delta-algo-demo@BTC_futures.service delta-algo-demo@ETH_futures.service; do
    if systemctl --user is-active --quiet "$svc"; then
        fail "$svc is active. Do not change an active exchange-order lane."
    fi
done
for svc in ema-st@BTC_futures.service ema-st@ETH_futures.service; do
    if systemctl is-active --quiet "$svc" 2>/dev/null; then
        fail "Legacy $svc is active."
    fi
done

# Read PRIVATE root config locally, never print secrets and never write it.
"$APP/.venv/bin/python" - "$ROOT/shared/.env" <<'PY'
import sys
from dotenv import dotenv_values
cfg=dotenv_values(sys.argv[1])
def fail(msg): raise SystemExit("LANE CONFIG BLOCKED: "+msg)
if str(cfg.get("MODE","demo")).lower()!="demo":fail("MODE must be demo (not real-money live)")
if str(cfg.get("MARGIN_MODE","")).lower()!="portfolio":fail("Set MARGIN_MODE=portfolio in shared/.env first")
if str(cfg.get("PORTFOLIO_MARGIN_CONFIRMED","false")).lower() not in ("true","1","yes"):
    fail("PORTFOLIO_MARGIN_CONFIRMED is not true in shared/.env")
if not cfg.get("DELTA_DEMO_API_KEY") or not cfg.get("DELTA_DEMO_API_SECRET"):
    fail("Missing Delta DEMO credentials in shared/.env")
if str(cfg.get("ETH_PRELIQ_BUFFER_USD","0.20")) not in ("0.2","0.20"):
    fail("Set ETH_PRELIQ_BUFFER_USD=0.20 in shared/.env")
PY

# The doctor is READ-ONLY; verify the EXCHANGE actually reports Portfolio Margin.
# Must fail *before* editing both lane files if API reports a different mode.
for asset in BTC ETH; do
    echo "Verifying $asset Delta Demo account mode (READ ONLY)"
    result="$(cd "$APP" && MODE=demo ASSET="$asset" MARKET=futures TRADING_ENABLED=false \
        "$APP/.venv/bin/python" app.py doctor)" || fail "Read-only $asset doctor failed"
    if ! grep -Fq 'EXCHANGE CONFIRMED MARGIN MODE portfolio' <<<"$result"; then
        fail "Delta Demo did not confirm portfolio margin for $asset"
    fi
done

# Check that the existing exchange-order journals do not have unfinished state.
# A stopped bot may leave an active position; keep the old journal untouched.
"$APP/.venv/bin/python" - "$ROOT/shared/state" <<'PY'
from pathlib import Path
import sqlite3, json, sys
root=Path(sys.argv[1])
for asset in ("BTC","ETH"):
    p=root/"demo"/f"{asset}_futures_exchange"/"bot.sqlite3"
    if not p.exists():continue
    with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
        for field in ("active","pending","exit_pending"):
            row=db.execute("SELECT value FROM kv WHERE key=?",(field,)).fetchone()
            if row and json.loads(row[0]):
                raise SystemExit(f"LANE CONFIG BLOCKED: {asset} exchange journal has {field}; reconcile before editing")
        count=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
        if count:raise SystemExit(f"LANE CONFIG BLOCKED: {asset} has {count} unknown order intents")
PY

for asset in BTC ETH; do
    file="$LANES/${asset}_futures.env"
    if [[ -f "$file" ]]; then
        cp -p "$file" "$file.backup-$(date -u +%Y%m%dT%H%M%SZ)"
    fi
    tmp="$(mktemp "$LANES/.${asset}_futures.env.tmp.XXXXXX")"
    cat > "$tmp" <<EOF
# Delta DEMO exchange orders; Portfolio Margin is ACCOUNT-level.
# Requires verified shared/.env and a single supervised futures order worker.
MODE=demo
ASSET=$asset
MARKET=futures
MARGIN_MODE=portfolio
TRADING_ENABLED=true
FUTURES_PAPER_ENABLED=false
STATE_DIR=$ROOT/shared/state/demo/${asset}_futures_exchange
EOF
    chmod 600 "$tmp"
    mv -f "$tmp" "$file"
    echo "CONFIGURED: ${asset}_futures.env (exchange orders enabled; service NOT started)"
done

echo "LANE CONFIG SUCCESS. Live real-money mode remains disabled."
echo "Do NOT start both BTC and ETH Portfolio Margin exchange workers together."
echo "Verify exchange positions/orders/stops and manually supervise only ONE demo-order lane."
