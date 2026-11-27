#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
import sqlite3, json
from datetime import datetime, timezone, timedelta
from pathlib import Path
p=Path.home()/"delta-algo-demo/shared/state/demo/ETH_futures_paper15m/bot.sqlite3"
if not p.is_file(): raise SystemExit("paper ledger missing")
ist=timezone(timedelta(hours=5,minutes=30))
now=datetime(2026,11,27,9,30,tzinfo=ist)
start=datetime(2026,11,23,tzinfo=ist)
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
        if start<=t<now:
            assert r["symbol"]=="ETHUSD" and r["market"]=="futures_paper"
            rows.append(dict(day=t.date().isoformat(),net=float(r["net_pnl_usd"]),gross=float(r["gross_pnl_usd"]),fees=float(r["commissions_usd"])+float(r["gst_usd"]),reason=r["reason"],entry=r.get("entry_time_utc"),exit=r["closed_at_utc"],entry_price=r.get("entry_price"),exit_price=r.get("exit_price"),side=r.get("side"),contracts=r.get("contracts"),qty=r.get("qty"),signal_bar_ts=r.get("signal_bar_ts")))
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
    result=dict(trade_details=rows,start=start.isoformat(),as_of=now.isoformat(),**stats(rows),days=days,current_wallet=kv("paper_wallet"),current_open_position=bool(kv("paper_position")))
    print("ETH15_BOT_WEEK "+json.dumps(result,allow_nan=False),flush=True)
PY
