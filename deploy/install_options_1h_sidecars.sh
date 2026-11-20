#!/usr/bin/env bash
# Add BTC + ETH 1h OPTIONS PAPER services WITHOUT touching the seven running
# Demo bots, current release symlink, exchange orders, or any existing journal.
#
# Called from GitHub Actions after uploading an immutable <SHA> release.
# Both new options services have pinned code and independent paper wallets.
set -Eeuo pipefail
umask 077
SHA="${1:?Usage: install_options_1h_sidecars.sh <40-character commit SHA>}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid release SHA" >&2; exit 2; }
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/releases/$SHA/vps-btc-ema-st"
LANES="$ROOT/shared/lane-env"
STATE="$ROOT/shared/state/demo"
fail(){ echo "OPTIONS_1H_INSTALL_BLOCKED: $*" >&2; exit 2; }
[[ -f "$APP/config.py" && -f "$APP/options_paper.py" ]] || fail "Uploaded sidecar release not found"
grep -Fq 'options_timeframe' "$APP/options_paper.py" || fail "New options engine not installed"
grep -Fq 'OPTIONS_TIMEFRAME' "$APP/config.py" || fail "New options configuration not installed"
[[ -f "$ROOT/shared/.env" && -d "$LANES" ]] || fail "Persistent config not found"

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -S "$XDG_RUNTIME_DIR/bus" ]] || fail "User systemd bus unavailable"
exec 9>"$ROOT/shared/.options_1h_install.lock"
flock -n 9 || fail "Another options-1h install is running"

# Never modify a previously running hourly-options worker, even if the action
# is retried on a later commit. A future upgrade needs explicit reconciliation.
for asset in BTC ETH; do
    unit="delta-algo-demo@${asset}_options_1h.service"
    if systemctl --user is-active --quiet "$unit"; then
        fail "$unit is already active: will not replace/restart it"
    fi
done

# The options API uses only read-only quote/candle requests. No trading keys
# are needed for the 1h sidecars, and real-money trading is forbidden.
if grep -Eq '^MODE=[[:space:]]*live' "$ROOT/shared/.env"; then
    fail "Shared config selects real-money mode"
fi
for asset in BTC ETH; do
    f="$LANES/${asset}_options_1h.env"
    if [[ -f "$f" ]]; then
        grep -Fxq 'TRADING_ENABLED=false' "$f" || fail "Existing $f is not paper-only"
        grep -Fxq 'OPTIONS_TIMEFRAME=1h' "$f" || fail "Existing $f has wrong timeframe"
        grep -Fxq "STATE_DIR=$STATE/${asset}_options_1h" "$f" || fail "Existing $f has wrong journal path"
    fi
done

echo "UPGRADE_CHECK: existing seven services are not stopped or restarted"
for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_futures ETH_futures BTC_options ETH_options; do
    printf 'EXISTING_SERVICE %s %s\n' "$lane" \
      "$(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done
printf 'EXISTING_SERVICE dashboard %s\n' \
  "$(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
printf 'CURRENT_RELEASE %s\n' "$(readlink -f "$ROOT/current")"

# Private root state/config remain persistent and are SYMLINKED into a new
# immutable release. The current symlink and existing service units are untouched.
for name in .env lane-env state; do
    src="$ROOT/shared/$name"
    target="$APP/$name"
    if [[ -e "$target" && ! -L "$target" ]]; then fail "Unexpected non-symlink $target"; fi
    ln -sfn "$src" "$target"
done

if [[ ! -x "$APP/.venv/bin/python" ]]; then python3 -m venv "$APP/.venv"; fi
"$APP/.venv/bin/python" -m pip install --disable-pip-version-check -q -r "$APP/requirements.txt"
(
    cd "$APP"
    "$APP/.venv/bin/python" -m compileall -q .
    MODE=demo TRADING_ENABLED=false DELTA_DEMO_API_KEY='' DELTA_DEMO_API_SECRET='' \
      "$APP/.venv/bin/python" -m pytest -q tests/
)

for asset in BTC ETH; do
    file="$LANES/${asset}_options_1h.env"
    if [[ ! -f "$file" ]]; then
        temp="$(mktemp "$LANES/.${asset}_options_1h.XXXXXX")"
        cat > "$temp" <<EOF
# Independent hourly options quote-based forward paper strategy (NO exchange orders)
MODE=demo
ASSET=$asset
MARKET=options
TRADING_ENABLED=false
FUTURES_PAPER_ENABLED=true
OPTIONS_TIMEFRAME=1h
STRATEGY_INSTANCE_ID=${asset,,}_options_1h
STATE_DIR=$STATE/${asset}_options_1h
EOF
        chmod 600 "$temp"
        mv -f "$temp" "$file"
    fi
