#!/usr/bin/env bash
set -euo pipefail
APP="$HOME/delta-algo-demo/current/vps-btc-ema-st"
cd "$APP"
PYTHONPATH="$APP" "$APP/.venv/bin/python" - <<'PY'
import sqlite3,json,collections,math,time,requests
from datetime import datetime,timezone,timedelta
from pathlib import Path
from signals import closed_bars,signal,indicators
ist=timezone(timedelta(hours=5,minutes=30))
p=Path.home()/"delta-algo-demo/shared/state/demo/ETH_futures_paper15m/bot.sqlite3"
a=datetime(2026,11,23,tzinfo=ist).timestamp();b=a+86400
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    db.execute("PRAGMA query_only=ON")
    print("RETENTION",json.dumps(db.execute("SELECT min(time_utc),max(time_utc),count(*) FROM events").fetchone()),flush=True)
    for t,k,payload in db.execute("SELECT time_utc,kind,data_json FROM events WHERE julianday(time_utc)>=julianday('2026-11-22 18:00:00') AND julianday(time_utc)<julianday('2026-11-23 18:30:00') ORDER BY id"):
        d=json.loads(payload);safe={k:d[k] for k in ("side","bar_ts","signal_close","atr14","atr_ratio","volume_ratio","stop_distance_points","contracts","fill_at_ask_or_bid","stop","net_pnl_usd","reason","category","market_data_source") if k in d}
        print("EVENT",t,k,json.dumps(safe),flush=True)
    for payload, in db.execute("SELECT trade_json FROM paper_trades ORDER BY id"):
        r=json.loads(payload)
        st=datetime.fromisoformat(r["entry_time_utc"]).timestamp();en=datetime.fromisoformat(r["closed_at_utc"]).timestamp()
        if st<b and en>=a:
            print("OVERLAP_TRADE",json.dumps({k:r.get(k) for k in ("entry_time_utc","closed_at_utc","side","entry_price","exit_price","contracts","qty","signal_bar_ts","reason","net_pnl_usd","market_data_source")}),flush=True)
targets=[datetime(2026,11,23,h,m,tzinfo=ist) for h,m in ((4,45),(6,30),(16,30),(19,30))]
for host,base in (("DEMO","https://cdn-ind.testnet.deltaex.org"),("PRODUCTION","https://api.india.delta.exchange")):
    for t in targets:
        end=int(t.timestamp());lo=end-1000*900
        try:
            resp=requests.get(base+"/v2/history/candles",params=dict(symbol="ETHUSD",resolution="15m",start=lo,end=end+12),timeout=(5,20))
            resp.raise_for_status();j=resp.json();assert j.get("success")
            raw=j["result"];f=closed_bars(raw,now=end+12,bar_seconds=900)
            z=indicators(f);x=z.iloc[-1];prev=z.iloc[-2]
            result=dict(feed=host,entry_ist=t.isoformat(),bars=len(f),bar_utc=str(x.name),prior_dir=int(prev.dir),dir=int(x.dir),open=float(x.open),high=float(x.high),low=float(x.low),close=float(x.close),volume=float(x.volume),ema=float(x.ema),atr14=float(x.atr14),atr_ratio=float(x.atr_ratio),volume_ratio=float(x.volume_ratio),atr_pass=bool(x.atr_ratio>=1),volume_pass=bool(x.volume_ratio>=1.5),long_reclaim=bool(prev.dir==x.dir==-1 and x.low<=x.ema<x.close),signal=signal(f,asset="ETH",profile="legacy_15m"))
            print("SIGNAL_COMPARISON",json.dumps(result,allow_nan=False),flush=True)
        except Exception as e:
            print("SIGNAL_UNAVAILABLE",host,t.isoformat(),type(e).__name__,str(e)[:120],flush=True)
PY
