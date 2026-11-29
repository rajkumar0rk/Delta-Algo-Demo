#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";units="$HOME/.config/systemd/user";mkdir -p "$units"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
name=delta-algo-demo-oi-flat-migration
cat > "$units/$name.service.tmp" <<EOF
[Unit]
Description=Guarded one-time OI paper market data migration
[Service]
Type=oneshot
ExecStart=/bin/bash $ROOT/releases/$SHA/deploy/retry_oi_flat_migration.sh $SHA
Environment=TRADING_ENABLED=false
TimeoutStartSec=300
UMask=0077
EOF
cat > "$units/$name.timer.tmp" <<EOF
[Unit]
Description=Retry OI migration only when safely flat
[Timer]
OnBootSec=2min
OnUnitInactiveSec=5min
AccuracySec=15s
Unit=$name.service
[Install]
WantedBy=timers.target
EOF
for ext in service timer;do chmod 644 "$units/$name.$ext.tmp";mv "$units/$name.$ext.tmp" "$units/$name.$ext";done
systemctl --user daemon-reload
systemctl --user enable --now "$name.timer"
systemctl --user start "$name.service"
journalctl --user -u "$name.service" -n 10 --no-pager
echo "OI_SAFE_RETRY_INSTALLED"
