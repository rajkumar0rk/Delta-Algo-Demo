#!/usr/bin/env bash
# Stop deployment when live/demo order runners or ambiguous trade journals exist.
set -Eeuo pipefail
ROOT="$HOME/delta-algo-demo"
if [[ -z "$(printenv XDG_RUNTIME_DIR || true)" ]]; then export XDG_RUNTIME_DIR="/run/user/$(id -u)"; fi
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
fail(){ echo "DEPLOY BLOCKED: $*" >&2; exit 1; }
# Enumerate EVERY instance, including future account-isolated multi-bot lanes.
# The previous hard-coded 4-unit check could silently miss second ETH bots.
for unit in $(systemctl --user list-units --type=service --state=active \
    'delta-algo-demo@*.service' --no-legend --no-pager 2>/dev/null | awk '{print $1}'); do
  fail "$unit is active. Preserve positions and stops; do not switch release under a running bot."
done
for lane in BTC_futures ETH_futures BTC_options ETH_options; do
  if systemctl is-active --quiet "ema-st@$lane.service" 2>/dev/null; then
    fail "old ema-st@$lane bot is active in BTC-Analysis; never run two copies."
  fi
done
python3 - "$ROOT" <<'PY'
import json,sqlite3,sys
from pathlib import Path
root=Path(sys.argv[1])
for db in sorted((root/"shared"/"state").glob("*/*/bot.sqlite3")):
    try:
        cx=sqlite3.connect(f"file:{db}?mode=ro",uri=True,timeout=5)
        try:
            active=[]
            for key in ("active","pending","exit_pending"):
                row=cx.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
                if row and json.loads(row[0]):active.append(key)
            unknown=cx.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
            if active or unknown:
                raise RuntimeError(f"{db}: active journal {active}; unknown order intents {unknown}")
        finally:cx.close()
    except (sqlite3.Error,ValueError,RuntimeError) as exc:
        raise SystemExit(f"DEPLOY BLOCKED: inspect journal and exchange; {exc}")
print("Local order journals have no recorded active or unresolved trade.")
PY
if [[ -e "$ROOT/current" && ! -L "$ROOT/current" ]]; then
  fail "$ROOT/current is not a symlink; refusing overwrite"
fi
echo "Journal preflight passed. User must also confirm DEMO exchange positions and orders are flat."
