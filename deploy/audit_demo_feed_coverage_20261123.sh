#!/usr/bin/env bash
# READ ONLY. Compare Delta India Demo and production public-market data quality.
# No exchange private requests, bot controls, state edits or secret output.
set -Eeuo pipefail
ROOT="$HOME/delta-algo-demo"
APP="$ROOT/current/vps-btc-ema-st"
test -x "$APP/.venv/bin/python" || { echo "AUDIT_BLOCKED=python_venv_unavailable"; exit 2; }
PYTHONPATH="$APP" "$APP/.venv/bin/python" - "$ROOT" <<'PY'
import json,sys,time,sqlite3,collections,re,math,requests
from datetime import datetime,timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
root=Path(sys.argv[1])
now=time.time()
print("MEASURED_UTC",datetime.fromtimestamp(now,timezone.utc).isoformat(),flush=True)
for name,folder in (
    ("BTC_futures","BTC_futures_exchange"),
    ("ETH_futures","ETH_futures_exchange"),
    ("BTC_futures_paper15m","BTC_futures_paper15m"),
    ("ETH_futures_paper15m","ETH_futures_paper15m"),
    ("BTC_options","BTC_options"),
    ("ETH_options","ETH_options"),
    ("BTC_options_1h","BTC_options_1h"),
    ("ETH_options_1h","ETH_options_1h"),
):
    path=root/"shared/state/demo"/folder/"bot.sqlite3"
    if not path.exists():continue
    try:
        with sqlite3.connect(f"file:{path}?mode=ro",uri=True,timeout=4) as db:
            db.execute("PRAGMA query_only=ON")
            def value(key):
                row=db.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()
                return json.loads(row[0]) if row else None
            hb=value("heartbeat") or {}
            stamp=hb.get("now") if isinstance(hb,dict) else None
            age=round(now-float(stamp),1) if stamp is not None else None
            recent=db.execute("SELECT time_utc,kind,data_json FROM events "
                "WHERE kind IN ('tick_failed','paper_poll_error') "
                "ORDER BY id DESC LIMIT 600").fetchall()
            counts=collections.Counter()
            latest=[]
            for t,k,payload in recent:
                d=json.loads(payload)
                msg=str(d.get("error") or d.get("reason") or "").lower() if isinstance(d,dict) else ""
                if "stale or future ticker" in msg:cat="stale_ticker"
                elif "missing" in msg and ("candle" in msg or "bar" in msg):cat="missing_candle"
                elif "historical" in msg or "candle" in msg:cat="candle_quality"
                elif "http 429" in msg:cat="http_429"
                elif "http 400" in msg:cat="http_400"
                elif "http 5" in msg:cat="http_5xx"
                elif "timeout" in msg or "timed out" in msg:cat="timeout"
                elif "connection" in msg or "transport" in msg:cat="connection"
                elif "invalid" in msg and "ticker" in msg:cat="invalid_ticker"
                else:cat="other"
                counts[cat]+=1
                if len(latest)<6:
                    age_match=re.search(r"age\s+(-?\d+(?:\.\d+)?)s",msg)
                    latest.append({"at":t,"category":cat,"kind":k,
                                   "ticker_age_s":float(age_match.group(1)) if age_match else None,
                                   "http_status":int(re.search(r"http\s+(\d{3})",msg).group(1)) if re.search(r"http\s+(\d{3})",msg) else None})
            print("JOURNAL_FEED",name,json.dumps({
                "heartbeat_age_s":age,
                "halted":bool(value("halted")),
                "last_market_bar":value("last_market_bar"),
                "recent_errors_sample_size":len(recent),"error_counts":dict(counts),
                "last_errors":latest},sort_keys=True),flush=True)
    except Exception as exc:
        print("JOURNAL_AUDIT_ERROR",name,type(exc).__name__,flush=True)

bases={"DEMO":"https://cdn-ind.testnet.deltaex.org",
       "PRODUCTION":"https://api.india.delta.exchange"}

