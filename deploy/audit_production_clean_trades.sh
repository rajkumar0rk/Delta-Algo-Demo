#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
import sqlite3,json,collections
from datetime import datetime,timezone,timedelta
from pathlib import Path
ist=timezone(timedelta(hours=5,minutes=30))
a=datetime(2026,11,24,tzinfo=ist).timestamp();b=datetime(2026,11,27,9,30,tzinfo=ist).timestamp()
def dt(s):return datetime.fromisoformat(s.replace("Z","+00:00")).timestamp()
def stamp(t):return datetime.fromtimestamp(t,ist).isoformat()
for sym in ("BTC","ETH"):
 p=Path.home()/f"delta-algo-demo/shared/state/demo/{sym}_futures_paper15m/bot.sqlite3"
 with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    db.execute("PRAGMA query_only=ON")
    events=[(dt(t),k,json.loads(d)) for t,k,d in db.execute("SELECT time_utc,kind,data_json FROM events ORDER BY id")]
    print("LANE",sym,"EVENT_KINDS",json.dumps(collections.Counter(k for t,k,d in events if a<=t<b)),flush=True)
    rows=[]
    for payload, in db.execute("SELECT trade_json FROM paper_trades ORDER BY id"):
        r=json.loads(payload);st=dt(r["entry_time_utc"]);en=dt(r["closed_at_utc"])
        if not a<=st<en<b:continue
        bad=[dict(at=stamp(t),kind=k,category=d.get("category")) for t,k,d in events if st-15<=t<=en and (any(x in k.lower() for x in ("error","fail","degrad","halt","restart","startup","pause","recover","stale")))]
        rows.append(dict(entry=stamp(st),exit=stamp(en),side=r["side"],net=r["net_pnl_usd"],entry_price=r["entry_price"],exit_price=r["exit_price"],qty=r["qty"],reason=r["reason"],source=r.get("market_data_source"),signal_bar_ts=r.get("signal_bar_ts"),issues=bad[:10],issue_count=len(bad)))
    print("TRADE_HEALTH",sym,json.dumps(rows),flush=True)
PY
