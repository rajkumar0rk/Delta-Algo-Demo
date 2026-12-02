"""Independent BTC R6 RSI paper runner. Public data only, no order imports.
Primary local verified relay, independent direct WebSocket backup, REST L1
fallback for exit-only checks. Never assume execution without executable quotes.
"""
import argparse,collections,json,math,os,queue,threading,time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import requests,websocket
from oi_book import DeltaBook,BadBook
from public_market import PublicMarket,_timestamp
from async_paper_journal import AsyncPaperJournal
from oi_expansion_shared_l2_runner import poll_oi
from r6_execution_timing import book_timestamp
from oi_expansion_r6_rsi import Engine,ID,NS
CHANNELS=[dict(name=k,symbols=["BTCUSD"]) for k in ("ob_updates","trades","funding_rate")]+[dict(name="spot_price",symbols=[".DEXBTUSD"])]
PRIMARY="ws://127.0.0.1:8776/ws"
BACKUP="wss://public-socket.india.delta.exchange"
def wilder_rsi(rows,end):
    by={}
    for row in rows:
        t=int(row["time"]);c=float(row["close"])
        if t<end and t%900==0 and math.isfinite(c) and c>0:
            if t in by and by[t]!=c:raise ValueError("conflicting candle")
            by[t]=c
    times=list(range(end-250*900,end,900))
    if any(t not in by for t in times):raise ValueError("incomplete closed 15m RSI history")
    ds=[by[y]-by[x] for x,y in zip(times,times[1:])]
    ag=sum(max(0,d) for d in ds[:14])/14;al=sum(max(0,-d) for d in ds[:14])/14
    for d in ds[14:]:ag=(13*ag+max(0,d))/14;al=(13*al+max(0,-d))/14
    return 50. if ag==al==0 else 100. if al==0 else 100-100/(1+ag/al)
