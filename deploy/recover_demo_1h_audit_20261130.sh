#!/usr/bin/env bash
# Guarded recovery of ONLY the two Delta Demo 1H order-writing futures bots.
# Requires matching position, verified native protection (if open), known halt,
# no unresolved intents, matching account/profile and fresh market ticker. No order writes here;
# the existing bot may begin Demo trading after each verified service start.
set -Eeuo pipefail
umask 077
ROOT="$HOME/delta-algo-demo"
SHA="${1:?expected tested commit}"
[[ "$SHA" =~ ^[a-f0-9]{40}$ ]]
APP="$ROOT/shared/operations-v4/$SHA/vps-btc-ema-st"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
exec 9>"$ROOT/shared/.recover_both_1h_poll_failure.lock"
flock -n 9 || { echo "RECOVERY_BLOCKED=another_attempt_running"; exit 3; }
[[ -L "$ROOT/current" && -x "$APP/.venv/bin/python" && -L "$APP/.env" && -L "$APP/state" && -L "$APP/lane-env" ]] || { echo "RECOVERY_BLOCKED=staged_release_missing";exit 3; }
grep -Fq 'def poll_execution_audit' "$APP/bot.py"
declare -A old before drops
for asset in BTC ETH;do
  unit="delta-algo-demo@${asset}_futures.service"
  prior="$(systemctl --user show "$unit" -p WorkingDirectory --value)"
  # The November 29 public-feed migration superseded 80-hybrid-public.
  # Verify its exact immutable release and per-instrument directory.
  drop="$HOME/.config/systemd/user/$unit.d/99-resilient-public.conf"
  expected="$ROOT/shared/public-rollout/06a7fad81b5c31b0d60dc0c9891870eed88f9550/exchange-$asset"
  case "$prior" in
    "$expected") ;;
    "$ROOT"/shared/operations-v4/*/vps-btc-ema-st)
      drop="$HOME/.config/systemd/user/$unit.d/80-hybrid-public.conf";;
    *) echo "RECOVERY_BLOCKED=unexpected_runtime_$asset";continue;;
  esac
  if [[ ! -f "$prior/bot.py" || ! -f "$drop" ]] || ! grep -Fxq "WorkingDirectory=$prior" "$drop" || ! grep -Fq "$prior/app.py" "$drop";then
    echo "RECOVERY_BLOCKED=runtime_dropin_mismatch_$asset";continue
  fi
  if [[ "$prior" == "$expected" ]] && ! grep -Fxq "Environment=DELTA_RESILIENT_PUBLIC_FEED=1" "$drop";then
    echo "RECOVERY_BLOCKED=public_feed_setting_mismatch_$asset";continue
  fi
  drops[$asset]="$drop"
  echo "RECOVERY_RUNTIME_VERIFIED $asset ${prior#"$ROOT/"} ${drop##*/}"
  if [[ "$(systemctl --user show "$unit" -p MainPID --value)" != 0 ]] || systemctl --user is-active --quiet "$unit";then echo "RECOVERY_SKIP=already_running_$asset";continue;fi
  old[$asset]="$prior"
done
mapfile -t existing < <(systemctl --user list-units --type=service --state=running --no-legend --plain 'delta-algo-demo*' | awk '{print $1}')
for u in "${existing[@]}";do before[$u]="$(systemctl --user show "$u" -p MainPID --value)";done
"$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sqlite3,sys
from pathlib import Path
root=Path(sys.argv[1])
for asset in ("BTC","ETH"):
    p=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
        def get(k):
            row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
            return json.loads(row[0]) if row else None
        h=get("heartbeat") or {}
        halt=get("halted")
        print("RECOVERY_HALT_EVIDENCE",asset,{"halted":halt,"last_error_category":h.get("last_error_category"),"active":bool(get("active")),"pending":bool(get("pending") or get("exit_pending"))},flush=True)
        for kind,stamp,raw in db.execute("SELECT kind,time_utc,data_json FROM events WHERE level IN ('WARN','ERROR','CRITICAL') ORDER BY id DESC LIMIT 12"):
            d=json.loads(raw)
            print("RECOVERY_EVENT",asset,kind,stamp,{k:d[k] for k in ("category","error_type","reason","stage") if k in d and isinstance(d[k],str) and len(d[k])<100},flush=True)
