"""One verified L2 stream per asset; independent frozen engines and journals.
Only explicitly selected flat-migrated lanes are opened. No order API.
"""
import argparse,json,time,os,math
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import websocket
from l2_ingress import TradeIngress
from r6_execution_timing import book_timestamp,decision_evidence
from async_paper_journal import AsyncPaperJournal
from public_market import PublicMarket,_timestamp
from optimized_oi_book import DeltaBook,BadBook
import importlib
NS=10**9
def specification(asset):
    if asset not in ("BTC","ETH"):raise ValueError("unsupported asset")
    prefix="" if asset=="BTC" else "eth_"
    mods=[importlib.import_module(prefix+m) for m in ("oi_expansion","oi_retest_r8","flow_reversal_r19","flow_reversal_r23")]
    return tuple((m.ID,m.Engine) for m in mods),mods[2].metrics,mods[2].HOLD
def poll_oi():
    c=PublicMarket()
    try:q=c.ticker(SYMBOL)
    finally:c.session.close()
    t=time.time_ns();v=float(q["oi"])
    if q["symbol"]!=SYMBOL or not -1<=t/NS-_timestamp(q["timestamp"])<=15 or not math.isfinite(v) or v<=0:raise ValueError("invalid OI ticker")
    return t,v
def product():
    c=PublicMarket()
    try:p=c.product(SYMBOL)
    finally:c.session.close()
    assert p["symbol"]==SYMBOL and p["contract_type"]=="perpetual_futures" and float(p["contract_value"])==(.001 if ASSET=="BTC" else .01)
    return p
def heartbeat(id,e,j,t,queue_ms,book_age_ms):
    rate=e.state.get("funding_rate");idx=e.state.get("index")
    fresh=e.last is not None and 0<=t-e.last<=5*NS
    h=dict(now=t/NS,profile=id,asset=ASSET,symbol=SYMBOL,paper=True,trading_enabled=False,market_data_source="india_production_public_l2",execution_transport="websocket",execution_timing_revision=2,book_verified=fresh,shared_l2_relay=True,shared_l2_runner=True,shared_oi_rest=True,funding_interval_s=28800,funding_rate=rate[1] if rate and 0<=t-rate[0]<=300*NS else None,index_price=idx[1] if idx and 0<=t-idx[0]<=300*NS else None,sample_count=len(e.rows),last_trade_price=sum(e.quote)/2 if e.quote else None,last_trade_at=e.last/NS if e.last else None,best_bid=e.quote[0] if e.quote else None,best_ask=e.quote[1] if e.quote else None,paper_account=e.snapshot(),gaps=e.gaps,trades_observed=e.trade_count,max_local_queue_ms=queue_ms,max_exchange_book_age_ms=book_age_ms,**j.metrics())
    if id in (R6_ID,R8_ID):
        oi=bool(e.ois and 0<=t-e.ois[-1][0]<=900*NS)
        h.update(oi=e.ois[-1][1] if oi else None,oi_age_s=(t-e.ois[-1][0])/NS if e.ois else None,oi_poll_interval_s=600,signal_ready=bool(e.rows and e.rows[0][0]<=t-600*NS and len(e.ois)>=2),market_data_status="healthy" if fresh and oi and h["funding_rate"] is not None and h["index_price"] is not None else "warming" if fresh else "degraded")
        if id==R8_ID:h["retest_metrics"]=e.retest_metrics(t)
    else:
        f=metrics(e.rows,*e.quote) if e.quote else dict(sample_count=0,signal_ready=False)
        p=e.state["position"];f.update(book_verified=fresh,gaps=e.gaps,trades_observed=e.trade_count,next_eligible_entry=e.state["cool"]/NS,remaining_hold_s=max(0,(p["entry_ns"]+HOLD-t)/NS) if p else None,funding_rate=h["funding_rate"],index_price=h["index_price"])
        f.update(e.extra_metrics(t));h.update(flow_metrics=f,signal_ready=f["signal_ready"],market_data_status="healthy" if fresh else "degraded")
    return h
