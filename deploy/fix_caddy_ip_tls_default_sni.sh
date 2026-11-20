#!/usr/bin/env bash
# Safe public-IP HTTPS no-SNI Caddy fix. No trading bot or dashboard changes.
set -Eeuo pipefail
umask 077
IP=129.225.82.40
CONF=/etc/caddy/Caddyfile
UNIT=caddy.service
sudo -n true
systemctl is-active --quiet "$UNIT" || { echo "Caddy not active";exit 2; }
sudo -n grep -Fq '# Managed: Delta Demo public read-only dashboard' "$CONF" || {
    echo "Unexpected unmanaged Caddyfile";exit 2;
}
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
lanes=(BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m
       BTC_options ETH_options BTC_options_1h ETH_options_1h)
declare -A old
for lane in "${lanes[@]}"; do
    systemctl --user is-active --quiet "delta-algo-demo@$lane.service"
    old["$lane"]="$(systemctl --user show "delta-algo-demo@$lane.service" -p MainPID --value)"
done
dashboard_pid="$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)"
app="$(readlink -f "$HOME/delta-algo-demo/current")"
# The Caddyfile has a single existing global options block with 'admin off'.
# Modify only that block; retain bcrypt authentication, TLS issuer and upstream.
temporary="$(mktemp)"
sudo -n cat "$CONF" > "$temporary"
python3 - "$temporary" "$IP" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1]);ip=sys.argv[2];s=p.read_text()
if s.count("# Managed: Delta Demo public read-only dashboard")!=1:
    raise SystemExit("Unexpected Caddy configuration source")
if "default_sni "+ip in s:
    print("DEFAULT_SNI_ALREADY_PRESENT")
else:
    old="{\n    admin off\n}"
    if s.count(old)!=1:
        raise SystemExit("Caddy global options not in expected shape")
    s=s.replace(old,"{\n    admin off\n    default_sni "+ip+"\n}",1)
    p.write_text(s)
    print("DEFAULT_SNI_INSERTED_FOR_PUBLIC_IP")
if not all(x in s for x in ("basic_auth {","reverse_proxy 127.0.0.1:8765",
                            "profile shortlived","https://"+ip)):
    raise SystemExit("Protected TLS proxy settings changed unexpectedly")
PY
# The temporary file lives only in the current SSH session, contents include a
# bcrypt HASH, not the plaintext password. Never print it to logs.
sudo -n caddy validate --config "$temporary" --adapter caddyfile >/dev/null 2>&1 || {
   rm -f "$temporary"; echo "New Caddyfile failed validation; no changes";exit 3;
}
backup="/etc/caddy/Caddyfile.before-ip-default-sni-20261120"
if ! sudo -n test -e "$backup"; then
   sudo -n cp -p "$CONF" "$backup"
fi
sudo -n install -o root -g caddy -m 0640 "$temporary" "$CONF"
rm -f "$temporary"
if ! sudo -n systemctl restart "$UNIT"; then
    echo "Caddy failed to restart. Reverting only Caddyfile and Caddy." >&2
    sudo -n cp -p "$backup" "$CONF"
    sudo -n systemctl restart "$UNIT" || true
    exit 4
fi
systemctl is-active --quiet "$UNIT" || exit 4
echo "CADDY_DEFAULT_SNI_CONFIGURED=yes"
echo "CADDY_AUTH_AND_PRIVATE_UPSTREAM_PRESERVED=yes"
echo "CADDY_ONLY_RESTARTED=yes"
for lane in "${lanes[@]}"; do
  unit="delta-algo-demo@$lane.service"
  systemctl --user is-active --quiet "$unit"
  [[ "$(systemctl --user show "$unit" -p MainPID --value)" == "${old[$lane]}" ]] || {
    echo "Unexpected bot PID change $lane";exit 5;
  }
done
[[ "$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)" == "$dashboard_pid" ]]
[[ "$(readlink -f "$HOME/delta-algo-demo/current")" == "$app" ]]
echo "ALL_8_BOT_PIDS_UNCHANGED=yes"
echo "DASHBOARD_PID_UNCHANGED=yes"
echo "PRIVATE_APP_RELEASE_UNCHANGED=yes"
# Always leave certificate verification enabled, even for an internal probe.
echo "LOCAL_TRUSTED_TLS_UNAUTH_STATUS"
curl --silent --show-error --max-time 10 \
     --resolve "$IP:443:127.0.0.1" \
     --output /dev/null --write-out 'HTTP=%{http_code} VERIFY=%{ssl_verify_result}\n' \
     "https://$IP/api/dashboard" || true
echo "IP_TLS_SNI_FIX_APPLIED"