PY
echo "RECOVERY_AT_UTC $(date -u +%FT%TZ)"
for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "SERVICE_BEFORE $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done

preflight() {
  PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" "$1" "${2:-all}" <<'PY'
import json,sqlite3,sys,time,math,tempfile,os,re
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list,wallet_equity
from store import Store
from audit import sync_fills,summarize_fills
from config import Config
from public_market import PublicMarket,validate_underlying
root=Path(sys.argv[1]);phase=sys.argv[2];scope=sys.argv[3]
base=dotenv_values(root/"shared/.env")
def require(cond,reason):
    if not cond:raise SystemExit("RECOVERY_BLOCKED="+reason)
require(base.get("MODE","demo")=="demo","wrong_base_mode")
require(bool(base.get("DELTA_DEMO_API_KEY") and base.get("DELTA_DEMO_API_SECRET")),
        "demo_credentials_unavailable")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",
    key=base["DELTA_DEMO_API_KEY"],secret=base["DELTA_DEMO_API_SECRET"]))
def stage(label,fn):
    try:
        value=fn()
        print("RECOVERY_API",label,"PASS",flush=True)
        return value
    except Exception as exc:
        reason=getattr(exc,"reason",None)
        print("RECOVERY_API",label,"FAIL",type(exc).__name__,reason if isinstance(reason,str) and re.fullmatch(r"HTTP_[0-9]{3}|DEMO_READ_TIMEOUT_OR_NETWORK|PUBLIC_[A-Z_0-9]+|TICKER_STALE",reason) else "unverified",flush=True)
        raise SystemExit(6) from None
original=api.request
def read_only(method,*a,**kw):
    if method!="GET":raise RuntimeError("preflight GET only")
    return original(method,*a,**kw)
