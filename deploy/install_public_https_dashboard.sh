#!/usr/bin/env bash
# Provision HTTPS + Caddy Basic Auth in front of the EXISTING dashboard
# at 127.0.0.1:8765. Does not modify/restart ANY trading bot or dashboard.
# Requires the OCI VCN to allow TCP 80/443 for public ACME IP validation.
set -Eeuo pipefail
umask 077
IP="${1:?Pass verified Oracle public IPv4 address}"
[[ "$IP" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "Invalid public IPv4 address"; exit 2; }
python3 - "$IP" <<'PY'
import ipaddress,sys
a=ipaddress.ip_address(sys.argv[1])
if a.version!=4 or not a.is_global:
    raise SystemExit("Refusing to expose a private/non-global IP")
PY
USER_NAME="dashboard"
ROOT="$HOME/delta-algo-demo"
[[ -L "$ROOT/current" ]] || { echo "Original bot release not found"; exit 2; }
sudo -n true || { echo "Passwordless sudo required"; exit 2; }
[[ "$(curl -fsS --max-time 5 http://127.0.0.1:8765/api/health | python3 -c 'import sys,json;print(json.load(sys.stdin).get("read_only"))')" == "True" ]] || {
    echo "Dashboard is not running as read-only on localhost"; exit 3;
}
if ss -ltn '( sport = :8765 )' | tail -n +2 | grep -Ev '[[:space:]]127\.0\.0\.1:8765[[:space:]]'; then
    echo "SECURITY_BLOCKED: dashboard is not exclusively localhost bound";exit 3
fi
if ! command -v openssl >/dev/null; then echo "openssl required"; exit 2; fi

# Confirm the instance actually owns this public IP. OCI private network
# interfaces will often show private IPs, so use authenticated instance metadata.
metadata="$(curl -fsS --max-time 5 -H 'Authorization: Bearer Oracle' \
    http://169.254.169.254/opc/v2/vnics/ 2>/dev/null || true)"
if [[ -n "$metadata" ]]; then
    # Oracle metadata often provides the authoritative public IP despite a
    # private interface IP inside the VM. Refuse a mismatched target address.
    observed="$(python3 -c '
import json,sys
try:
    data=json.load(sys.stdin)
    print(" ".join(str(x["publicIp"]) for x in data
          if isinstance(x,dict) and x.get("publicIp")))
except (ValueError,TypeError): print("")
' <<< "$metadata")"
    if [[ -n "$observed" && " $observed " != *" $IP "* ]]; then
        echo "VPS public-IP mismatch: refusing to issue a certificate for another host"
        exit 3
    fi
fi
# If OCI metadata is unavailable, the GitHub deployment SSH target and
# explicit public IPv4 supplied by the user remain authoritative.

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[[ -S "$XDG_RUNTIME_DIR/bus" ]] || { echo "User systemd bus absent"; exit 2; }
lanes=(BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m
       BTC_options ETH_options BTC_options_1h ETH_options_1h)
declare -A original_pids
for lane in "${lanes[@]}"; do
    unit="delta-algo-demo@$lane.service"
    systemctl --user is-active --quiet "$unit" || {
       echo "Refusing HTTPS rollout while $unit is not running"; exit 4;
    }
    original_pids["$lane"]="$(systemctl --user show "$unit" -p MainPID --value)"
done
current_release="$(readlink -f "$ROOT/current")"
dashboard_pid="$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)"
echo "READ_ONLY_DASHBOARD_CONFIRMED; 8 trading bots protected; no bot restart planned"

# Precheck TCP listeners. Never interfere with other HTTP services.
if ss -ltn '( sport = :80 or sport = :443 )' | grep -qE 'LISTEN'; then
   if ! systemctl is-active --quiet caddy.service; then
       echo "Ports 80/443 occupied by a service other than active Caddy; refusing takeover"
       exit 4
   fi
   [[ -f /etc/caddy/Caddyfile ]] || exit 4
   grep -Fq '# Managed: Delta Demo public read-only dashboard' /etc/caddy/Caddyfile || {
       echo "Existing Caddy is not managed by this deployment; refusing config overwrite"; exit 4;
   }
fi

# Official, signed Caddy APT repository. Preflight checked no prior reverse proxy.
if ! command -v caddy >/dev/null; then
    echo "INSTALL_CADDY_FROM_OFFICIAL_SIGNED_APT"
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
         debian-keyring debian-archive-keyring apt-transport-https ca-certificates curl gnupg
    key="$(mktemp)"
    list="$(mktemp)"
    trap 'rm -f "$key" "$list"' EXIT
    curl --proto '=https' --tlsv1.2 -fsSL --retry 2 \
         'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' -o "$key"
    curl --proto '=https' --tlsv1.2 -fsSL --retry 2 \
         'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' -o "$list"
    sudo -n gpg --batch --yes --dearmor \
         -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg "$key"
    sudo -n install -m 0644 "$list" /etc/apt/sources.list.d/caddy-stable.list
    sudo -n chmod 0644 /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    sudo -n apt-get update -qq
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends caddy
    # Packages may start their own default Caddy welcome page; remove it
    # before installing a reverse proxy. Never changes user bot units.
    sudo -n systemctl stop caddy.service || true
fi

v="$(caddy version | head -n 1)"
echo "CADDY_VERSION=$v"
ver="$(printf '%s\n' "$v" | grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 | tr -d v)"
[[ -n "$ver" ]] || { echo "Could not parse Caddy version"; exit 5; }
first="$(printf '%s\n' 2.11.4 "$ver" | sort -V | head -n 1)"
[[ "$first" == "2.11.4" ]] || { echo "Caddy >=2.11.4 needed for IP shortlived certs"; exit 5; }

if [[ -f /etc/caddy/Caddyfile ]] && ! grep -Fq '# Managed: Delta Demo public read-only dashboard' /etc/caddy/Caddyfile; then
    # Preserve original vendor config, but never overwrite a custom existing
    # web service. On first installation vendor defaults are acceptable.
    if [[ "$(sed '/^[[:space:]]*#/d;/^[[:space:]]*$/d' /etc/caddy/Caddyfile | head -n 1 | tr -d '[:space:]')" != ":80{" ]]; then
       echo "Existing custom Caddyfile detected: refusing takeover";exit 5
    fi
    sudo -n cp -p /etc/caddy/Caddyfile /etc/caddy/Caddyfile.before-delta-dashboard
fi
sudo -n install -d -o root -g caddy -m 0750 /etc/caddy
credentials="/etc/caddy/delta-demo-dashboard-login.txt"
if sudo -n test -f "$credentials"; then
    pass="$(sudo -n sed -n 's/^password=//p' "$credentials" | head -n 1)"
    [[ -n "$pass" ]] || { echo "Saved login file is empty"; exit 5; }
else
    pass="$(openssl rand -hex 24)"
    tmp="$(mktemp)"
    printf 'username=%s\npassword=%s\n' "$USER_NAME" "$pass" > "$tmp"
    sudo -n install -o root -g root -m 0600 "$tmp" "$credentials"
    rm -f "$tmp"
fi
hash="$(caddy hash-password --algorithm bcrypt --plaintext "$pass")"
[[ "$hash" == \$2* ]] || { echo "Bcrypt hash failed"; exit 5; }
tmpcfg="$(mktemp)"
cat > "$tmpcfg" <<EOF
# Managed: Delta Demo public read-only dashboard
# Caddy uses Let's Encrypt's IP-capable shortlived ACME profile.
# The only upstream is the original localhost dashboard; all paths require auth.
{
    admin off
}
https://$IP {
    tls {
        issuer acme {
            profile shortlived
        }
    }
    basic_auth {
        $USER_NAME $hash
    }
    header {
        X-Content-Type-Options nosniff
        X-Frame-Options DENY
        Referrer-Policy no-referrer
        Strict-Transport-Security "max-age=31536000"
        Cache-Control "no-store"
        -Server
    }
    reverse_proxy 127.0.0.1:8765
}
EOF
sudo -n caddy validate --config "$tmpcfg" --adapter caddyfile >/dev/null
sudo -n install -o root -g caddy -m 0640 "$tmpcfg" /etc/caddy/Caddyfile
rm -f "$tmpcfg"
sudo -n systemctl enable --now caddy.service
sudo -n systemctl is-active --quiet caddy.service || { echo "Caddy HTTPS service did not start"; exit 6; }

