#!/usr/bin/env bash
# No order writes. Only ETH Demo 1H, exact native fill proof, flat exchange.
set -Eeuo pipefail
umask 077
SHA="${1:?tested commit}"
[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/shared/operations-v4/$SHA/vps-btc-ema-st"
PRIOR="$ROOT/shared/operations-v4/891bcaeada25ff22c0b543df477cf0e9536d9ae2/vps-btc-ema-st"
UNIT=delta-algo-demo@ETH_futures.service
DROP="$HOME/.config/systemd/user/$UNIT.d/99-resilient-public.conf"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.recover_both_1h_poll_failure.lock"
flock -n 9
[[ -x "$APP/.venv/bin/python" && -L "$APP/.env" && -L "$APP/state" && -L "$APP/lane-env" ]]
[[ "$(systemctl --user show "$UNIT" -p WorkingDirectory --value)" == "$PRIOR" ]]
[[ "$(systemctl --user show "$UNIT" -p MainPID --value)" == 0 ]]
if systemctl --user is-active --quiet "$UNIT";then echo "ETH_RECOVERY_BLOCKED=already_running";exit 3;fi
grep -Fxq "WorkingDirectory=$PRIOR" "$DROP"
grep -Fq "$PRIOR/app.py" "$DROP"
grep -Fxq 'Environment=DELTA_RESILIENT_PUBLIC_FEED=1' "$DROP"
declare -A before
mapfile -t existing < <(systemctl --user list-units --type=service --state=running --no-legend --plain 'delta-algo-demo*' | awk '{print $1}')
for u in "${existing[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
cd "$APP"
"$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sqlite3,sys,time,os,tempfile,math
from pathlib import Path
from dotenv import dotenv_values
from config import Config
from delta import Delta
from native_exit_recovery import eligible,observe,finalize,HALT
from store import Store
from audit import sync_fills,summarize_fills
from bot import wallet_equity
from public_market import PublicMarket,validate_underlying
root=Path(sys.argv[1])
base=dotenv_values(root/"shared/.env");lane=dotenv_values(root/"shared/lane-env/ETH_futures.env")
def require(c,why):
    if not c:raise SystemExit("ETH_RECOVERY_BLOCKED="+why)
os.environ.update({k:v for k,v in (base|lane).items() if v is not None})
os.environ["DELTA_RESILIENT_PUBLIC_FEED"]="1"
cfg=Config.read()
p=root/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
require(cfg.mode=="demo" and cfg.asset=="ETH" and cfg.market=="futures" and cfg.trading and not cfg.futures_paper and cfg.margin_mode=="portfolio" and cfg.futures_strategy_profile=="ema20_st_1h_100_50","config_mismatch")
require(cfg.state_dir.resolve()==p.parent.resolve() and cfg.base_url=="https://cdn-ind.testnet.deltaex.org","state_or_host_mismatch")
require(cfg.key==base["DELTA_DEMO_API_KEY"] and cfg.secret==base["DELTA_DEMO_API_SECRET"],"credentials_mismatch")
api=Delta(cfg)
original=api.request
def get_only(method,*a,**kw):
    if method!="GET":raise RuntimeError("GET only")
    return original(method,*a,**kw)
api.request=get_only
identity=api.account_identity()
require(identity["margin_mode"]=="portfolio","margin_mode_mismatch")
product=api.product("ETHUSD")
require(product["symbol"]=="ETHUSD" and product["contract_type"]=="perpetual_futures","product_mismatch")
pid=int(product["id"]);tick=float(product["tick_size"])
require(math.isfinite(tick) and tick>0,"invalid_tick")
eq=wallet_equity(api.wallet())
require(math.isfinite(eq) and eq>0,"invalid_equity")
market=PublicMarket()
try:validate_underlying(market.ticker("ETHUSD"),"ETHUSD",cfg.staleness)
finally:market.session.close()
validate_underlying(api.ticker("ETHUSD"),"ETHUSD",cfg.staleness)
with tempfile.TemporaryDirectory() as tmp:
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=8) as src,sqlite3.connect(Path(tmp)/"bot.sqlite3") as dst:
        src.backup(dst)
    db=Store(tmp)
    try:
        require(str(db.get("strategy_exchange_account_id"))==str(identity["user_id"]) and db.get("strategy_profile")==cfg.futures_strategy_profile,"journal_binding_mismatch")
        require(db.get("halted")==HALT and not db.get("pending"),"unexpected_halt_or_pending")
        active=db.get("active");exit_state=db.get("exit_pending");intents=db.unresolved()
        require(eligible(active,exit_state,intents,pid),"intent_not_exact_native_race")
        require(observe(api,active,exit_state,intents,pid,tick)=="closed","native_fill_not_proven")
        sync_fills(api,db,pid,True)
        require(db.get("halted")==HALT,"liquidation_detected")
        stats=summarize_fills(db.fills(),float(product["contract_value"]))
        require(stats["net_inventory_contracts"]==0,"fill_inventory_not_flat")
        print("ETH_RECOVERY_NATIVE_FILL_CONFIRMED",{"closed_size":active["size"],"stop_id":active["stop_id"],"position":0,"orders":0,"inventory":0},flush=True)
    finally:db.close()