api.request=read_only
identity=stage("account_identity",api.account_identity)
require(identity.get("margin_mode")=="portfolio","margin_mode_changed")
equity=stage("wallet_equity",lambda:wallet_equity(api.wallet()))
require(math.isfinite(equity) and equity>0,"wallet_equity_invalid")
for asset in (("BTC","ETH") if scope=="all" else (scope,)):
    lane=dotenv_values(root/"shared/lane-env"/f"{asset}_futures.env")
    require(lane.get("MODE","demo")=="demo","lane_not_demo_"+asset)
    require(lane.get("ASSET")==asset and lane.get("MARKET")=="futures","wrong_lane_"+asset)
    require(str(lane.get("TRADING_ENABLED")).lower()=="true"
            and str(lane.get("FUTURES_PAPER_ENABLED")).lower()=="false",
            "unexpected_execution_mode_"+asset)
    require(lane.get("FUTURES_STRATEGY_PROFILE")=="ema20_st_1h_100_50",
            "profile_changed_"+asset)
    dbp=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
    require(lane.get("STATE_DIR")==str(dbp.parent),"state_dir_mismatch_"+asset)
    with sqlite3.connect(f"file:{dbp}?mode=ro",uri=True,timeout=8) as db:
        db.execute("PRAGMA query_only=ON")
        def get(k):
            row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
            return json.loads(row[0]) if row else None
        halted=get("halted")
        if phase=="before":
            require(halted=="poll/reconciliation failure; check exchange and restart after inspection",
                    "unexpected_halt_reason_"+asset)
        else:
            # During staged recovery, one lane has been cleared, the other
            # may still have its original known poll failure.
            require(halted in (None,"poll/reconciliation failure; check exchange and restart after inspection"),
                    "unexpected_halt_reason_"+asset)
        require(get("strategy_profile")=="ema20_st_1h_100_50",
                "journal_profile_mismatch_"+asset)
        active=get("active")
        require(not get("pending") and not get("exit_pending"),"journal_has_unresolved_intent_"+asset)
        unknown=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
        require(unknown==0,"unresolved_intents_"+asset)
        account=get("strategy_exchange_account_id")
        require(bool(account) and str(account)==str(identity["user_id"]),
                "account_identity_mismatch_"+asset)
        last_error=db.execute("SELECT data_json FROM events WHERE kind='tick_failed' ORDER BY id DESC LIMIT 1").fetchone()
        if last_error:
            try:
                event=json.loads(last_error[0]); msg=str(event.get("error","")).lower()
                cat=event.get("category")
                if isinstance(cat,str) and cat.isascii() and cat.replace("_","").isalnum():print("LAST_TICK_CATEGORY",asset,cat,flush=True)
                categories=[
                    ("market_data_stale",("stale","staleness","aged","outdated")),
                    ("network_or_timeout",("timeout","timed out","connection","transport","dns","unreachable")),
                    ("exchange_http_error",("http 4","http 5","api rejected","rate limit")),
                    ("unexpected_payload",("malformed","keyerror","not found","none")),
                ]
                error_category=next((label for label,parts in categories if any(p in msg for p in parts)),"other")
                print("LAST_TICK_ERROR_CATEGORY",asset,error_category,flush=True)
            except (ValueError,TypeError,AttributeError):pass
    product=stage(asset+"_product",lambda:api.product(asset+"USD"))
    pid=int(product["id"])
    require(product.get("symbol")==asset+"USD","wrong_exchange_product_"+asset)
    pos=stage(asset+"_position",lambda:api.position(pid))
    current=position_size(pos)
    orders=stage(asset+"_orders",lambda:result_list(api.open_orders(pid)))
    print("RECOVERY_POSITION_EVIDENCE",asset,{"journal_open":bool(active),"exchange_size":current,"open_orders":len(orders)},flush=True)
    if current:
        require(isinstance(active,dict) and int(active["size"])==current,"exchange_position_ownership_mismatch_"+asset)
        require(isinstance(pos,dict) and int(pos.get("product_id",pid))==pid,"position_schema_unverified_"+asset)
        tick_size=float(product["tick_size"])
        require(math.isfinite(tick_size) and tick_size>0,"tick_invalid_"+asset)
        require(abs(float(pos["entry_price"])-float(active["entry"]))<=tick_size/2,"position_entry_mismatch_"+asset)
        require(len(orders)==1,"unexpected_open_orders_"+asset)
        o=orders[0]
        expected_side="sell" if current>0 else "buy"
        require(active.get("side")==("buy" if current>0 else "sell"),"journal_side_mismatch_"+asset)
        require(int(o["id"])==int(active["stop_id"]) and int(o["product_id"])==pid
                and o.get("side")==expected_side and o.get("reduce_only") is True
                and o.get("stop_order_type")=="stop_loss_order" and o.get("stop_trigger_method")=="mark_price"
                and int(o["size"])==abs(current) and o.get("state") in ("open","pending")
                and math.isfinite(float(o["stop_price"])) and abs(float(o["stop_price"])-float(active["stop"]))<=tick_size/2,
                "native_stop_unverified_"+asset)
        print("RECOVERY_NATIVE_STOP_VERIFIED",asset,flush=True)
    else:
        require(len(orders)==0,"flat_with_orphan_or_external_orders_"+asset)
        if active:print("RECOVERY_STALE_JOURNAL_POSITION",asset,"normal bot reconciliation only, no manual clearing",flush=True)
    # Validate the exact staged configuration, not only the journal metadata.
    env=os.environ.copy()
    try:
        os.environ.update({k:v for k,v in (base|lane).items() if v is not None})
        cfg=Config.read()
        require(cfg.mode=="demo" and cfg.trading and not cfg.futures_paper and cfg.asset==asset and cfg.margin_mode=="portfolio","candidate_config_changed_"+asset)
        require(str(cfg.state_dir)==str(dbp.parent) and cfg.base_url=="https://cdn-ind.testnet.deltaex.org" and cfg.key==base["DELTA_DEMO_API_KEY"] and cfg.secret==base["DELTA_DEMO_API_SECRET"],"candidate_account_or_state_changed_"+asset)
    finally:
        os.environ.clear();os.environ.update(env)
    # Never modify the real journal during preflight. Detect missed liquidation fills.
    with tempfile.TemporaryDirectory() as tmp:
        with sqlite3.connect(dbp.as_uri()+"?mode=ro",uri=True,timeout=5) as src, sqlite3.connect(Path(tmp)/"bot.sqlite3") as dst:
            src.backup(dst)
        store=Store(tmp)
        try:
            old_halt=store.get("halted")
            stage(asset+"_fills",lambda:sync_fills(api,store,pid,True))
            require(store.get("halted")==old_halt,"new_liquidation_fill_"+asset)
            stats=stage(asset+"_fill_attribution",lambda:summarize_fills(store.fills(),float(product["contract_value"])))
            require(stats["net_inventory_contracts"]==current,"unmatched_fill_inventory_"+asset)
        finally:store.close()
    market=PublicMarket()
    try:stage(asset+"_public_ticker",lambda:validate_underlying(market.ticker(asset+"USD"),asset+"USD",15))
    finally:market.session.close()
    tick=stage(asset+"_demo_ticker",lambda:api.ticker(asset+"USD"))
    mark=float(tick.get("mark_price") or 0)
    stamp=float(tick.get("timestamp") or 0)
    if stamp>1e14:stamp/=1e6
    elif stamp>1e11:stamp/=1e3
    age=time.time()-stamp
    require(math.isfinite(mark) and mark>0 and -8<=age<=12,
            "market_data_not_fresh_"+asset)
    if current:
        require((current>0 and mark>float(active["stop"])) or (current<0 and mark<float(active["stop"])),"mark_beyond_native_stop_"+asset)
    print(f"RECOVERY_PREFLIGHT_OK phase={phase} asset={asset} position={current} orders={len(orders)} "
          f"unresolved=0 ticker_age_s={age:.1f}",flush=True)
