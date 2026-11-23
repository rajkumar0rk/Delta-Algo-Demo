#!/usr/bin/env bash
# Read-only audit of all eight Delta Demo lanes and the two live exchange contracts.
# Does not reset halts, start any service, edit a DB, or place/cancel orders.
set -Eeuo pipefail
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
echo "DIAG_UTC $(date -u +%FT%TZ)"
[[ -x "$APP/.venv/bin/python" ]] || { echo "DIAG_FAILED=bot_venv_missing"; exit 2; }
for lane in BTC_futures ETH_futures BTC_futures_paper15m ETH_futures_paper15m BTC_options ETH_options BTC_options_1h ETH_options_1h; do
  echo "SERVICE $lane $(systemctl --user show "delta-algo-demo@$lane.service" -p ActiveState -p SubState -p Result -p ExecMainStatus --no-pager | tr '\n' ' ')"
done
echo "DASHBOARD_SERVICE $(systemctl --user is-active delta-algo-demo-dashboard.service 2>/dev/null || true)"
PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sqlite3,sys,time
from pathlib import Path
root=Path(sys.argv[1])
state=root/"shared/state/demo"
lanes={
 "BTC_futures":"BTC_futures_exchange",
 "ETH_futures":"ETH_futures_exchange",
 "BTC_futures_paper15m":"BTC_futures_paper15m",
 "ETH_futures_paper15m":"ETH_futures_paper15m",
 "BTC_options":"BTC_options",
 "ETH_options":"ETH_options",
 "BTC_options_1h":"BTC_options_1h",
 "ETH_options_1h":"ETH_options_1h",
}
def safe(v):
    if isinstance(v,str):return v[:190]
    if isinstance(v,(int,float,bool)) or v is None:return v
    return None
for lane,folder in lanes.items():
    dbpath=state/folder/"bot.sqlite3"
    if not dbpath.is_file():
        print("JOURNAL",lane,json.dumps({"status":"MISSING"}),flush=True)
        continue
    try:
        with sqlite3.connect(f"file:{dbpath}?mode=ro",uri=True,timeout=5) as db:
            db.execute("PRAGMA query_only=ON")
            def get(key):
                row=db.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
                return json.loads(row[0]) if row else None
            heartbeat=get("heartbeat") or {}
            ts=float(heartbeat.get("now") or 0) if isinstance(heartbeat,dict) else 0
            halt=get("halted")
            active=get("active") if lane in ("BTC_futures","ETH_futures") else get("paper_position")
            data={"halt_reason":safe(halt),"heartbeat_age_s":round(time.time()-ts,1) if ts else None,
                  "journal_position":bool(active),"pending":bool(get("pending")),
                  "exit_pending":bool(get("exit_pending") or get("paper_exit_pending"))}
            print("JOURNAL",lane,json.dumps(data,sort_keys=True),flush=True)
            for t,level,kind,payload in db.execute(
              "SELECT time_utc,level,kind,data_json FROM events ORDER BY id DESC LIMIT 9"):
                d=json.loads(payload)
                d=d if isinstance(d,dict) else {}
                details={k:safe(d.get(k)) for k in ("reason","error_type","size","asset","symbol","count")
                         if k in d}
                print("EVENT",lane,json.dumps({"at":t,"level":level,"kind":kind,"details":details},
                      sort_keys=True),flush=True)
    except (sqlite3.Error,ValueError,TypeError) as exc:
        print("JOURNAL_ERROR",lane,type(exc).__name__,flush=True)
try:
    import urllib.request
    with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=8) as response:
        data=json.load(response)
    print("DASHBOARD_OVERVIEW",json.dumps({
      "checked":data.get("fetched_at_utc"),"healthy_bots":data.get("healthy_bots"),
      "alerts":data.get("alerts"),
      "lanes":[{"id":l.get("id"),"status":l.get("state"),"halt":safe(l.get("halted")),
                "heartbeat_age_s":l.get("heartbeat_age_seconds"),
                "service_state":l.get("service_state")}
               for l in data.get("lanes",[])]},sort_keys=True),flush=True)
except Exception as exc:
    print("DASHBOARD_AUDIT_UNAVAILABLE",type(exc).__name__,flush=True)

# Exchange reads are optional if credentials are unavailable. Never log keys.
try:
    from dotenv import dotenv_values
    from types import SimpleNamespace
    from delta import Delta
    from bot import position_size,result_list
    cfg=dotenv_values(root/"shared/.env")
    if cfg.get("DELTA_DEMO_API_KEY") and cfg.get("DELTA_DEMO_API_SECRET"):
        client=Delta(SimpleNamespace(
            base_url="https://cdn-ind.testnet.deltaex.org",
            key=cfg["DELTA_DEMO_API_KEY"],secret=cfg["DELTA_DEMO_API_SECRET"]))
        for asset in ("BTC","ETH"):
            product=client.product(asset+"USD")
            pid=int(product["id"])
            p=client.position(pid)
            orders=result_list(client.open_orders(pid))
            print("EXCHANGE",asset,json.dumps({
                "position_contracts":position_size(p),
                "open_orders":len(orders),
                "reduce_only_orders":sum(o.get("reduce_only") is True for o in orders),
                "order_types":[safe(o.get("order_type")) for o in orders[:5]]
            }),flush=True)
    else:print("EXCHANGE_DIAG_UNAVAILABLE credentials_not_present",flush=True)
except Exception as exc:
    print("EXCHANGE_DIAG_UNAVAILABLE",type(exc).__name__,flush=True)
print("READ_ONLY_DIAG_COMPLETE")
PY