def main():
    global ASSET,SYMBOL,INDEX,LANES,R6_ID,R8_ID,R19_ID,R23_ID,metrics,HOLD,CHANNELS
    p=argparse.ArgumentParser();p.add_argument("--state-dir",type=Path,required=True);p.add_argument("--asset",choices=("BTC","ETH"),required=True);p.add_argument("--lanes",nargs="+",required=True);a=p.parse_args()
    ASSET=a.asset;SYMBOL=ASSET+"USD";INDEX=".DEXBTUSD" if ASSET=="BTC" else ".DEETHUSD"
    all_lanes,metrics,HOLD=specification(ASSET);R6_ID,R8_ID,R19_ID,R23_ID=[i for i,_ in all_lanes]
    LANES=tuple((i,c) for i,c in all_lanes if i in a.lanes)
    if len(LANES)!=len(set(a.lanes)) or len(LANES)<2:raise ValueError("invalid group")
    CHANNELS=[dict(name=k,symbols=[SYMBOL]) for k in ("ob_updates","trades","funding_rate")]+[dict(name="spot_price",symbols=[INDEX])]
    if a.state_dir.name!="demo" or os.environ.get("TRADING_ENABLED","false").lower()!="false":raise RuntimeError("paper-only")
    product();lanes=[];qmax=bmax=0.
    try:
        for id,cls in LANES:
            j=AsyncPaperJournal(a.state_dir/id);e=cls(j.saved);e.gap(time.time_ns(),"restart");lanes.append((id,e,j));j.save(e,heartbeat(id,e,j,time.time_ns(),qmax,bmax))
        with ThreadPoolExecutor(max_workers=1) as pool:
            next_oi=0.;future=None;ready=None;delay=1.;last_hb=0.
            def oi_service(cutoff):
                nonlocal future,ready,next_oi
                if future is not None and future.done():
                    try:ready=future.result()
                    except Exception as ex:
                        for id,e,j in lanes:
                            if id in (R6_ID,R8_ID):e.event("oi_poll_failed",error_type=type(ex).__name__)
                    future=None
                if ready and ready[0]<=cutoff:
                    t,x=ready;ready=None
                    for id,e,j in lanes:
                        if id in (R6_ID,R8_ID):
                            if 0<=time.time_ns()-t<=5*NS:e.oi(t,x);e.event("oi_observed",observed_ns=t,oi=x)
                            else:e.event("oi_poll_failed",error_type="stale_result")
                if future is None and time.monotonic()>=next_oi:
                    future=pool.submit(poll_oi);next_oi=time.monotonic()+600
            def flush(force=False):
                nonlocal last_hb
                hb=force or time.monotonic()-last_hb>=2
                for id,e,j in lanes:
                    if hb:j.save(e,heartbeat(id,e,j,time.time_ns(),qmax,bmax))
                    elif e.events or e.state.get("pending")!=(j.saved or {}).get("pending"):j.save(e)
                if hb:last_hb=time.monotonic()
            def gap(reason):
                for id,e,j in lanes:
                    e.gap(time.time_ns(),reason);e.state.pop("execution_timing",None)
                flush(True)
            while True:
                ws=None;ingress=None;book=DeltaBook(SYMBOL);started=time.monotonic();last=None
                try:
                    ws=websocket.create_connection("ws://127.0.0.1:8776/ws",timeout=8)
                    ws.send(json.dumps(dict(type="subscribe",payload=dict(channels=CHANNELS))));ws.send('{"type":"enable_heartbeat"}');ws.settimeout(.25)
                    ingress=TradeIngress(ws,websocket,clock=time.time_ns);ingress.start()
                    while True:
                        item=ingress.take();t=time.time_ns();msg=None
                        if item:
                            raw,t=item;msg=json.loads(raw)
                            if not 0<=time.time_ns()-t<=2*NS:raise BadBook("stale_local_queue")
                        oi_service(t)
                        if isinstance(msg,dict):
                            typ=msg.get("type")
                            if typ=="ob_updates" and msg.get("sy")==SYMBOL:
                                stamp=book_timestamp(msg,t,time.time_ns())
                                if last is not None and t<last:raise BadBook("receive_clock_reversed")
                                if msg.get("action")=="snapshot" and book.seq is not None:gap("new_snapshot")
                                book.update(msg);b,a=book.levels();processed=time.time_ns();book_timestamp(msg,t,processed)
                                qmax=max(qmax,(processed-t)/1e6);bmax=max(bmax,(processed-stamp)/1e6)
                                for id,e,j in lanes:
                                    n=len(e.events);e.book(t,b,a);decision_evidence(e,e.events[n:],t,stamp,processed,book.seq)
                                last=t;delay=1.
                            elif typ=="trades" and msg.get("sy")==SYMBOL:
                                for id,e,j in lanes:
                                    if id in (R19_ID,R23_ID):e.trade(msg)
                                    else:e.trade_count+=1
                            elif typ in ("funding_rate","spot_price"):
                                for id,e,j in lanes:e.public(t,msg)
                        if (last is None and time.monotonic()-started>10) or (last is not None and time.time_ns()-last>5*NS):raise BadBook("book_silence")
                        flush()
                except (KeyboardInterrupt,SystemExit):raise
                except Exception as ex:
                    if ingress:ingress.close();ingress=None;ws=None
                    elif ws:ws.close();ws=None
                    gap(type(ex).__name__+":"+str(ex)[:100])
                    print("GROUP_L2_FEED_GAP",type(ex).__name__,str(ex)[:100],flush=True)
                    until=time.monotonic()+(max(delay,120) if getattr(ex,"status_code",None) in (403,429) else delay)
                    while time.monotonic()<until:oi_service(time.time_ns());flush();time.sleep(.25)
                    delay=min(30,delay*2)
                finally:
                    if ingress:ingress.close()
                    elif ws:ws.close()
    finally:
        for id,e,j in lanes:j.close()
if __name__=="__main__":main()
