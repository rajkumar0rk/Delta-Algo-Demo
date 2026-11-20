#!/usr/bin/env bash
# Open ONLY TCP 80/443 on the local OS firewall for the read-only Caddy HTTPS
# dashboard. Preserve SSH, all eight trading bots, dashboard and all orders.
# Persist across reboot with a root-owned one-shot systemd unit.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
[[ -L "$ROOT/current" ]] || { echo "Application release missing"; exit 2; }
sudo -n true || { echo "Passwordless sudo unavailable"; exit 2; }
[[ "$(systemctl is-active caddy.service)" == "active" ]] || {
  echo "Caddy not running; refusing firewall change"; exit 2;
}
[[ "$(curl -fsS --max-time 5 http://127.0.0.1:8765/api/health | python3 -c 'import sys,json;print(json.load(sys.stdin).get("read_only"))')" == True ]] && true
# Use a second independent check so failures do not silently pass.
curl -fsS --max-time 5 http://127.0.0.1:8765/api/health | python3 -c 'import sys,json;d=json.load(sys.stdin);assert d["read_only"] is True'
ss -ltn '( sport = :80 or sport = :443 )' | grep -q ':443' || {
  echo "Caddy is not listening on HTTPS port"; exit 2;
}
# Private dashboard must never be exposed directly.
if ss -ltn '( sport = :8765 )' | tail -n +2 | grep -Ev '127\.0\.0\.1:8765[[:space:]]'; then
  echo "Dashboard port 8765 is not exclusively loopback"; exit 2;
fi

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
lanes=(BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m
       BTC_options ETH_options BTC_options_1h ETH_options_1h)
declare -A pids
for lane in "${lanes[@]}"; do
  u="delta-algo-demo@$lane.service"
  systemctl --user is-active --quiet "$u" || { echo "Bot unavailable: $lane";exit 3; }
  pids["$lane"]="$(systemctl --user show "$u" -p MainPID --value)"
done
dashboard_pid="$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)"
app_release="$(readlink -f "$ROOT/current")"

# This root-owned helper is deliberately immutable unless updated via an
# authenticated administrator, and idempotent on every OS reboot.
helper="$(mktemp)"
cat > "$helper" <<'ROOT_HELPER'
#!/usr/bin/env bash
set -Eeuo pipefail
# Allow only new inbound HTTP/HTTPS requests. All pre-existing SSH/trading
# and other firewall rules remain untouched, including terminal REJECT.
if ! /usr/sbin/iptables -C INPUT -p tcp -m conntrack --ctstate NEW -m multiport --dports 80,443 -j ACCEPT 2>/dev/null; then
  /usr/sbin/iptables -I INPUT 1 -p tcp -m conntrack --ctstate NEW -m multiport --dports 80,443 -j ACCEPT
fi
/usr/sbin/iptables -C INPUT -p tcp -m conntrack --ctstate NEW -m multiport --dports 80,443 -j ACCEPT
ROOT_HELPER
sudo -n install -o root -g root -m 0755 "$helper" /usr/local/sbin/delta-dashboard-allow-https-ingress
rm -f "$helper"

unit="$(mktemp)"
cat > "$unit" <<'SYSTEMD_UNIT'
[Unit]
Description=Allow TCP 80/443 for Delta Demo authenticated dashboard only
Documentation=https://github.com/rajkumar0rk/Delta-Algo-Demo
Before=caddy.service
After=network-pre.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/delta-dashboard-allow-https-ingress
RemainAfterExit=yes
NoNewPrivileges=false

[Install]
WantedBy=multi-user.target
SYSTEMD_UNIT
sudo -n install -o root -g root -m 0644 "$unit" /etc/systemd/system/delta-dashboard-https-ingress.service
rm -f "$unit"
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now delta-dashboard-https-ingress.service
sudo -n systemctl is-active --quiet delta-dashboard-https-ingress.service || {
  echo "HTTPS OS firewall persistence service failed";exit 4;
}
sudo -n iptables -C INPUT -p tcp -m conntrack --ctstate NEW -m multiport --dports 80,443 -j ACCEPT
echo "OS_FIREWALL_HTTPS_80_443_ACCEPTED=yes"
echo "OS_FIREWALL_BOOT_PERSISTENT=yes"
# Verify all trading processes survived EXACTLY unchanged.
for lane in "${lanes[@]}"; do
  u="delta-algo-demo@$lane.service"
  systemctl --user is-active --quiet "$u" || { echo "Unexpected offline bot: $lane";exit 5; }
  current_pid="$(systemctl --user show "$u" -p MainPID --value)"
  [[ "$current_pid" == "${pids[$lane]}" ]] || {
      echo "Unexpected bot PID change: $lane";exit 5;
  }
done
[[ "$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)" == "$dashboard_pid" ]] || {
  echo "Dashboard process changed unexpectedly";exit 5;
}
[[ "$(readlink -f "$ROOT/current")" == "$app_release" ]] || {
  echo "Trading application release changed unexpectedly";exit 5;
}
echo "ALL_EIGHT_BOTS_UNCHANGED=yes"
echo "DASHBOARD_PROCESS_UNCHANGED=yes"
echo "CURRENT_RELEASE_UNCHANGED=yes"
echo "LOCAL_DASHBOARD_8765_REMAINS_PRIVATE=yes"
echo "LOCAL_HTTPS_INGRESS_REPAIR_COMPLETE"
