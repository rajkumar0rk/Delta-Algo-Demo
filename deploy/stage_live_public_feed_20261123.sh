#!/usr/bin/env bash
# STAGING ONLY: no orders, no bot service restarts, no symlink switch.
set -Eeuo pipefail
umask 077
sha="${1:?Expected full git SHA}"
[[ "$sha" =~ ^[a-f0-9]{40}$ ]] || exit 2
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
STAGE="$ROOT/shared/hybrid-public-feed/$sha/vps-btc-ema-st"
[[ -L "$ROOT/current" && -x "$APP/.venv/bin/python" ]] || {
  echo "HYBRID_STAGE_BLOCKED=existing_venv_missing"; exit 3;
}
[[ -f "$STAGE/app.py" && -f "$STAGE/public_market.py" ]] || {
  echo "HYBRID_STAGE_BLOCKED=source_incomplete"; exit 3;
}
# Do not attach persistent journal or credentials until after tests.
[[ ! -e "$STAGE/.env" && ! -e "$STAGE/state" ]] || {
  echo "HYBRID_STAGE_BLOCKED=unexpected_stage_contents"; exit 3;
}
ln -s "$APP/.venv" "$STAGE/.venv"
cd "$STAGE"
"$APP/.venv/bin/python" -m compileall -q .
"$APP/.venv/bin/python" -m pytest -q tests
# The isolated stage is a completely separate application directory.
# Attach *only* existing persistent resources via symlinks after tests.
ln -s "$ROOT/shared/.env" "$STAGE/.env"
ln -s "$ROOT/shared/state" "$STAGE/state"
ln -s "$ROOT/shared/lane-env" "$STAGE/lane-env"
PYTHONPATH="$STAGE" "$APP/.venv/bin/python" - <<'PY'
import time
from public_market import PublicMarket, validate_underlying,validate_futures_quote
api=PublicMarket()
for symbol in ("BTCUSD","ETHUSD"):
    response=api.ticker(symbol)
    last,mark,stamp=validate_underlying(response,symbol,15)
    _,_,q=validate_futures_quote(response,symbol,15,max_spread_pct=.30)
    print(f"HYBRID_PRODUCTION_PUBLIC_OK asset={symbol} ticker_age_s={time.time()-stamp:.1f} spread_pct={q['spread_pct']:.5f}",flush=True)
print("HYBRID_PUBLIC_READONLY_VERIFIED=YES")
PY
echo "HYBRID_STAGE_READY=$sha"
echo "HYBRID_LIVE_BOT_SERVICES_CHANGED=NO"
echo "HYBRID_DEMO_ORDERS_CHANGED=NO"
echo "HYBRID_CURRENT_RELEASE_SYMLINK_CHANGED=NO"