backup=root/"shared"/f"pre_native_exit_recovery_ETH_{time.time_ns()}.sqlite3"
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=8) as src,sqlite3.connect(backup) as dst:src.backup(dst)
backup.chmod(0o600)
db=Store(p.parent)
try:
    require(str(db.get("strategy_exchange_account_id"))==str(identity["user_id"]) and db.get("strategy_profile")==cfg.futures_strategy_profile and not db.get("pending"),"journal_changed")
    require(db.get("active")==active and db.get("exit_pending")==exit_state and db.unresolved()==intents,"journal_changed")
    require(observe(api,active,exit_state,intents,pid,tick)=="closed","second_native_fill_check_failed")
    finalize(db,active,exit_state,intents,pid,clear_halt=True)
    print("ETH_RECOVERY_JOURNAL_RECONCILED",flush=True)
finally:db.close();api.session.close()
PY
cp -p "$DROP" "$DROP.pre-$SHA"
"$APP/.venv/bin/python" - "$DROP" "$PRIOR" "$APP" <<'PY'
import sys,os
from pathlib import Path
p=Path(sys.argv[1]);old,new=sys.argv[2:]
s=p.read_text()
if s.count(old)<2:raise SystemExit("unexpected runtime paths")
t=p.with_suffix(".tmp");t.write_text(s.replace(old,new));t.chmod(p.stat().st_mode&0o777);os.replace(t,p)
PY
systemctl --user daemon-reload
[[ "$(systemctl --user show "$UNIT" -p WorkingDirectory --value)" == "$APP" ]]
systemctl --user show "$UNIT" -p ExecStart --value | grep -Fq "$APP/app.py"
systemctl --user reset-failed "$UNIT"
systemctl --user start "$UNIT"
ready=false
for attempt in $(seq 1 36);do
  sleep 5
  if systemctl --user is-active --quiet "$UNIT" && "$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sqlite3,time,sys
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    hb=get("heartbeat") or {}
    if get("halted") or not -5<=time.time()-hb.get("now",0)<25 or hb.get("entries_paused") is not False or (hb.get("execution_audit") or {}).get("status")!="healthy":raise SystemExit(1)
    if db.execute("select count(*) from intents where status='submitted_or_unknown'").fetchone()[0]:raise SystemExit(1)
    print("ETH_RECOVERY_HEALTHY",{"heartbeat_age_s":time.time()-hb["now"],"entries_paused":False},flush=True)
PY
  then ready=true;break;fi
done
for u in "${existing[@]}";do
  [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]] || { echo "OTHER_SERVICE_PID_CHANGED=$u";exit 8; }
done
[[ "$ready" == true ]] || { echo "ETH_RECOVERY_POSTSTART_REQUIRES_INSPECTION";exit 7; }
echo "ETH_NATIVE_EXIT_RECOVERY=SUCCESS"
echo "OTHER_SERVICES_UNCHANGED=${#existing[@]}"