done

# Make the mode/timeframe and wallet paths checkable before starting.
for asset in BTC ETH; do
    (
        set -a
        source "$LANES/${asset}_options_1h.env"
        set +a
        cd "$APP"
        "$APP/.venv/bin/python" - <<'PY'
from config import Config
cfg=Config.read()
assert cfg.market=="options" and cfg.mode=="demo" and not cfg.trading
assert cfg.options_timeframe=="1h" and cfg.options_bar_seconds==3600
assert cfg.state_dir.name==cfg.asset+"_options_1h"
print("OPTIONS_1H_CONFIG_VALIDATED",cfg.asset,flush=True)
PY
    )
done

# Specific immutable per-instance units override the existing generic
# delta-algo-demo@.service template for these TWO new names only. Their
# WorkingDirectory/ExecStart pin the sidecar release; existing bot units stay
# on $ROOT/current and do not need a restart.
mkdir -p "$HOME/.config/systemd/user"
for asset in BTC ETH; do
    unit_file="$HOME/.config/systemd/user/delta-algo-demo@${asset}_options_1h.service"
    if [[ -e "$unit_file" ]]; then
        fail "Existing service unit $unit_file requires inspection; not overwriting"
    fi
    cat > "$unit_file" <<EOF
[Unit]
Description=Delta Demo $asset 1H Options Paper (no exchange order writes)
[Service]
Type=simple
WorkingDirectory=$APP
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=$LANES/${asset}_options_1h.env
ExecStart=$APP/.venv/bin/python $APP/app.py run
Restart=on-failure
RestartSec=10
NoNewPrivileges=true
UMask=0077
TimeoutStopSec=20
[Install]
WantedBy=default.target
EOF
    chmod 644 "$unit_file"
done
systemctl --user daemon-reload

for asset in BTC ETH; do
    unit="delta-algo-demo@${asset}_options_1h.service"
    systemctl --user enable --now "$unit"
    systemctl --user is-active --quiet "$unit" || fail "$unit did not start"
    echo "STARTED_1H_OPTIONS_PAPER $unit"
done

# Observe the new service journals long enough to make failures visible; no
# need for an actual trade, only recent healthy market-data heartbeats.
python3 - "$ROOT/shared/state/demo" <<'PY'
from pathlib import Path
import sys,time,sqlite3,json
root=Path(sys.argv[1])
for asset in ("BTC","ETH"):
    file=root/(asset+"_options_1h")/"bot.sqlite3"
    deadline=time.monotonic()+45
    found=False
    while time.monotonic()<deadline:
        if file.exists():
            try:
                with sqlite3.connect(f"file:{file}?mode=ro",uri=True,timeout=2) as db:
                    row=db.execute("SELECT value FROM kv WHERE key='heartbeat'").fetchone()
                    state=db.execute("SELECT value FROM kv WHERE key='options_timeframe'").fetchone()
                    halt=db.execute("SELECT value FROM kv WHERE key='halted'").fetchone()
                    if state and json.loads(state[0])=="1h" and row:
                        h=json.loads(row[0])
                        age=time.time()-float(h.get("now",0))
                        if age<20 and h.get("trading_enabled") is False and h.get("options_timeframe")=="1h":
                            print("OPTIONS_1H_HEARTBEAT_HEALTHY",asset,"age_seconds",round(age,1),
                                  "halted",bool(json.loads(halt[0])) if halt else False,flush=True)
                            found=True
                            break
            except sqlite3.Error:
                pass
        time.sleep(2)
    if not found:
        print("OPTIONS_1H_HEARTBEAT_PENDING",asset,"check systemd journal; no false success",flush=True)
        sys.exit(5)
print("OPTIONS_1H_BOTH_PAPER_BOTS_VERIFIED",flush=True)
PY

for lane in BTC_futures_paper15m ETH_futures_paper15m BTC_futures ETH_futures BTC_options ETH_options BTC_options_1h ETH_options_1h; do
    status="$(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
    printf 'FINAL_SERVICE %s %s\n' "$lane" "$status"
    [[ "$status" == "active" ]] || fail "Service $lane not active"
done
dash="$(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
printf 'FINAL_SERVICE dashboard %s\n' "$dash"
[[ "$dash" == "active" ]] || fail "Dashboard not active"
printf 'NINE_SERVICE_ACTIVATION_SUCCESS release=%s\n' "$SHA"