# Password is NEVER printed in workflow output. Test using local curl config
# rather than passing password as an argv argument.
authcfg="$(mktemp)"
printf 'user = "%s:%s"\n' "$USER_NAME" "$pass" > "$authcfg"
chmod 0600 "$authcfg"
trap 'rm -f "$authcfg"' EXIT

# TLS may take minutes to obtain a CA-issued cert if OCI ports are not open.
# Never bypass TLS certificate validation when claiming trusted HTTPS.
trusted=false
for attempt in $(seq 1 12); do
    status="$(curl --silent --show-error --max-time 5 --resolve "$IP:443:127.0.0.1" \
       -o /dev/null -w '%{http_code}' "https://$IP/api/health" 2>/dev/null || true)"
    if [[ "$status" == "401" ]]; then trusted=true;break;fi
    sleep 4
done

# With/without credentials, the public reverse proxy must gate *all* data.
if [[ "$trusted" == true ]]; then
    authenticated="$(curl --silent --show-error --max-time 6 --config "$authcfg" \
        --resolve "$IP:443:127.0.0.1" -o /dev/null -w '%{http_code}' \
        "https://$IP/api/dashboard" || true)"
    [[ "$authenticated" == "200" ]] || {
        echo "SECURITY_BLOCKED: valid login did not retrieve dashboard through trusted TLS"; exit 6;
    }
    js_unauth="$(curl --silent --show-error --max-time 5 \
        --resolve "$IP:443:127.0.0.1" -o /dev/null -w '%{http_code}' \
        "https://$IP/dashboard.js" || true)"
    [[ "$js_unauth" == "401" ]] || {
        echo "SECURITY_BLOCKED: unauthenticated JavaScript route is public";exit 6;
    }
    echo "LOCAL_TLS_CERT_TRUSTED=yes AUTH_401_WITHOUT_LOGIN=yes AUTH_200_WITH_LOGIN=yes"