def get_json(environment,path,params=None):
    start=time.monotonic()
    try:
        r=requests.get(bases[environment]+path,params=params,
                       headers={"Accept":"application/json","User-Agent":"delta-demo-data-audit/1.0"},
                       timeout=(3,12))
        delay=round((time.monotonic()-start)*1000)
        if r.status_code!=200:
            return {"ok":False,"http_status":r.status_code,"latency_ms":delay,
                    "failure":"http_error"}
        result=r.json()
        if not isinstance(result,dict) or result.get("success") is not True:
            return {"ok":False,"http_status":200,"latency_ms":delay,
                    "failure":"invalid_api_envelope"}
        return {"ok":True,"latency_ms":delay,"data":result.get("result")}
    except requests.RequestException as exc:
        return {"ok":False,"failure":type(exc).__name__,"latency_ms":round((time.monotonic()-start)*1000)}
    except ValueError:
        return {"ok":False,"failure":"invalid_json","latency_ms":round((time.monotonic()-start)*1000)}

def ts_iso(epoch):
    return datetime.fromtimestamp(epoch,timezone.utc).isoformat()

def check_candles(environment,symbol,resolution,seconds,count):
    current_start=(int(now-10)//seconds)*seconds
    expected_start=current_start-seconds*count
    response=get_json(environment,"/v2/history/candles",{
      "resolution":resolution,"symbol":symbol,
      "start":expected_start,"end":int(now)+1})
    result={"env":environment,"symbol":symbol,"resolution":resolution,
            "window_start_utc":ts_iso(expected_start),
            "last_expected_closed_open_utc":ts_iso(current_start-seconds),
            "expected_closed":count}
    result.update({k:response.get(k) for k in ("ok","http_status","latency_ms","failure")
                   if k in response})
    raw=response.get("data")
    if not response["ok"] or not isinstance(raw,list):
        if response["ok"]:
            result.update(ok=False,failure="missing_candle_array")
        return result
    epochs=[];bad_ohlcv=0
    for item in raw:
        try:
            stamp=int(item["time"])
            values=[float(item[k]) for k in ("open","high","low","close","volume")]
            if not all(math.isfinite(x) for x in values) or min(values[:4])<=0:
                bad_ohlcv+=1
            if expected_start<=stamp<current_start:
                epochs.append(stamp)
        except (TypeError,ValueError,KeyError):
            bad_ohlcv+=1
    unique=set(epochs)
    expected=set(range(expected_start,current_start,seconds))
    missing=sorted(expected-unique)
    unexpected=sorted(x for x in unique if x not in expected)
    result.update(
      returned_total=len(raw),expected_window_returned=len(epochs),
      distinct=len(unique),missing_count=len(missing),
      missing_first_8_utc=[ts_iso(x) for x in missing[:8]],
      last_closed_present=current_start-seconds in unique,
      duplicate_timestamp_count=len(epochs)-len(unique),
      invalid_ohlcv_count=bad_ohlcv,
      unexpected_alignment_count=len(unexpected),
      first_observed_utc=ts_iso(min(unique)) if unique else None,
      last_observed_utc=ts_iso(max(unique)) if unique else None,
    )
    return result

jobs=[(env,sym,tf,sec,1000) for env in bases for sym in ("BTCUSD","ETHUSD")
      for tf,sec in (("1h",3600),("15m",900))]
# Concurrent independent public reads; allow zero interaction with the bots.
with ThreadPoolExecutor(max_workers=4) as pool:
    futures=[pool.submit(check_candles,*args) for args in jobs]
    for future in futures:
        print("CANDLE_COVERAGE",json.dumps(future.result(),sort_keys=True),flush=True)

# Sample timestamp freshness and response reliability in a bounded low-rate test.
for n in range(4):
    for env in bases:
        for symbol in ("BTCUSD","ETHUSD"):
            resp=get_json(env,"/v2/tickers/"+symbol)
            record={"sample":n+1,"env":env,"symbol":symbol,
                    "ok":resp["ok"],"latency_ms":resp.get("latency_ms"),
                    "failure":resp.get("failure"),"http_status":resp.get("http_status")}
            ticker=resp.get("data")
            if isinstance(ticker,dict):
                try:
                    stamp=float(ticker.get("timestamp") or 0)
                    if stamp>1e14:stamp/=1e6
                    elif stamp>1e11:stamp/=1e3
                    close=float(ticker.get("close") or 0)
                    mark=float(ticker.get("mark_price") or 0)
                    record.update(ticker_age_s=round(time.time()-stamp,2) if stamp else None,
                                  price_valid=close>0 and mark>0)
                except (ValueError,TypeError):
                    record["price_valid"]=False
            print("TICKER_QUALITY",json.dumps(record,sort_keys=True),flush=True)
    if n<3:time.sleep(2)
print("FEED_COVERAGE_AUDIT_COMPLETE",flush=True)
PY
