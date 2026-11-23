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
"$PY" -m compileall -q .
"$PY" -m pytest -q tests/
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
