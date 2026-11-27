#!/usr/bin/env bash
set -euo pipefail
python3 - <<'PY'
import sqlite3,json,collections,subprocess,re
from pathlib import Path
from datetime import datetime,timezone
from urllib.request import urlopen,Request
from urllib.parse import urlencode
p=Path.home()/"delta-algo-demo/shared/state/demo/BTC_futures_paper15m/bot.sqlite3"
start="2026-11-23 01:00:00";end="2026-11-23 03:00:00"
def category(s):
    s=str(s).lower()
    for k,rx in [("stale_ticker",r"stale|future ticker"),("timeout",r"timeout|timed out"),("http_429",r"429"),("http_5xx",r"50[0-9]"),("quote_invalid",r"quote_|quote missing|quote invalid|spread"),("candle_error",r"candle|bar.*missing"),("connection",r"connection|transport|network"),("halt",r"halt|held|paused"),("service_restart",r"starting|started|stopped|stopping|restart|exited|failed with result"),("liquidation",r"liquidation")]:
        if re.search(rx,s):return k
    return "other"
with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5) as db:
    db.execute("PRAGMA query_only=ON")
    trade=None
    for payload, in db.execute("SELECT trade_json FROM paper_trades ORDER BY id"):
        r=json.loads(payload)
        if r.get("entry_time_utc","").startswith("2026-11-23T01:15:"):
            trade=r;break
    assert trade,"target trade missing"
    allow=("entry_time_utc","closed_at_utc","side","contracts","qty","entry_price","exit_price","reason","underlying_exit_mark","net_pnl_usd","preliq_stop","preliq_buffer","liq_proxy","margin_usd","market_data_source","signal_bar_ts")
    print("TARGET_TRADE",json.dumps({k:trade.get(k) for k in allow}),flush=True)
    print("EVENT_RETENTION",json.dumps(db.execute("SELECT min(time_utc),max(time_utc),count(*) FROM events").fetchone()),flush=True)
    events=db.execute("SELECT time_utc,kind,data_json FROM events WHERE julianday(time_utc)>=julianday(?) AND julianday(time_utc)<julianday(?) ORDER BY id",(start,end)).fetchall()
    counts=collections.Counter();errors=collections.Counter();detail=[]
    for ts,k,payload in events:
        counts[k]+=1
        d=json.loads(payload)
        if not isinstance(d,dict):d={}
        safe={key:d[key] for key in ("side","bar_ts","signal_close","atr14","atr_ratio","volume_ratio","stop_distance_points","contracts","fill_at_ask_or_bid","stop","best","mark","activation_points","distance_points","preliq_stop","liq_proxy","net_pnl_usd","wallet_usd") if key in d and isinstance(d[key],(int,float,str))}
        cat=category(str(d.get("error",""))+" "+str(d.get("reason",""))+" "+k)
        if re.search(r"error|fail|halt|hold|pause|restart|stop|trail|warmup",k,re.I):
            errors[cat]+=1;detail.append(dict(ts=ts,kind=k,category=cat,**safe))
        elif k in ("futures_paper_entry","futures_paper_exit","futures_paper_signal"):
            detail.append(dict(ts=ts,kind=k,category=cat,**safe))
    print("DB_COUNTS",json.dumps(dict(counts)),flush=True)
    print("DB_ERROR_CATEGORIES",json.dumps(dict(errors)),flush=True)
    print("DB_EVENTS",json.dumps(detail[:150]),flush=True)
    if len(detail)>150:print("DB_EVENTS_TRUNCATED",len(detail))
    for key in ("halted","heartbeat","processed_bar","last_market_bar"):
        row=db.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
        v=json.loads(row[0]) if row else None
        if key=="heartbeat" and isinstance(v,dict):v={k:v.get(k) for k in ("now","market_data_status","paper","trading_enabled")}
        elif key=="halted":v=bool(v)
        print("CURRENT_KV",key,json.dumps(v),flush=True)
# Identify actual user service without reading environment secrets.
units=set()
for cmd in (["systemctl","--user","list-units","--all","--type=service","--no-legend","--plain"],["systemctl","--user","list-unit-files","--type=service","--no-legend"]):
    r=subprocess.run(cmd,capture_output=True,text=True)
    for l in r.stdout.splitlines():
        parts=l.split()
        if parts and re.search(r"btc",parts[0],re.I) and re.search(r"paper|15m",parts[0],re.I) and re.search(r"futures|future|paper",parts[0],re.I):units.add(parts[0])
print("MATCHED_UNITS",json.dumps(sorted(units)),flush=True)
for unit in sorted(units):
    j=subprocess.run(["journalctl","--user","-u",unit,"--since",start+" UTC","--until",end+" UTC","--no-pager","-o","json"],capture_output=True,text=True)
    rows=[];counts=collections.Counter();total=0;first=last=None
    for l in j.stdout.splitlines():
        try:r=json.loads(l)
        except ValueError:continue
        ts=datetime.fromtimestamp(int(r["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
        total+=1;first=first or ts;last=ts
        msg=str(r.get("MESSAGE",""));cat=category(msg)
        if cat!="other" or re.search(r"error|fail|held|halt|stop|trail",msg,re.I):
            counts[cat]+=1
            if len(rows)<100:rows.append(dict(ts=ts,category=cat,priority=r.get("PRIORITY")))
    print("SERVICE_JOURNAL",json.dumps(dict(unit=unit,returncode=j.returncode,rows=total,first=first,last=last,categories=dict(counts),events=rows)),flush=True)
# Public 1-minute trade/mark highs during real holding window; not the original REST samples.
a=int(datetime.fromisoformat(trade["entry_time_utc"]).timestamp());b=int(datetime.fromisoformat(trade["closed_at_utc"]).timestamp())
for sym in ("BTCUSD","MARK:BTCUSD"):
    try:
        url="https://api.india.delta.exchange/v2/history/candles?"+urlencode(dict(symbol=sym,resolution="1m",start=a//60*60,end=b//60*60+59))
        with urlopen(Request(url,headers={"User-Agent":"read-only historical audit"}),timeout=20) as r:j=json.load(r)
        assert j.get("success")
        rows=sorted([x for x in j["result"] if a//60*60<=int(x["time"])<=b//60*60],key=lambda x:int(x["time"]))
        hi=max(rows,key=lambda x:float(x["high"]))
        hits=[dict(utc=datetime.fromtimestamp(int(x["time"]),timezone.utc).isoformat(),high=float(x["high"]),low=float(x["low"]),open=float(x["open"]),close=float(x["close"])) for x in rows if float(x["high"])>=float(trade["entry_price"])+150]
        print("PUBLIC_CANDLE_AUDIT",json.dumps(dict(symbol=sym,count=len(rows),activation_price=float(trade["entry_price"])+150,max_high=float(hi["high"]),max_high_utc=datetime.fromtimestamp(int(hi["time"]),timezone.utc).isoformat(),threshold_minutes=hits)),flush=True)
    except Exception as e:print("PUBLIC_CANDLE_UNAVAILABLE",sym,type(e).__name__,flush=True)
PY