PY
}

# Independent preflight: a blocked BTC position must not prevent safe ETH recovery.
blocked=0
for ASSET in BTC ETH; do
  if [[ -z "${old[$ASSET]:-}" ]];then blocked=$((blocked+1));continue;fi
  if ! preflight before "$ASSET";then echo "RECOVERY_LANE_BLOCKED=$ASSET";blocked=$((blocked+1));continue;fi
  SERVICE="delta-algo-demo@${ASSET}_futures.service"
  if systemctl --user is-active --quiet "$SERVICE"; then
    echo "RECOVERY_BLOCKED=unexpected_running_${ASSET}"; exit 4;
  fi
  # Account and exchange must still be flat, even if another actor traded.
  if ! preflight during "$ASSET";then echo "RECOVERY_LANE_BLOCKED=$ASSET";blocked=$((blocked+1));continue;fi
  DROP="${drops[$ASSET]}"
  PRIOR="${old[$ASSET]}"
  cp -p "$DROP" "$DROP.pre-$SHA"
  "$APP/.venv/bin/python" - "$DROP" "$PRIOR" "$APP" <<'PY'
import pathlib,os,sys
p=pathlib.Path(sys.argv[1]);old,new=sys.argv[2:]
s=p.read_text()
if old==new or s.count(old)<2:raise SystemExit("unexpected runtime paths")
t=p.with_suffix(".tmp");t.write_text(s.replace(old,new));t.chmod(p.stat().st_mode & 0o777);os.replace(t,p)
PY
  systemctl --user daemon-reload
  [[ "$(systemctl --user show "$SERVICE" -p WorkingDirectory --value)" == "$APP" ]]
  systemctl --user show "$SERVICE" -p ExecStart --value | grep -Fq "$APP/app.py"
  "$APP/.venv/bin/python" - "$ROOT" "$APP/app.py" "$ASSET" <<'PY'
