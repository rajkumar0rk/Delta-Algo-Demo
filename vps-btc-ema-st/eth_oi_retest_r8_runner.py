"""Public-only ETH L2 paper runner. No exchange credentials, no orders."""
import argparse,json,time,math,os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import requests
from oi_book import DeltaBook,BadBook
from eth_oi_retest_r8 import Engine,ID,NS
from async_paper_journal import AsyncPaperJournal as Journal
from public_market import PublicMarket,_timestamp
from paper_quote_feed import PRODUCTION_WS
from l2_ingress import TradeIngress,TransportGap
from r6_execution_timing import book_timestamp,decision_evidence

def new_book():
    return DeltaBook("ETHUSD")

def poll_oi():
    # Keep the frozen cadence and independent sequence-validated L2 feed.
    # Only the public product and OI REST reads use the resilient hub.
    c=PublicMarket()
    try:obj=c.ticker("ETHUSD")
    finally:c.session.close()
    if obj["symbol"]!="ETHUSD":raise ValueError("wrong OI symbol")
    # Reject a stale ticker; capture the actual completed observation time.
    observed=time.time_ns();stamp=_timestamp(obj["timestamp"])
    if not -1<=observed/NS-stamp<=15:raise ValueError("stale OI ticker")
    x=float(obj["oi"])
    if not math.isfinite(x) or x<=0:raise ValueError("invalid OI")
    return observed,x

