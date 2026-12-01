"""Independent sequence+CRC L2 receive-time R19 runner; no private API."""
import argparse,json,time,os
from pathlib import Path
from oi_book import DeltaBook,BadBook
from eth_flow_reversal_r19 import Engine,ID,NS,metrics,HOLD
from async_paper_journal import AsyncPaperJournal as Journal
from l2_ingress import TradeIngress
from r6_execution_timing import book_timestamp,decision_evidence
from public_market import PublicMarket
from paper_quote_feed import PRODUCTION_WS

def new_book():
    return DeltaBook("ETHUSD")

def main(engine_class=Engine,profile=ID):
    import websocket
    p=argparse.ArgumentParser();p.add_argument("--state-dir",type=Path,required=True);args=p.parse_args()
    if args.state_dir.name!=profile or os.environ.get("TRADING_ENABLED","false").lower()!="false":raise RuntimeError("paper only")
    c=PublicMarket()
    try:
        product=c.product("ETHUSD")
        if product["symbol"]!="ETHUSD" or product["contract_type"]!="perpetual_futures" or float(product["contract_value"])!=.01:raise ValueError("lot mismatch")
    finally:c.session.close()
    j=Journal(args.state_dir);e=engine_class(j.saved);e.gap(time.time_ns(),"restart")
    channels=[dict(name=n,symbols=["ETHUSD"]) for n in ("ob_updates","trades","funding_rate")]+[dict(name="spot_price",symbols=[".DEETHUSD"])]
    last_hb=0.;delay=1
    max_local_queue_ms=0.;max_exchange_book_age_ms=0.;last_book_receive_ns=None;last_exchange_book_ns=None
    def heartbeat():
        t=time.time_ns();fresh=e.last is not None and 0<=t-e.last<=5*NS
        rate=e.state.get("funding_rate");idx=e.state.get("index");pos=e.state["position"]
        f=metrics(e.rows,*e.quote) if e.quote else dict(sample_count=0,signal_ready=False)
        f.update(book_verified=fresh,gaps=e.gaps,trades_observed=e.trade_count,next_eligible_entry=e.state["cool"]/NS,remaining_hold_s=max(0,(pos["entry_ns"]+HOLD-t)/NS) if pos else None,funding_rate=rate[1] if rate and 0<=t-rate[0]<=300*NS else None,index_price=idx[1] if idx and 0<=t-idx[0]<=300*NS else None)
        f.update(e.extra_metrics(t))
        return dict(now=t/NS,profile=profile,asset="ETH",symbol="ETHUSD",paper=True,trading_enabled=False,market_data_status="healthy" if fresh else "degraded",market_data_source="india_production_public_l2",execution_transport="websocket",execution_timing_revision=2,max_local_queue_ms=max_local_queue_ms,max_exchange_book_age_ms=max_exchange_book_age_ms,last_book_receive_ns=last_book_receive_ns,last_exchange_book_ns=last_exchange_book_ns,**j.metrics(),shared_l2_relay=bool(os.environ.get("DELTA_SHARED_L2_URL")),book_verified=fresh,flow_metrics=f,last_trade_price=sum(e.quote)/2 if e.quote else None,last_trade_at=e.last/NS if e.last else None,best_bid=e.quote[0] if e.quote else None,best_ask=e.quote[1] if e.quote else None,paper_account=e.snapshot(),sample_count=len(e.rows),signal_ready=f["signal_ready"],trades_observed=e.trade_count)
    j.save(e,heartbeat())
    try:
        while True:
            ws=None;ingress=None;book=new_book();connected=time.monotonic()
            try:
                ws=websocket.create_connection(os.environ.get('DELTA_SHARED_L2_URL',PRODUCTION_WS),timeout=8);ws.send(json.dumps({"type":"subscribe","payload":{"channels":channels}}));ws.send('{"type":"enable_heartbeat"}');ws.settimeout(.25)
                ingress=TradeIngress(ws,websocket,clock=time.time_ns);ingress.start()
                while True:
                    msg=None;item=ingress.take()
                    t=time.time_ns()
                    if item is not None:
                        raw,t=item;msg=json.loads(raw)
                        if not 0<=time.time_ns()-t<=2*NS:raise BadBook("stale_local_message_queue")
                    if e.last is not None and (t<e.last or t-e.last>5*NS):raise BadBook("book_silence_or_clock")
                    if isinstance(msg,dict):
                        typ=msg.get("type")
                        if typ=="ob_updates" and msg.get("sy")=="ETHUSD":
                            stamp=book_timestamp(msg,t,time.time_ns())
                            if msg.get("action")=="snapshot" and book.seq is not None:
                                e.gap(t,"new_snapshot");e.state.pop("execution_timing",None)
                            book.update(msg);b,a=book.levels()
                            processed=time.time_ns();book_timestamp(msg,t,processed)
                            last_book_receive_ns=t;last_exchange_book_ns=stamp
                            max_local_queue_ms=max(max_local_queue_ms,(processed-t)/1e6)
                            max_exchange_book_age_ms=max(max_exchange_book_age_ms,(processed-stamp)/1e6)
                            n=len(e.events);e.book(t,b,a)
                            decision_evidence(e,e.events[n:],t,stamp,processed,book.seq);delay=1
                        elif typ=="trades" and msg.get("sy")=="ETHUSD":e.trade(msg)
                        elif typ in ("funding_rate","spot_price"):e.public(t,msg)
                    if e.last is not None and time.time_ns()-e.last>5*NS:raise BadBook("book_silence")
                    if e.last is None and time.monotonic()-connected>10:raise BadBook("initial_book_silence")
                    if time.monotonic()-last_hb>=2:
                        j.save(e,heartbeat());last_hb=time.monotonic()
                    elif e.events or e.state.get("pending")!=(j.saved or {}).get("pending") or e.state.get("position")!=(j.saved or {}).get("position"):j.save(e)
            except (KeyboardInterrupt,SystemExit):raise
            except Exception as ex:
                e.gap(time.time_ns(),type(ex).__name__+":"+str(ex)[:100] if isinstance(ex,BadBook) else type(ex).__name__);e.state.pop("execution_timing",None);last_book_receive_ns=None;last_exchange_book_ns=None;j.save(e,heartbeat())
                if ingress:
                    ingress.close();ingress=None;ws=None
                elif ws:
                    try:ws.close(timeout=1)
                    except Exception:pass
                    ws=None
                pause=max(delay,120) if getattr(ex,"status_code",None) in (403,429) else delay
                until=time.monotonic()+pause
                while time.monotonic()<until:
                    if time.monotonic()-last_hb>=2:
                        j.save(e,heartbeat());last_hb=time.monotonic()
                    time.sleep(min(.25,max(0,until-time.monotonic())))
                delay=min(30,delay*2)
            finally:
                if ingress:ingress.close()
                elif ws:
                    try:ws.close(timeout=1)
                    except Exception:pass
    finally:j.close()
if __name__=="__main__":main()