import os,subprocess,sys,sqlite3,time
from pathlib import Path
from dotenv import dotenv_values
root=Path(sys.argv[1]);asset=sys.argv[3]
env=os.environ.copy()
for p in (root/"shared/.env",root/"shared/lane-env"/f"{asset}_futures.env"):
    env.update({k:v for k,v in dotenv_values(p).items() if v is not None})
p=root/"shared/state/demo"/f"{asset}_futures_exchange"/"bot.sqlite3"
backup=root/"shared"/f"pre_recovery_20261127_{asset}_{time.time_ns()}.sqlite3"
with sqlite3.connect(p,timeout=8) as src, sqlite3.connect(backup) as dst:src.backup(dst)
backup.chmod(0o600)
print("RECOVERY_JOURNAL_BACKUP",asset,flush=True)
subprocess.run([sys.executable,sys.argv[2],"reset-halt","--confirm",
 "I_VERIFIED_EXCHANGE_POSITIONS_ORDERS_AND_STOPS"],env=env,check=True)
PY
  systemctl --user reset-failed "$SERVICE"
  systemctl --user start "$SERVICE"
  sleep 15
  systemctl --user is-active --quiet "$SERVICE" || {
    echo "RECOVERY_FAILED=${ASSET}_service_not_active"; exit 5;
  }
  "$APP/.venv/bin/python" - "$ROOT" "$ASSET" <<'PY'
import json,sqlite3,time,sys
from pathlib import Path
root=Path(sys.argv[1]);asset=sys.argv[2]
p=root/"shared/state/demo"/f"{asset}_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{p}?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        row=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    hb=get("heartbeat")
    age=time.time()-hb.get("now",0) if isinstance(hb,dict) else 1e6
    halted=get("halted")
    print(f"RECOVERY_POSTSTART {asset} heartbeat_age_s={age:.1f} halted={halted!r}",flush=True)
    if halted or not -5<=age<25:raise SystemExit("RECOVERY_FAILED="+asset+"_unhealthy_state")
PY
  ready=false
  for attempt in $(seq 1 36);do
    if "$APP/.venv/bin/python" - "$ROOT" "$ASSET" <<'PY'
import json,sqlite3,time,sys
from pathlib import Path
p=Path(sys.argv[1])/"shared/state/demo"/f"{sys.argv[2]}_futures_exchange/bot.sqlite3"
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    hb=get("heartbeat") or {}
    audit=hb.get("execution_audit") or {}
    if get("halted") or not -5<=time.time()-hb.get("now",0)<25 or hb.get("entries_paused") is not False or audit.get("status")!="healthy":raise SystemExit(1)
    print("RECOVERY_AUDIT_HEALTHY",sys.argv[2],flush=True)
PY
    then ready=true;break;fi
    systemctl --user is-active --quiet "$SERVICE" || break
    sleep 5
  done
  [[ "$ready" == true ]] || { echo "RECOVERY_POSTSTART_REQUIRES_INSPECTION=$ASSET";exit 7; }
  echo "RECOVERY_SERVICE_STARTED=${ASSET}_futures"
done
for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "SERVICE_AFTER $lane $(systemctl --user is-active "delta-algo-demo@$lane.service" 2>/dev/null || true)"
done
for u in "${existing[@]}";do
  [[ "$(systemctl --user show "$u" -p MainPID --value)" == "${before[$u]}" ]] || { echo "OTHER_SERVICE_PID_CHANGED=$u";exit 8; }
done
echo "RECOVERY_BLOCKED_LANES=$blocked"
if [[ "$blocked" != 0 ]];then exit 9;fi
echo "BOTH_DEMO_1H_RECOVERY=SUCCESS"
echo "OTHER_BOTS_TOUCHED=none"
echo "EXCHANGE_ORDERS_CHANGED_BY_RECOVERY_SCRIPT=no"
