#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
SHA="${1:?commit}";[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo";SRC="$ROOT/releases/$SHA/vps-btc-ema-st"
STAGE="$ROOT/shared/lead-lag/releases/$SHA";STATE="$ROOT/shared/lead-lag/state"
PY="$ROOT/current/vps-btc-ema-st/.venv/bin/python"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.lead_lag.lock";flock -n 9
available="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)"
[[ "$available" =~ ^[0-9]+$ && "$available" -ge 122880 ]] || { echo "LEAD_LAG_MEMORY_GUARD";exit 3; }
unit=delta-algo-demo-btc-lead-lag.service
mapfile -t existing < <(systemctl --user list-units --type=service --state=running --no-legend --plain 'delta-algo-demo*' | awk '{print $1}' | grep -v "^$unit$")
declare -A before
for u in "${existing[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
mkdir -p -m 700 "$STAGE" "$STATE"
cp "$SRC/"*.py "$STAGE/"
"$PY" -m pip install --disable-pip-version-check --target "$STAGE" 'aiohttp>=3.11,<4'
PYTHONPATH="$STAGE" "$PY" -c 'import lead_lag_service'
units="$HOME/.config/systemd/user";mkdir -p "$units";file="$units/$unit"
if [[ -f "$file" ]];then
  # Upgrade only the dedicated paper service and only when both journals are flat.
  grep -Fxq 'Environment=TRADING_ENABLED=false' "$file"
  grep -Fxq 'Environment=MODE=demo' "$file"
  prior="$(systemctl --user show "$unit" -p WorkingDirectory --value)"
  case "$prior" in "$ROOT"/shared/lead-lag/releases/*) ;; *) echo "LEAD_LAG_UNEXPECTED_RUNTIME";exit 3;; esac
  prior_sha="${prior##*/}"
  [[ "$prior_sha" =~ ^[a-f0-9]{40}$ && -f "$prior/lead_lag_service.py" ]]
  if [[ "$prior" != "$STAGE" ]];then
    flat() {
      "$PY" - "$STATE/lead_lag.sqlite3" <<'PY'
import json,sqlite3,sys
with sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True,timeout=5) as db:
    rows=db.execute("SELECT id,state FROM lanes").fetchall()
    if {r[0] for r in rows}!={"BTC-LEAD-LAG-1M","BTC-LEAD-LAG-L1"} or any(json.loads(r[1])["position"] is not None for r in rows):
        raise SystemExit("LEAD_LAG_UPGRADE_BLOCKED_OPEN_OR_UNKNOWN_POSITION")
print("LEAD_LAG_BOTH_JOURNALS_FLAT")
PY
    }
    flat
    grep -Fxq "WorkingDirectory=$prior" "$file"
    grep -Fxq "ExecStart=$PY $prior/lead_lag_service.py --state-dir $STATE" "$file"
    backup="$file.pre-$SHA"
    cp -p "$file" "$backup"
    systemctl --user stop "$unit"
    if ! flat;then
      systemctl --user start "$unit"
      echo "LEAD_LAG_UPGRADE_ABORTED_POSITION_CHANGED";exit 4
    fi
    # Preserve the exact existing unit, changing only its immutable release.
    if ! "$PY" - "$file" "$prior" "$STAGE" <<'PY'
import os,pathlib,sys
p=pathlib.Path(sys.argv[1]);old,new=sys.argv[2:]
s=p.read_text()
if s.count(old)!=2:raise SystemExit("unexpected unit paths")
tmp=p.with_suffix(".tmp");tmp.write_text(s.replace(old,new));tmp.chmod(p.stat().st_mode & 0o777);os.replace(tmp,p)
PY
    then systemctl --user start "$unit";exit 5;fi
    systemctl --user daemon-reload
    if ! systemctl --user start "$unit";then
      cp -p "$backup" "$file";systemctl --user daemon-reload;systemctl --user start "$unit";exit 5
    fi
    echo "LEAD_LAG_PAPER_RUNTIME_UPGRADED=$SHA"
  else
    echo "LEAD_LAG_EXISTING_UNIT_PRESERVED"
  fi
else
  [[ ! -e "$STATE/lead_lag.sqlite3" ]]
  cat > "$file.tmp" <<EOF
[Unit]
Description=BTC cross-exchange lead-lag two independent paper lanes
After=network-online.target
[Service]
Type=simple
WorkingDirectory=$STAGE
ExecStart=$PY $STAGE/lead_lag_service.py --state-dir $STATE
Environment=PYTHONUNBUFFERED=1
Environment=TRADING_ENABLED=false
Environment=MODE=demo
Environment=DELTA_RESILIENT_PUBLIC_FEED=1
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
UMask=0077
MemoryMax=128M
[Install]
WantedBy=default.target
EOF
  chmod 644 "$file.tmp";mv "$file.tmp" "$file"
fi
systemctl --user daemon-reload;systemctl --user enable --now "$unit"
ok=false
for n in $(seq 1 100);do
 if curl -fsS --max-time 3 http://127.0.0.1:8774/health | "$PY" -c 'import json,sys;d=json.load(sys.stdin);assert d["paper_only"] and not d["trading_enabled"] and len(d["lanes"])==2 and d["loop_age_s"]<2;assert all(d["connected"].values()) and d["completed_pairs"]>=1 and d["latest_live"] is not None;assert all(isinstance(d["market"].get(k),(int,float)) and 0<=d["market"][k]<=limit for k,limit in (("quote_age_s",2),("mark_age_s",5),("funding_age_s",300),("product_age_s",600)));f=d.get("funding_stream",{});assert f.get("subscribed") is True and f.get("heartbeats",0)>=2 and f.get("connection_accepted",0)>=2;print("LEAD_LAG_RUNTIME_VERIFIED",{"lanes":[x["id"] for x in d["lanes"]],"completed_pairs":d["completed_pairs"],"live_signal":d["latest_live"],"market":d["market"],"funding_stream":d.get("funding_stream"),"orders_submitted":False})' 2>/dev/null;then ok=true;break;fi
 sleep 2
done
for u in "${existing[@]}";do
 [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]] || { echo "EXISTING_PID_CHANGED $u";exit 7; }
done
echo "LEAD_LAG_EXISTING_SERVICES_UNCHANGED=${#existing[@]}"
if [[ "$ok" != true ]];then
 curl -fsS --max-time 3 http://127.0.0.1:8774/health || true
 journalctl --user -u "$unit" -n 15 --no-pager || true
 echo "LEAD_LAG_FEED_READINESS_NOT_VERIFIED";exit 4
fi
echo "LEAD_LAG_PAPER_SERVICE_ACTIVE=YES"
