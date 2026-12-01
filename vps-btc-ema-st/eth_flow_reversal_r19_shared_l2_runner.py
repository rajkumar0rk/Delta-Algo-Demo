"""Independent sequence+CRC L2 receive-time R19 runner; no private API."""
import argparse,json,time,os
from pathlib import Path
from oi_book import DeltaBook,BadBook
from eth_flow_reversal_r19 import Engine,ID,NS,metrics,HOLD
from rsi_version_c_runner import Journal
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
    def heartbeat():
        t=time.time_ns();fresh=e.last is not None and 0<=t-e.last<=5*NS
        rate=e.state.get("funding_rate");idx=e.state.get("index");pos=e.state["position"]
        f=metrics(e.rows,*e.quote) if e.quote else dict(sample_count=0,signal_ready=False)
        f.update(book_verified=fresh,gaps=e.gaps,trades_observed=e.trade_count,next_eligible_entry=e.state["cool"]/NS,remaining_hold_s=max(0,(pos["entry_ns"]+HOLD-t)/NS) if pos else None,funding_rate=rate[1] if rate and 0<=t-rate[0]<=300*NS else None,index_price=idx[1] if idx and 0<=t-idx[0]<=300*NS else None)
        f.update(e.extra_metrics(t))
        return dict(now=t/NS,profile=profile,asset="ETH",symbol="ETHUSD",paper=True,trading_enabled=False,market_data_status="healthy" if fresh else "degraded",market_data_source="india_production_public_l2",execution_transport="websocket",shared_l2_relay=bool(os.environ.get("DELTA_SHARED_L2_URL")),book_verified=fresh,flow_metrics=f,last_trade_price=sum(e.quote)/2 if e.quote else None,last_trade_at=e.last/NS if e.last else None,best_bid=e.quote[0] if e.quote else None,best_ask=e.quote[1] if e.quote else None,paper_account=e.snapshot(),sample_count=len(e.rows),signal_ready=f["signal_ready"],trades_observed=e.trade_count)
    j.save(e,heartbeat())
    try:
        while True:
            ws=None;book=new_book();connected=time.monotonic()
            try:
                ws=websocket.create_connection(os.environ.get('DELTA_SHARED_L2_URL',PRODUCTION_WS),timeout=8);ws.send(json.dumps({"type":"subscribe","payload":{"channels":channels}}));ws.send('{"type":"enable_heartbeat"}');ws.settimeout(.25)
                while True:
                    msg=None
                    try:
                        raw=ws.recv()
                        t=time.time_ns()
                        if not raw:raise BadBook("socket_closed")
                        msg=json.loads(raw)
                    except websocket.WebSocketTimeoutException:t=time.time_ns()
                    if e.last is not None and (t<e.last or t-e.last>5*NS):raise BadBook("book_silence_or_clock")
                    if isinstance(msg,dict):
                        typ=msg.get("type")
                        if typ=="ob_updates" and msg.get("sy")=="ETHUSD":
                            if msg.get("action")=="snapshot" and book.seq is not None:e.gap(t,"new_snapshot")
                            book.update(msg);b,a=book.levels();e.book(t,b,a);delay=1
                        elif typ=="trades" and msg.get("sy")=="ETHUSD":e.trade(msg)
                        elif typ in ("funding_rate","spot_price"):e.public(t,msg)
                    if e.last is None and time.monotonic()-connected>10:raise BadBook("initial_book_silence")
                    if time.monotonic()-last_hb>=2:
                        j.save(e,heartbeat());last_hb=time.monotonic()
                    elif e.events:j.save(e)
            except (KeyboardInterrupt,SystemExit):raise
            except Exception as ex:
                e.gap(time.time_ns(),type(ex).__name__+":"+str(ex)[:100] if isinstance(ex,BadBook) else type(ex).__name__);j.save(e,heartbeat())
                if ws:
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
                if ws:
                    try:ws.close(timeout=1)
                    except Exception:pass
    finally:j.close()
if __name__=="__main__":main()
