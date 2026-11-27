#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
import sqlite3, json
from datetime import datetime, timezone, timedelta
from pathlib import Path
p=Path.home()/"delta-algo-demo/shared/state/demo/ETH_futures_paper15m/bot.sqlite3"
if not p.is_file(): raise SystemExit("paper ledger missing")
ist=timezone(timedelta(hours=5,minutes=30))
now=datetime.now(ist)
start=now.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=now.weekday())
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    def kv(key):
        row=db.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
        return json.loads(row[0]) if row else None
    rows=[]
    for record, in db.execute("SELECT trade_json FROM paper_trades ORDER BY id"):
        r=json.loads(record)
        t=datetime.fromisoformat(r["closed_at_utc"].replace("Z","+00:00")).astimezone(ist)
        if start<=t<=now:
            assert r["symbol"]=="ETHUSD" and r["market"]=="futures_paper"
            rows.append(dict(day=t.date().isoformat(),net=float(r["net_pnl_usd"]),gross=float(r["gross_pnl_usd"]),fees=float(r["commissions_usd"])+float(r["gst_usd"]),reason=r["reason"]))
    def stats(rows):
        wins=sum(r["net"]>0 for r in rows)
        losses=sum(r["net"]<0 for r in rows)
        positive=sum(r["net"] for r in rows if r["net"]>0)
        negative=-sum(r["net"] for r in rows if r["net"]<0)
        return dict(trades=len(rows),wins=wins,losses=losses,breakeven=len(rows)-wins-losses,net=sum(r["net"] for r in rows),gross=sum(r["gross"] for r in rows),fees_gst=sum(r["fees"] for r in rows),win_rate_pct=100*wins/len(rows) if rows else None,profit_factor=positive/negative if negative else None,liquidations=sum(r["reason"]=="liquidation_proxy" for r in rows))
    days=[]
    for i in range((now.date()-start.date()).days+1):
        day=(start.date()+timedelta(days=i)).isoformat()
        days.append(dict(day=day,**stats([r for r in rows if r["day"]==day])))
    result=dict(start=start.isoformat(),as_of=now.isoformat(),**stats(rows),days=days,wallet=kv("paper_wallet"),equity_bid_estimate=kv("paper_equity_bid_estimate"),open_position=bool(kv("paper_position")))
    print("ETH_WEEKLY_RESULT "+json.dumps(result,allow_nan=False),flush=True)
PY
