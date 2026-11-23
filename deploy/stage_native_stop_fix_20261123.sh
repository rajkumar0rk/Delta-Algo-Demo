#!/usr/bin/env bash
# Stage and test immutable candidate ONLY. Must not touch active bot processes.
set -Eeuo pipefail
umask 077
SHA="${1:?full commit SHA}"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
CURRENT="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/native-stop-fix/$SHA/vps-btc-ema-st"
test -x "$CURRENT/.venv/bin/python" || { echo "STOPFIX_STAGE_BLOCKED=python_missing"; exit 3; }
test -f "$STAGE/bot.py" || { echo "STOPFIX_STAGE_BLOCKED=source_missing"; exit 3; }
test ! -e "$STAGE/state" && test ! -e "$STAGE/.env" || {
  echo "STOPFIX_STAGE_BLOCKED=unexpected_stage_state"; exit 3;
}
ln -s "$CURRENT/.venv" "$STAGE/.venv"
cd "$STAGE"
"$CURRENT/.venv/bin/python" -m compileall -q .
"$CURRENT/.venv/bin/python" -m pytest -q tests
PYTHONPATH="$STAGE" "$CURRENT/.venv/bin/python" - <<'PY'
import inspect
from bot import Bot
src=inspect.getsource(Bot.manage_stop)
assert "immediate_execution_stop_order" in src
assert "self.demo_execution_snapshot()" in src
assert "verified_amendment_status" in src
assert "self.emergency_close" in src
assert "stop_amendment_backoff_until" in src
print("STOPFIX_STAGE_CORE_GUARDS_VERIFIED")
PY
ln -s "$ROOT/shared/.env" "$STAGE/.env"
ln -s "$ROOT/shared/state" "$STAGE/state"
ln -s "$ROOT/shared/lane-env" "$STAGE/lane-env"
echo "STOPFIX_STAGE_READY=$SHA"
echo "STOPFIX_ACTIVE_SERVICE_CHANGES=NONE"
echo "STOPFIX_EXCHANGE_ORDER_WRITES=NONE"
echo "STOPFIX_CURRENT_SYMLINK_UNCHANGED=YES"