def poll_rsi():
    end=int(time.time()//900)*900;c=PublicMarket()
    try:rows=c.candles(end-250*900,end,"BTCUSD","15m")
    finally:c.session.close()
    return time.time_ns(),end,wilder_rsi(rows,end)
def rest_quote(obj,now):
    if obj.get("symbol")!="BTCUSD":raise ValueError("wrong symbol")
    at=_timestamp(obj["timestamp"])
    if not 0<=now-at<=2:raise ValueError("stale REST ticker")
    q=obj["quotes"];bp,ap,bs,asz=(float(q[k]) for k in ("best_bid","best_ask","bid_size","ask_size"))
    if not all(math.isfinite(x) and x>0 for x in (bp,ap,bs,asz)) or bp>=ap:raise ValueError("invalid REST quote")
    return int(now*NS),int(at*NS),[(bp,bs)],[(ap,asz)]
def poll_rest():
    with requests.Session() as s:
        r=s.get("https://api.india.delta.exchange/v2/tickers/BTCUSD",timeout=(1,1));r.raise_for_status();d=r.json()
        if d.get("success") is not True:raise ValueError("REST failed")
        return rest_quote(d["result"],time.time())
class Feed:
    def __init__(self,name,url):
        self.name=name;self.url=url;self.q=queue.Queue(512);self.lock=threading.Lock();self.last=0;self.generation=0;self.error=None;self.stop=False
        self.thread=threading.Thread(target=self.run,daemon=True,name="r6-rsi-"+name);self.thread.start()
    def clear(self):
        while True:
            try:self.q.get_nowait()
            except queue.Empty:return
    def invalidate(self,error):
        with self.lock:
            self.last=0;self.generation+=1;self.error=error;self.clear()
    def snapshot(self):
        with self.lock:return self.last,self.generation,self.error
    def push(self,item,book=False):
        with self.lock:
            self.q.put_nowait((self.generation,item))
            if book:self.last=item[0];self.error=None
    def run(self):
        delay=1
        while not self.stop:
            ws=None;book=DeltaBook("BTCUSD");started=time.monotonic();last=0
            try:
                ws=websocket.create_connection(self.url,timeout=5);ws.send(json.dumps(dict(type="subscribe",payload=dict(channels=CHANNELS))));ws.send('{"type":"enable_heartbeat"}');ws.settimeout(.25)
                while not self.stop:
                    try:raw=ws.recv()
                    except websocket.WebSocketTimeoutException:raw=None
                    if raw:
                        t=time.time_ns();m=json.loads(raw);kind=m.get("type")
                        if kind=="ob_updates" and m.get("sy")=="BTCUSD":
                            stamp=book_timestamp(m,t,time.time_ns())
                            if m.get("action")=="snapshot" and book.seq is not None:self.invalidate("new_snapshot")
                            book.update(m);b,a=book.levels();book_timestamp(m,t,time.time_ns())
                            self.push((t,"book",stamp,b,a),True);last=t;delay=1
                        elif kind in ("funding_rate","spot_price"):
                            self.push((t,"public",m))
                    if (last and time.time_ns()-last>5*NS) or (not last and time.monotonic()-started>10):raise BadBook("book_silence")
            except Exception as ex:
                self.invalidate(type(ex).__name__+":"+str(ex)[:80])
                time.sleep(max(delay,120) if getattr(ex,"status_code",None) in (403,429) else delay);delay=min(30,delay*2)
            finally:
                if ws:
                    try:ws.close(timeout=1)
                    except Exception:pass
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--state-dir",type=Path,required=True);a=ap.parse_args()
    if a.state_dir.name!=ID or os.environ.get("TRADING_ENABLED","false").lower()!="false":raise RuntimeError("paper-only")
    c=PublicMarket()
    try:p=c.product("BTCUSD");assert p["symbol"]=="BTCUSD" and float(p["contract_value"])==.001 and float(p["taker_commission_rate"])==.0005
    finally:c.session.close()
    j=AsyncPaperJournal(a.state_dir);e=Engine(j.saved);e.gap(time.time_ns(),"restart")
    if e.state["position"]:e.protection_lost(time.time_ns(),"restart_without_continuous_protection")
    j.save(e);feeds=[Feed("primary",PRIMARY),Feed("backup",BACKUP)]
    last_hb=0.;active=None;active_generation=None;last_event=0;last_rest_stamp=0;next_oi=next_rsi=next_rest=0.;jobs={};ready={};last_rsi_error=None;rest_error=None
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            while True:
                now=time.time_ns();mono=time.monotonic()
                for k,f in list(jobs.items()):
                    if f.done():
                        try:ready[k]=f.result()
                        except Exception as ex:
                            if k=="rsi":last_rsi_error=type(ex).__name__;next_rsi=mono+5
                            elif k=="rest":rest_error=type(ex).__name__
                            else:e.event("oi_poll_failed",error_type=type(ex).__name__)
                        del jobs[k]
                if mono>=next_oi and "oi" not in jobs:jobs["oi"]=pool.submit(poll_oi);next_oi=mono+600
                end=int(now/NS//900)*900
                if e.rsi_end!=end and mono>=next_rsi and "rsi" not in jobs:jobs["rsi"]=pool.submit(poll_rsi);next_rsi=mono+10
                choices=[f for f in feeds if 0<=now-f.snapshot()[0]<=2*NS]
                chosen=choices[0] if choices else None
                # Drain unused standby messages, retain each source's CRC state.
                if chosen:
                    gen=chosen.snapshot()[1]
                    if active!=chosen.name or active_generation!=gen:
                        e.gap(now,"verified_feed_generation_change");active=chosen.name;active_generation=gen
                        e.state["cool"]=max(e.state["cool"],now+300*NS)
                    for f in feeds:
                        if f is not chosen:f.clear()
                    for _ in range(128):
                        try:g,item=chosen.q.get_nowait()
                        except queue.Empty:break
                        t,kind,*v=item
                        if g!=chosen.snapshot()[1] or t<=last_event or not 0<=time.time_ns()-t<=2*NS:continue
                        if "rsi" in ready and ready["rsi"][0]<=t:
                            _,e.rsi_end,e.rsi=ready.pop("rsi");last_rsi_error=None
                        if "oi" in ready and ready["oi"][0]<=t:
                            ot,x=ready.pop("oi")
                            if 0<=time.time_ns()-ot<=5*NS:e.oi(ot,x)
                        last_event=t
                        if kind=="public":e.public(t,v[0]);continue
                        stamp,b,a_=v
                        if time.time_ns()-stamp>5*NS:continue
                        n=len(e.events);e.book(t,b,a_,chosen.name,True)
                        for ev in e.events[n:]:ev["execution_source"]=chosen.name;ev["quote_exchange_ns"]=stamp
                        if e.events or e.state.get("pending")!=(j.saved or {}).get("pending"):j.save(e)
                else:
                    if active!="rest":
                        e.gap(now,"both_websockets_unavailable");active="rest";active_generation=None
                    if e.state["position"] and mono>=next_rest and "rest" not in jobs:
                        jobs["rest"]=pool.submit(poll_rest);next_rest=mono+.75
                    if "rest" in ready:
                        t,stamp,b,a_=ready.pop("rest")
                        if t>last_event and stamp>last_rest_stamp and 0<=time.time_ns()-t<=2*NS and time.time_ns()-stamp<=2*NS:
                            last_rest_stamp=stamp;last_event=t;rest_error=None
                            n=len(e.events);e.book(t,b,a_,"rest",False)
                            for ev in e.events[n:]:ev["execution_source"]="rest";ev["quote_exchange_ns"]=stamp
                    if e.state["position"] and (e.last_protection_ns is None or now-e.last_protection_ns>5*NS):e.protection_lost(now,"no_reliable_executable_quote")
                if time.monotonic()-last_hb>=2:
                    now=time.time_ns();fresh=e.last_protection_ns is not None and 0<=now-e.last_protection_ns<=5*NS
                    book_ok=bool(chosen and 0<=now-chosen.snapshot()[0]<=2*NS and e.source==chosen.name and fresh)
                    rate=e.state.get("funding_rate");idx=e.state.get("index")
                    oi=bool(e.ois and 0<=now-e.ois[-1][0]<=900*NS)
                    rsi_ok=e.rsi_end==int(now/NS//900)*900 and e.rsi is not None
                    h=dict(now=now/NS,profile=ID,asset="BTC",symbol="BTCUSD",paper=True,trading_enabled=False,market_data_status="healthy" if book_ok and oi and rsi_ok else "warming" if book_ok else "degraded",market_data_source="india_production_public_l2",execution_transport=e.source,book_verified=book_ok,shared_l2_relay=active=="primary",signal_ready=bool(book_ok and rsi_ok and e.rows and e.rows[0][0]<=now-600*NS and len(e.ois)>=2),sample_count=len(e.rows),oi=e.ois[-1][1] if oi else None,oi_age_s=(now-e.ois[-1][0])/NS if e.ois else None,funding_rate=rate[1] if rate and now-rate[0]<=300*NS else None,index_price=idx[1] if idx and now-idx[0]<=300*NS else None,last_trade_price=sum(e.quote)/2 if e.quote and fresh else None,last_trade_at=e.last/NS if e.last and fresh else None,best_bid=e.quote[0] if e.quote and fresh else None,best_ask=e.quote[1] if e.quote and fresh else None,paper_account=e.snapshot(),gaps=e.gaps,trades_observed=e.trade_count,rsi_metrics=dict(rsi=e.rsi if rsi_ok else None,completed_candle_end=e.rsi_end,long_cap=60,short_floor=40,entry_allowed=book_ok and rsi_ok,active_source=active,protection_available=fresh,emergency_threshold_s=5,primary_fresh=0<=now-feeds[0].snapshot()[0]<=2*NS,backup_fresh=0<=now-feeds[1].snapshot()[0]<=2*NS,rest_error=rest_error,rsi_error=last_rsi_error),**j.metrics())
                    j.save(e,h);last_hb=time.monotonic()
                elif e.events or e.state.get("pending")!=(j.saved or {}).get("pending"):j.save(e)
                time.sleep(.01)
    finally:
        for f in feeds:f.stop=True
        j.close()
if __name__=="__main__":main()