else
    echo "LOCAL_TLS_CERT_TRUSTED=no; OCI 80/443 ingress, IP issuance or renewal may be blocked"
    echo "NOT_PUBLIC_READY: Caddy will keep attempting ACME; do not bypass browser TLS warnings"
fi

# Strictly no bot or dashboard unit modifications, even on error.
for lane in "${lanes[@]}"; do
    unit="delta-algo-demo@$lane.service"
    systemctl --user is-active --quiet "$unit" || { echo "BOT_OFFLINE_AFTER_PROXY $lane"; exit 7; }
    now="$(systemctl --user show "$unit" -p MainPID --value)"
    [[ "$now" == "${original_pids[$lane]}" ]] || { echo "BOT_PID_CHANGED $lane"; exit 7; }
done
[[ "$(readlink -f "$ROOT/current")" == "$current_release" ]] || { echo "Bot release changed";exit 7; }
[[ "$(systemctl --user show delta-algo-demo-dashboard.service -p MainPID --value)" == "$dashboard_pid" ]] || { echo "Dashboard PID changed";exit 7; }
echo "BOTS_UNCHANGED=8/8; DASHBOARD_UNCHANGED=yes; CURRENT_BOT_RELEASE_UNCHANGED=yes"
echo "LOGIN_USERNAME=$USER_NAME; PASSWORD_SAVED_ONLY_ON_VPS=$credentials"
echo "TO_RETRIEVE_PASSWORD: ssh to VPS once, run: sudo cat $credentials"
echo "HTTPS_PUBLIC_URL=https://$IP"
echo "PUBLIC_HTTPS_INSTALL_COMPLETE_TRUSTED_TLS=$trusted"
