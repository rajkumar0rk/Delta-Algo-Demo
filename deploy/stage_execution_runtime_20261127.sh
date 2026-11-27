#!/usr/bin/env bash
# STAGE ONLY. No active bot service/systemd changes; no order commands.
set -Eeuo pipefail
umask 077
SHA="${1:?expected full commit sha}"
[[ "$SHA" =~ ^[a-f0-9]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/operations-v4/$SHA/vps-btc-ema-st"
PY="$CURRENT/.venv/bin/python"
[[ -L "$ROOT/current" && -x "$PY" && -f "$STAGE/bot.py" &&
   -f "$STAGE/operational_assurance.py" && -f "$STAGE/wallet_audit.py" ]] || {
  echo "V4_STAGE_BLOCKED=source_or_python_missing"; exit 3; }
[[ ! -e "$STAGE/state" && ! -e "$STAGE/.env" ]] || {
  echo "V4_STAGE_BLOCKED=unexpected_candidate_state";exit 3; }
ln -s "$CURRENT/.venv" "$STAGE/.venv"
cd "$STAGE"
# Isolated dependency installation, never mutate the shared running venv.
"$PY" -m pip install --disable-pip-version-check --no-deps --target "$STAGE" "websocket-client>=1.8,<2"
"$PY" -m compileall -q .
MODE=demo TRADING_ENABLED=false "$PY" -m pytest -q tests/
PYTHONPATH="$STAGE" "$PY" - <<'PY'
from bot import Bot
from delta import Delta
from wallet_audit import sync_wallet_transactions
from operational_assurance import lane_assurance
import inspect
assert "native_stop_verification" in inspect.getsource(Bot.protect)
assert "wallet_transactions_page" in inspect.getsource(Delta)
assert "place_order" not in inspect.getsource(sync_wallet_transactions)
assert "Delta(" not in inspect.getsource(lane_assurance)
print("V4_STAGE_READONLY_ASSURANCE_SOURCE_VERIFIED",flush=True)
PY
# Public Demo mark probe: both symbols, no account credentials or orders.
PYTHONPATH="$STAGE" "$PY" - <<'PY'
import time,threading,statistics
from execution_runtime import DemoMarkFeed
feeds={s:DemoMarkFeed(s,threading.Event()) for s in ("BTCUSD","ETHUSD")}
start=time.time()
for feed in feeds.values():feed.start()
try:
    deadline=time.monotonic()+25
    while time.monotonic()<deadline:
        if all(len(feed.samples_between(start,time.time())[0])>=4 for feed in feeds.values()):break
        time.sleep(.25)
    for symbol,feed in feeds.items():
        rows,lost=feed.samples_between(start,time.time())
        gaps=[b[1]-a[1] for a,b in zip(rows,rows[1:])]
        current=feed.latest()
        print("EXECUTION_WS_PROBE",symbol,"samples="+str(len(rows)),
              "median_gap_s="+str(round(statistics.median(gaps),3) if gaps else None),
              "max_gap_s="+str(round(max(gaps),3) if gaps else None),
              "fresh="+str(bool(current)),"buffer_lost="+str(lost),flush=True)
        if len(rows)<4 or not current or lost:raise SystemExit("EXECUTION_WS_PROBE_FAILED="+symbol)
finally:
    for feed in feeds.values():feed.close()
PY
# Attach persistent paths *only* after passing tests. Do not open SQLite as
# writer during staging. Running bots retain their own state and locks.
ln -s "$ROOT/shared/.env" "$STAGE/.env"
ln -s "$ROOT/shared/state" "$STAGE/state"
ln -s "$ROOT/shared/lane-env" "$STAGE/lane-env"
echo "V4_STAGE_TESTS_PASSED=YES"
echo "V4_STAGE_READY_SHA=$SHA"
echo "V4_BOTS_CHANGED=NONE"
echo "V4_ORDER_WRITES=NONE"
echo "V4_SHARED_CURRENT_SYMLINK_CHANGED=NO"
