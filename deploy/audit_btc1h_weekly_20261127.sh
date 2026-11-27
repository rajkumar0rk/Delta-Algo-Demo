#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
import sqlite3,json,sys,datetime
from pathlib import Path
root=Path.home()/"delta-algo-demo"
p=root/"shared/state/demo/BTC_futures_exchange/bot.sqlite3"
if not p.is_file():raise SystemExit("exchange ledger path missing")
sys.path.insert(0,str(root/"current/vps-btc-ema-st"))
from exchange_trades import reconstruct_completed_round_trips
ist=datetime.timezone(datetime.timedelta(hours=5,minutes=30))
start=datetime.datetime(2026,11,23,tzinfo=ist)
end=datetime.datetime(2026,11,27,9,30,tzinfo=ist)
def dt(x):
    t=datetime.datetime.fromisoformat(x.replace("Z","+00:00"))
    return t.replace(tzinfo=datetime.timezone.utc) if t.tzinfo is None else t
allow={"FUTURES_STRATEGY_PROFILE","MARGIN_MODE","MARGIN_PER_TRADE_USD","LEVERAGE","POLL_SECONDS","PORTFOLIO_RISK_SHOCK_PCT","PRELIQ_BTC_BUFFER_POINTS"}
cfg={}
for line in (root/"shared/lane-env/BTC_futures.env").read_text().splitlines():
    key,sep,val=line.partition("=")
    if sep and key in allow:cfg[key]=val
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    db.row_factory=sqlite3.Row;db.execute("PRAGMA query_only=ON")
    def kv(k):
        r=db.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    raw=[dict(r) for r in db.execute("SELECT created_at,side,size,price,commission,liquidation_charge,fill_type FROM exchange_fills ORDER BY created_at,fill_id")]
    closed=reconstruct_completed_round_trips(raw,.001)
    rows=[r for r in closed if start<=dt(r["closed_at_utc"])<end]
    nets=[r["net_pnl_usd"] for r in rows]
    days={}
    for r in rows:
        day=dt(r["closed_at_utc"]).astimezone(ist).date().isoformat()
        days[day]=days.get(day,0)+r["net_pnl_usd"]
    wins=sum(v>0 for v in nets);loss=-sum(v for v in nets if v<0)
    print("BTC_BOT_WEEK "+json.dumps(dict(config=cfg,net=sum(nets),trades=len(rows),wins=wins,losses=sum(v<0 for v in nets),pf=sum(v for v in nets if v>0)/loss if loss else None,fees_gst=sum(r["commissions_usd"]+r["gst_usd"] for r in rows),days=days,recorded_fill_count=len(raw),first_fill=raw[0]["created_at"] if raw else None,last_fill=raw[-1]["created_at"] if raw else None,attribution="instrument-level; manual trades and journal beginning mid-position cannot be ruled out",window_start=start.isoformat(),window_end=end.isoformat(),active_now=bool(kv("active")))),flush=True)
PY
