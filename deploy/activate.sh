#!/usr/bin/env bash
# Immutable release activation. It never starts or restarts order-writing bots.
set -Eeuo pipefail
umask 077
SHA="$1"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "Expected 40-character commit SHA"; exit 2; }
ROOT="$HOME/delta-algo-demo"
RELEASE="$ROOT/releases/$SHA"
APP="$RELEASE/vps-btc-ema-st"
[[ -f "$APP/app.py" && -f "$APP/.env.example" ]] || { echo "Incomplete release"; exit 2; }
if [[ -z "$(printenv XDG_RUNTIME_DIR || true)" ]]; then export XDG_RUNTIME_DIR="/run/user/$(id -u)"; fi
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -S "$XDG_RUNTIME_DIR/bus" ]] || {
  echo "User systemd bus missing. On VPS: sudo loginctl enable-linger $(id -un)"; exit 2;
}
mkdir -p "$ROOT/shared/state" "$ROOT/shared/lane-env" "$HOME/.config/systemd/user"
chmod 700 "$ROOT" "$ROOT/shared" "$ROOT/shared/state" "$ROOT/shared/lane-env"
if [[ ! -f "$ROOT/shared/.env" ]]; then
  cp "$APP/.env.example" "$ROOT/shared/.env"
  chmod 600 "$ROOT/shared/.env"
  echo "Created shared demo-only config (no API keys)"
fi
if grep -Eq '^MODE=[[:space:]]*live' "$ROOT/shared/.env"; then
  echo "Delta-Algo-Demo refuses MODE=live in shared .env"; exit 2
fi
for lane in BTC_futures ETH_futures BTC_options ETH_options; do
  dest="$ROOT/shared/lane-env/$lane.env"
  if [[ ! -f "$dest" ]]; then
    asset="$(echo "$lane" | cut -d_ -f1)"
    market="$(echo "$lane" | cut -d_ -f2)"
    cat > "$dest" <<EOF
MODE=demo
ASSET=$asset
MARKET=$market
TRADING_ENABLED=false
FUTURES_PAPER_ENABLED=true
STATE_DIR=
EOF
    chmod 600 "$dest"
  fi
  if grep -Eq '^MODE=[[:space:]]*live' "$dest"; then
    echo "Refusing MODE=live in $dest"; exit 2
  fi
done
for name in .env lane-env state; do
  dest="$APP/$name"
  if [[ -e "$dest" && ! -L "$dest" ]]; then
    echo "Unexpected real $dest; refusing to overwrite"; exit 2
  fi
  ln -sfn "$ROOT/shared/$name" "$dest"
done
if [[ ! -x "$APP/.venv/bin/python" ]]; then python3 -m venv "$APP/.venv"; fi
"$APP/.venv/bin/python" -m pip install --disable-pip-version-check -q -r "$APP/requirements.txt"
(
  cd "$APP"
  "$APP/.venv/bin/python" -m compileall -q .
  "$APP/.venv/bin/python" -m pytest tests/ -q
)
bash "$RELEASE/deploy/preflight.sh"

cat > "$HOME/.config/systemd/user/delta-algo-demo@.service" <<EOF
[Unit]
Description=Delta Algo Demo %i futures / options paper
[Service]
Type=simple
WorkingDirectory=$ROOT/current/vps-btc-ema-st
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=$ROOT/shared/lane-env/%i.env
ExecStart=$ROOT/current/vps-btc-ema-st/.venv/bin/python $ROOT/current/vps-btc-ema-st/app.py run
Restart=no
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
TimeoutStopSec=20
[Install]
WantedBy=default.target
EOF
cat > "$HOME/.config/systemd/user/delta-algo-demo-dashboard.service" <<EOF
[Unit]
Description=Delta Algo Demo read-only loopback dashboard
[Service]
Type=simple
WorkingDirectory=$ROOT/current/vps-btc-ema-st
Environment=PYTHONUNBUFFERED=1
Environment=MODE=demo
ExecStart=$ROOT/current/vps-btc-ema-st/.venv/bin/python $ROOT/current/vps-btc-ema-st/app.py serve
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
[Install]
WantedBy=default.target
EOF
chmod 644 "$HOME/.config/systemd/user/delta-algo-demo@.service" \
          "$HOME/.config/systemd/user/delta-algo-demo-dashboard.service"
PREVIOUS=""
if [[ -L "$ROOT/current" ]]; then PREVIOUS="$(readlink -f "$ROOT/current")"; fi
ln -sfn "$RELEASE" "$ROOT/current.next"
mv -Tf "$ROOT/current.next" "$ROOT/current"
if ! systemctl --user daemon-reload || \
   ! systemctl --user enable --now delta-algo-demo-dashboard.service || \
   ! systemctl --user restart delta-algo-demo-dashboard.service; then
  echo "Dashboard start failed; rolling back release pointer" >&2
  if [[ -n "$PREVIOUS" ]]; then
    ln -sfn "$PREVIOUS" "$ROOT/current.next"
    mv -Tf "$ROOT/current.next" "$ROOT/current"
    systemctl --user restart delta-algo-demo-dashboard.service || true
  else rm -f "$ROOT/current"; fi
  exit 1
fi
# Verify the application API, not just systemd process status, before success.
HEALTHY=false
for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  if curl -fsS --max-time 3 http://127.0.0.1:8765/api/compare >/dev/null 2>&1; then
    HEALTHY=true
    break
  fi
  sleep 1
done
if [[ "$HEALTHY" != true ]]; then
  echo "New dashboard failed local API smoke check; rolling back release" >&2
  if [[ -n "$PREVIOUS" ]]; then
    ln -sfn "$PREVIOUS" "$ROOT/current.next"
    mv -Tf "$ROOT/current.next" "$ROOT/current"
    systemctl --user restart delta-algo-demo-dashboard.service || true
  else
    systemctl --user stop delta-algo-demo-dashboard.service || true
    rm -f "$ROOT/current"
  fi
  exit 1
fi
echo "DEPLOYMENT SUCCESS: $SHA"
echo "APP: $ROOT/current/vps-btc-ema-st"
echo "CONFIG: $ROOT/shared/.env ; $ROOT/shared/lane-env (persistent)"
echo "STATE: $ROOT/shared/state (not overwritten)"
echo "DASHBOARD: loopback 127.0.0.1:8765 (via SSH tunnel)"
echo "BOT SERVICES: not started or restarted by deploy. Inspect exchange before manually starting them."