def main():
    import websocket
    p=argparse.ArgumentParser();p.add_argument("--state-dir",required=True,type=Path);args=p.parse_args()
    if args.state_dir.name!=ID or os.environ.get("TRADING_ENABLED","false").lower()!="false":raise RuntimeError("paper-only lane")
    client=PublicMarket()
    try:
        product=client.product("ETHUSD")
        assert product["symbol"]=="ETHUSD" and product["contract_type"]=="perpetual_futures" and float(product["contract_value"])==.01
    finally:client.session.close()
    j=Journal(args.state_dir);e=Engine(j.saved);e.gap(time.time_ns(),"restart")
    channels=[dict(name=n,symbols=["ETHUSD"]) for n in ("ob_updates","trades","funding_rate")]+[dict(name="spot_price",symbols=[".DEETHUSD"])]
    # Frozen reference sampled OI at 10-minute cadence. Faster sampling is
    # explicitly a candidate, not a silent parameter change.
    oi_interval=int(os.environ.get("DELTA_OI_POLL_SECONDS","600"))
    if oi_interval!=600:raise ValueError("frozen OI cadence must be 600 seconds")
    if not os.environ.get("DELTA_SHARED_L2_URL"):raise RuntimeError("shared L2 relay required")
    last_heartbeat=0.;next_oi=0.;future=None;delay=1
    oi_ready=None;last_exchange_ns=None;last_received_ns=None;max_queue_ms=0.;max_book_age_ms=0.;max_journal_ms=0.
    def heartbeat():
        t=time.time_ns();rate=e.state.get("funding_rate");idx=e.state.get("index")
        fresh=e.last is not None and 0<=t-e.last<=5*NS
        oi_ok=bool(e.ois and t-e.ois[-1][0]<=900*NS)
        rate_ok=bool(rate and t-rate[0]<=300*NS and rate[2]>t)
        idx_ok=bool(idx and t-idx[0]<=300*NS)
        return dict(now=t/NS,profile=ID,asset="ETH",symbol="ETHUSD",paper=True,trading_enabled=False,
                    market_data_status="healthy" if fresh and oi_ok and rate_ok and idx_ok else "warming" if fresh else "degraded",
                    market_data_source="india_production_public_l2",execution_transport="websocket",execution_timing_revision=1,last_exchange_book_ns=last_exchange_ns,last_book_receive_ns=last_received_ns,max_local_queue_ms=max_queue_ms,max_exchange_book_age_ms=max_book_age_ms,max_journal_ms=max_journal_ms,shared_l2_relay=bool(os.environ.get("DELTA_SHARED_L2_URL")),
                    shared_oi_rest=os.environ.get("DELTA_RESILIENT_PUBLIC_FEED")=="1",book_verified=fresh,oi=e.ois[-1][1] if oi_ok else None,oi_age_s=(t-e.ois[-1][0])/NS if e.ois else None,
                    funding_rate=rate[1] if rate_ok else None,index_price=idx[1] if idx_ok else None,oi_poll_interval_s=oi_interval,
                    sample_count=len(e.rows),signal_ready=bool(e.rows and e.rows[0][0]<=t-600*NS and len(e.ois)>=2),
                    last_trade_price=sum(e.quote)/2 if e.quote else None,last_trade_at=e.last/NS if e.last else None,
                    best_bid=e.quote[0] if e.quote else None,best_ask=e.quote[1] if e.quote else None,
                    paper_account=e.snapshot(),retest_metrics=e.retest_metrics(t),**j.metrics(),gaps=e.gaps,trades_observed=e.trade_count)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            def service_oi(cutoff=None):
                nonlocal future,next_oi,oi_ready
                if future is not None and future.done():
                    try:
                        oi_ready=future.result()
                    except Exception as ex:e.event("oi_poll_failed",error_type=type(ex).__name__)
                    future=None
                if oi_ready is not None and (cutoff is None or oi_ready[0]<=cutoff):
                    observed,x=oi_ready;oi_ready=None
                    if 0<=time.time_ns()-observed<=5*NS:
                        e.oi(observed,x);e.event("oi_observed",observed_ns=observed,oi=x)
                    else:e.event("oi_poll_failed",error_type="stale_result")
                if future is None and time.monotonic()>=next_oi:
                    future=pool.submit(poll_oi);next_oi=time.monotonic()+oi_interval
            while True:
                service_oi()
                ws=None;ingress=None;book=new_book();connected=time.monotonic()
                try:
                    ws=websocket.create_connection(os.environ.get('DELTA_SHARED_L2_URL',PRODUCTION_WS),timeout=8);ws.send(json.dumps({"type":"subscribe","payload":{"channels":channels}}));ws.send('{"type":"enable_heartbeat"}');ws.settimeout(.25)
                    ingress=TradeIngress(ws,websocket,clock=time.time_ns);ingress.start()
                    while True:
                        item=ingress.take()
                        t=time.time_ns();msg=None
                        if item is not None:
                            raw,t=item;msg=json.loads(raw)
                        # Never use an OI observation that was still in the future
                        # when this queued book arrived.
                        service_oi(t)
                        if isinstance(msg,dict):
                            typ=msg.get("type")
                            if typ=="ob_updates" and msg.get("sy")=="ETHUSD":
                                processed=time.time_ns()
                                stamp=book_timestamp(msg,t,processed)
                                if last_received_ns is not None and t<last_received_ns:raise BadBook("receive_clock_reversed")
                                if msg.get("action")=="snapshot" and book.seq is not None:
                                    e.gap(t,"new_snapshot");e.state.pop("execution_timing",None)
                                book.update(msg);b,a=book.levels()
                                # CRC work itself must not make an old update executable.
                                processed=time.time_ns();book_timestamp(msg,t,processed)
                                last_exchange_ns=stamp;last_received_ns=t
                                max_queue_ms=max(max_queue_ms,(processed-t)/1e6)
                                max_book_age_ms=max(max_book_age_ms,(processed-stamp)/1e6)
                                n=len(e.events);e.book(t,b,a)
                                decision_evidence(e,e.events[n:],t,stamp,processed,book.seq);delay=1
                            elif typ in ("funding_rate","spot_price"):e.public(t,msg)
                            elif typ=="trades" and msg.get("sy")=="ETHUSD":e.trade_count+=1
                        if (e.last is not None and time.time_ns()-e.last>5*NS) or (e.last is None and time.monotonic()-connected>10):raise BadBook("book_silence")
                        if time.monotonic()-last_heartbeat>=2:
                            started=time.monotonic_ns();j.save(e,heartbeat());max_journal_ms=max(max_journal_ms,(time.monotonic_ns()-started)/1e6);last_heartbeat=time.monotonic()
                        elif e.events or e.state.get("pending")!= (j.saved or {}).get("pending"):
                            started=time.monotonic_ns();j.save(e);max_journal_ms=max(max_journal_ms,(time.monotonic_ns()-started)/1e6)
                except (KeyboardInterrupt,SystemExit):raise
                except Exception as ex:
                    e.gap(time.time_ns(),type(ex).__name__+":"+str(ex)[:100]);e.state.pop("execution_timing",None);last_received_ns=None;last_exchange_ns=None;j.save(e,heartbeat())
                    if ingress:
                        ingress.close();ingress=None;ws=None
                    elif ws:
                        try:ws.close(timeout=1)
                        except Exception:pass
                        ws=None
                    pause=max(delay,120) if getattr(ex,"status_code",None) in (403,429) else delay
                    until=time.monotonic()+pause
                    while time.monotonic()<until:
                        service_oi()
                        if time.monotonic()-last_heartbeat>=2:
                            j.save(e,heartbeat());last_heartbeat=time.monotonic()
                        time.sleep(min(.25,max(0,until-time.monotonic())))
                    delay=min(30,delay*2)
                finally:
                    if ingress:ingress.close()
                    elif ws:
                        try:ws.close(timeout=1)
                        except Exception:pass
    finally:j.close()
if __name__=="__main__":main()
