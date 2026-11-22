#!/usr/bin/env bash
# Read-only audit of ETH 1H Demo unowned-position halt.
set -Eeuo pipefail
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
echo "ETH_SERVICE $(systemctl --user is-active delta-algo-demo@ETH_futures.service 2>/dev/null || true)"
echo "BTC_SERVICE $(systemctl --user is-active delta-algo-demo@BTC_futures.service 2>/dev/null || true)"
echo "AUDIT_UTC $(date -u +%Y-%m-%dT%H:%M:%SZ)"
PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sqlite3,sys
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
from bot import position_size,result_list
root=Path(sys.argv[1])
base=dotenv_values(root/"shared/.env")
lane=dotenv_values(root/"shared/lane-env/ETH_futures.env")
def dump(label,value):
    print(label, json.dumps(value,sort_keys=True,default=str),flush=True)
dbp=root/"shared/state/demo/ETH_futures_exchange/bot.sqlite3"
with sqlite3.connect(f"file:{dbp}?mode=ro",uri=True,timeout=10) as db:
    def get(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    dump("ETH_JOURNAL",{k:get(k) for k in ("halted","active","pending","exit_pending","strategy_profile","heartbeat","latest_signal","processed_bar")})
    saved=get("strategy_exchange_account_id")
    unknown=db.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]
    dump("ETH_JOURNAL_INTENTS",{"unresolved":unknown})
    for t,l,k,d in db.execute("SELECT time_utc,level,kind,data_json FROM events ORDER BY id DESC LIMIT 20").fetchall():
        payload=json.loads(d)
        # No order IDs or client IDs are needed for the incident overview.
        summary={q:payload[q] for q in ("reason","error","size","expected","was_size","action","new_fills","stop") if q in payload}
        dump("ETH_EVENT",{"time_utc":t,"level":l,"kind":k,"details":summary})
    for created,side,size,price,fill_type in db.execute("SELECT created_at,side,size,price,fill_type FROM exchange_fills ORDER BY created_at DESC LIMIT 10"):
        dump("ETH_STORED_FILL",{"time":created,"side":side,"size":size,"price":price,"fill_type":fill_type})
if not (base.get("DELTA_DEMO_API_KEY") and base.get("DELTA_DEMO_API_SECRET")):
    raise SystemExit("ETH_AUDIT_NO_DEMO_API_CREDENTIALS")
api=Delta(SimpleNamespace(base_url="https://cdn-ind.testnet.deltaex.org",key=base["DELTA_DEMO_API_KEY"],secret=base["DELTA_DEMO_API_SECRET"]))
who=api.account_identity()
dump("ETH_ACCOUNT_CHECK",{"account_matches_journal":str(who.get("user_id"))==str(saved),"margin_mode":who.get("margin_mode")})
for asset in ("ETH","BTC"):
    prod=api.product(asset+"USD")
    pid=int(prod["id"])
    p=api.position(pid)
    qty=position_size(p)
    orders=result_list(api.open_orders(pid))
    dump("EXCHANGE_"+asset,{
        "position_contracts":qty,
        "entry_price":p.get("entry_price") if isinstance(p,dict) else None,
        "open_orders":len(orders),
        "orders":[{"side":o.get("side"),"size":o.get("size"),"type":o.get("order_type"),
                   "reduce_only":o.get("reduce_only"),"stop_price":o.get("stop_price")}
                  for o in orders[:10]]
    })
    if asset=="ETH":
        with sqlite3.connect(f"file:{dbp}?mode=ro",uri=True,timeout=5) as db:
            for order in orders[:10]:
                client=str(order.get("client_order_id") or "")
                intent=db.execute("SELECT action,status FROM intents WHERE client_id=?",(client,)).fetchone() if client else None
                dump("ETH_ORDER_PROVENANCE",{
                    "created_at":order.get("created_at"),
                    "limit_price":order.get("limit_price"),
                    "state":order.get("state"),
                    "client_id_present":bool(client),
                    "client_id_bot_prefix":client.startswith("ves") if client else False,
                    "matched_journal_intent":bool(intent),
                    "journal_intent_action":intent[0] if intent else None
                })
        import time
        result=api.fills_page(pid,int((time.time()-6*3600)*1_000_000))
        fills=result.get("result") or []
        dump("ETH_RECENT_EXCHANGE_FILLS_6H",[
            {"created_at":f.get("created_at"),"side":f.get("side"),"size":f.get("size"),
             "price":f.get("price"),"fill_type":f.get("fill_type")}
            for f in fills[:20]
        ])
print("ETH_READ_ONLY_AUDIT_COMPLETE",flush=True)
PY
