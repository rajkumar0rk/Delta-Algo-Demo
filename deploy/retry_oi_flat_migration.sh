#!/usr/bin/env bash
# One-shot timer job, paper-only. Never stops the OI service with a position.
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
UNIT=delta-algo-demo-BTC-OI-EXPANSION-R6-FROZEN.service
STATE="$ROOT/shared/state/demo/BTC-OI-EXPANSION-R6-FROZEN/version_c.sqlite3"
DROP="$HOME/.config/systemd/user/$UNIT.d/99-resilient-public.conf"
TIMER=delta-algo-demo-oi-flat-migration.timer
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.oi_flat_migration.lock";flock -n 9 || exit 0
if [[ -f "$DROP" ]];then
 if "$PY" - "$STATE" <<'PY'
import json,sqlite3,sys,time
with sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True,timeout=2) as c:
    h=json.loads(c.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    assert h.get("shared_oi_rest") is True and h.get("book_verified") is True
    assert h.get("trading_enabled") is False and 0<=time.time()-h["now"]<15
print("OI_FINAL_MIGRATION_VERIFIED")
PY
 then systemctl --user disable --now "$TIMER" || true;exit 0;fi
 echo "OI_CONFIGURED_BUT_HEALTH_UNVERIFIED"
 exit 0
fi
if ! systemctl --user is-active --quiet "$UNIT";then echo "OI_RETRY_SKIP inactive";exit 0;fi
if ! "$PY" - "$STATE" <<'PY'
import json,sqlite3,sys,time
with sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True,timeout=2) as c:
    s=json.loads(c.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
    h=json.loads(c.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    assert s["profile"]=="BTC-OI-EXPANSION-R6-FROZEN" and h["trading_enabled"] is False
    assert h["market_data_status"]=="healthy" and 0<=time.time()-h["now"]<=10
    print("OI_FLAT_GUARD",{"position_open":bool(s.get("position")),"pending":bool(s.get("pending"))})
    raise SystemExit(1 if s.get("position") or s.get("pending") else 0)
PY
then echo "OI_RETRY_SKIP open_or_unverified";exit 0;fi
if ! DELTA_OI_ONLY=1 bash "$ROOT/releases/$SHA/deploy/activate_remaining_public_feed.sh" "$SHA";then
  # Deployment failure is not treated as a successful migration. Avoid
  # repeatedly restarting the strategy on persistent incompatibility.
  systemctl --user disable --now "$TIMER" || true
  echo "OI_MIGRATION_REQUIRES_INSPECTION";exit 5
fi
if [[ -f "$DROP" ]];then
  systemctl --user disable --now "$TIMER" || true
  echo "OI_FINAL_MIGRATION_VERIFIED"
else
  echo "OI_RETRY_SKIP state_changed_before_stop"
fi
