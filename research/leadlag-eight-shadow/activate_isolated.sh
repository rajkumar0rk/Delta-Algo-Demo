#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
source_dir="$1"
if [[ ! -d "$HOME/delta-algo-demo" ]]; then echo "expected bot VPS not confirmed"; exit 2; fi
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
units="$HOME/.config/systemd/user"
unit=delta-leadlag-eight-shadow.service
root="$HOME/delta-algo-demo/research/leadlag-eight-shadow"
state="$root/state"
if [[ -e "$units/$unit" || -e "$root" ]]; then echo "Refused to overwrite existing shadow install"; exit 2; fi
if systemctl --user is-active --quiet "$unit"; then echo "Refused to replace running shadow";exit 2;fi
limit_resources() {
  python3 - "$1" <<'PY'
from pathlib import Path
import os,shutil,sys
p={x.split(':')[0]:int(x.split()[1]) for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')}
available=p['MemAvailable']/1024
cores=len(os.sched_getaffinity(0));load=os.getloadavg()[0]
disk=shutil.disk_usage(Path.home()).free
stage=sys.argv[1]
if available<(256 if stage=='preflight' else 180) or disk<1024**3 or load>cores*2.0:
    raise SystemExit(f'Shadow {stage} failed resource guard: {available:.0f} MiB free, load {load:.2f} across {cores} CPU(s)')
print(f'SHADOW_HEADROOM {stage} mem_available_mib={available:.0f} load={load:.2f} cores={cores}')
PY
}
snapshot() {
  systemctl --user list-units --all --type=service --plain --no-legend |
  awk '$1 !~ /^(delta-leadlag-eight-shadow|run-).*\.service$/ && $1 ~ /^(delta|binance|btc|eth)/ {print $1}' | sort |
  while read -r srv; do
    printf '%s:' "$srv"; systemctl --user show -p MainPID -p ActiveState -p SubState "$srv" | tr '\n' ' '; echo
  done
}
check_health() {
 python3 - "$1" <<'PY'
import json,sys,time
x=json.load(open(sys.argv[1]))
assert not x['live_order_endpoints'] and not x['capture_raw_quotes'] and x['stopped'] and x['delta_source']=='existing_local_relay'
print('SHADOW_DIAGNOSTICS '+json.dumps({'ticks':x['ticks'],'late_loops':x['late_loops'],'age':round(time.time()-x['updated_epoch'],2),'feeds':x['feeds'],'depth':x['depth_samples_retained']['bperp'],'trades':x['trade_samples_retained']},separators=(',',':')),flush=True)
assert time.time()-x['updated_epoch']<12 and x['ticks']>=100, 'canary clock or loop budget insufficient'
assert set(x['paper'])=={'bidask','momentum','unusual_gap','btc_eth','trade_imbalance','book_imbalance','spot_futures','multi_exchange'}
stale={k:f['age_seconds'] for k,f in x['feeds'].items() if f['age_seconds'] is None or f['age_seconds']>(12 if k=='fx' else 3)}
if stale:raise SystemExit(f'No activation: missing/stale public feeds {stale}')
assert x['depth_samples_retained']['bperp']>=4 and x['trade_samples_retained']['bperp']>=4
assert all(x['trade_samples_retained'][a]>=1 for a in ('delta_btc','delta_eth'))
assert x['late_loops']<=max(4,x['ticks']//20),x['late_loops']
print('SHADOW_PUBLIC_SMOKE_OK lanes=8 feed_count=6 live_orders=no recorder=no',flush=True)
PY
}
fleet_health() {
  python3 - "$1" <<'PY'
import json,sys,time,urllib.request
stage=sys.argv[1]
failures=0
for _ in range(3):
    samples={}
    for port in (8774,8775):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=1.5) as f:d=json.load(f)
            c=d.get('connected') or {}
            loop=d.get('loop_age_s');book=d.get('binance_book_age_s')
            ok=c.get('binance_book') is True and c.get('delta') is True and isinstance(loop,(int,float)) and 0<=loop<=.25 and isinstance(book,(int,float)) and 0<=book<=2
            samples[port]={'ok':ok,'loop_age_s':loop,'binance_book_age_s':book}
        except (OSError,ValueError,TypeError) as e:
            samples[port]={'ok':False,'reason':type(e).__name__}
    if any(not x['ok'] for x in samples.values()):failures+=1
    print('EXISTING_PAPER_FEED_CHECK '+stage+' '+json.dumps(samples,separators=(',',':')),flush=True)
    time.sleep(1)
if failures:raise SystemExit('Existing BTC/ETH feed or loop was not consistently fresh; shadow not retained')
PY
}
before="$(snapshot)"
if [[ "$before" != *delta* || "$before" != *ActiveState=active* ]]; then echo 'Existing active fleet not verified';exit 2;fi
limit_resources preflight
fleet_health before_canary
installed=0
finish() {
  rc=$?
  if [[ "$rc" != 0 && "$installed" == 1 ]]; then
    systemctl --user disable --now "$unit" >/dev/null 2>&1 || true
    rm -f -- "$units/$unit"
    systemctl --user daemon-reload || true
  fi
  if [[ "$rc" != 0 && "$made_root" == 1 ]]; then rm -rf -- "$root"; fi
  exit "$rc"
}
made_root=0
trap finish EXIT
mkdir -p "$HOME/delta-algo-demo/research"
mkdir "$root"; made_root=1
install -d -m0700 "$root/canary" "$state"
for src in service.py feeds.py signals_a.py signals_b.py README.md; do install -m0600 "$source_dir/$src" "$root/$src"; done
nice -n 16 python3 -m venv "$root/venv"
nice -n 16 "$root/venv/bin/python" -m pip install --quiet --disable-pip-version-check --no-cache-dir --timeout 8 --retries 1 'websockets==16.0'
systemd-run --user --quiet --collect --wait --pipe -p Nice=15 -p CPUQuota=10% -p MemoryMax=96M -p RuntimeMaxSec=85s -p NoNewPrivileges=yes --setenv=LL8_DELTA_REUSE_ONLY=1 \
  "$root/venv/bin/python" -B "$root/service.py" --state-dir "$root/canary" --duration 60 </dev/null
check_health "$root/canary/health.json"
[[ "$(snapshot)" == "$before" ]] || { echo 'An existing service state changed during canary; not enabling shadow';exit 2; }
limit_resources after_canary
fleet_health after_canary
install -d -m0700 "$units"
cat > "$root/delta-leadlag-eight-shadow.service" <<'UNIT'
[Unit]
Description=Eight independent Delta Lead-Lag paper strategies, no order access
StartLimitIntervalSec=180
StartLimitBurst=3
[Service]
Type=simple
Environment=LL8_DELTA_REUSE_ONLY=1
ExecStart=%h/delta-algo-demo/research/leadlag-eight-shadow/venv/bin/python -B %h/delta-algo-demo/research/leadlag-eight-shadow/service.py --state-dir %h/delta-algo-demo/research/leadlag-eight-shadow/state
UMask=0077
NoNewPrivileges=yes
Nice=15
CPUQuota=10%
MemoryMax=96M
Restart=on-failure
RestartSec=15
[Install]
WantedBy=default.target
UNIT
systemd-analyze --user verify "$root/delta-leadlag-eight-shadow.service"
install -m0600 "$root/delta-leadlag-eight-shadow.service" "$units/$unit";installed=1
systemctl --user daemon-reload
systemctl --user enable --now "$unit"
sleep 5
systemctl --user is-active --quiet "$unit"
[[ "$(snapshot)" == "$before" ]] || { echo 'Existing service state changed; rolling back only shadow';exit 2; }
python3 - "$state/health.json" <<'PY'
import json,sys
x=json.load(open(sys.argv[1]))
assert x['mode']=='isolated_paper_public_only' and not x['live_order_endpoints'] and not x['stopped'] and len(x['paper'])==8
PY
fleet_health after_shadow_start
[[ "$(snapshot)" == "$before" ]] || exit 2
echo 'LEADLAG_EIGHT_SHADOW_ACTIVE existing_service_fingerprints_unchanged=yes lanes=8 no_live_orders=yes dashboard_unchanged=yes'
