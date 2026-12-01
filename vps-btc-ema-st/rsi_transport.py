"""Common transport for the eight RSI paper lanes. No exchange order API.
Ordering and gap semantics stay identical to the existing resilient clients.
"""
import json,os,time,queue,threading
from public_market import _timestamp
from resilient_public_client import StreamFailover
from runtime_safety import RiskObservation
from paper_fast_stop import immediate_stop,gap_quote_stop
from paper_quote_evidence import QuoteEvidenceWorker

# Keep exchange timestamps, socket receipt and strategy processing distinct.
# A bounded queue never hides a gap by dropping trades.
class TransportGap(RuntimeError):
    pass

class TradeIngress:
    def __init__(self,ws,websocket,capacity=2048,clock=time.time):
        self.ws=ws;self.websocket=websocket;self.clock=clock
        self.items=queue.Queue(maxsize=capacity);self.stop=threading.Event()
        self.failure=None;self.peak=0
        self.thread=threading.Thread(target=self.read,daemon=True,name="rsi-trade-ingress")
    def start(self):self.thread.start()
    def read(self):
        try:
            while not self.stop.is_set():
                try:raw=self.ws.recv()
                except self.websocket.WebSocketTimeoutException:continue
                received=self.clock()
                if not raw:raise TransportGap("socket_closed")
                try:self.items.put_nowait((raw,received))
                except queue.Full:raise TransportGap("ingress_queue_overflow")
                self.peak=max(self.peak,self.items.qsize())
        except Exception as exc:
            if not self.stop.is_set():
                self.failure=str(exc) if isinstance(exc,TransportGap) else type(exc).__name__
    def take(self,timeout=.05):
        if self.failure:raise TransportGap(self.failure)
        try:item=self.items.get(timeout=timeout)
        except queue.Empty:item=None
        if self.failure:raise TransportGap(self.failure)
        return item
    def close(self):
        self.stop.set()
        try:self.ws.close(timeout=1)
        except Exception:pass
        self.thread.join(2)
        if self.thread.is_alive():raise RuntimeError("trade ingress shutdown timeout")

def timing_gap(at,received,now):
    # The existing freshness limit remains 5 seconds; no stale execution.
    if at>received:return "future_exchange_timestamp"
    if received-at>5:return "upstream_trade_stale"
    if now-at>5:return "local_processing_stale"
    return None

def run_transport(engine,runner,symbol,websocket,reorder_factory):
    worker=QuoteEvidenceWorker(symbol,websocket)
    runner.quote_evidence=worker.evidence;worker.start()
    try:return _run_trades(engine,runner,symbol,websocket,reorder_factory)
    finally:worker.close()


def _run_trades(engine,runner,symbol,websocket,reorder_factory):
    feed=StreamFailover();shadow=RiskObservation()
    runner.feed=feed;runner.shadow=shadow
    runner.disconnect()
    backoff=1
    fast_stop=os.environ.get('DELTA_PAPER_FAST_STOP')=='1'
    runner.fast_stop_enabled=fast_stop
    gap_protection=os.environ.get('DELTA_PAPER_GAP_QUOTE_STOP')=='1'
    runner.gap_quote_stop_enabled=gap_protection
    runner.gap_quote_stops=0
    runner.ingress_stats=dict(ingress_peak=0,max_upstream_age_s=0.,max_processing_queue_s=0.,max_dispatch_age_s=0.,transport_gap_count=0,last_transport_gap=None)
    stats=runner.ingress_stats
    while True:
        ws=None;ingress=None
        try:
            ws=feed.connect(websocket,timeout=2 if gap_protection else 8)
            ws.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"trades","symbols":[symbol]}]}}))
            ws.settimeout(.25)
            last_trade=time.monotonic();runner.reorder=reorder_factory()
            ingress=TradeIngress(ws,websocket);ingress.start()
            while True:
                before_take=time.time()
                item=ingress.take()
                now=time.time()
                stats["ingress_peak"]=max(stats["ingress_peak"],ingress.peak)
                if item is not None:
                    raw,received=item
                    msg=json.loads(raw)
                    if isinstance(msg,dict) and msg.get("type")=="trades" and msg.get("sy")==symbol:
                        at=_timestamp(msg["t"]);price=float(msg["p"])
                        stats["max_upstream_age_s"]=max(stats["max_upstream_age_s"],round(received-at,6))
                        stats["max_processing_queue_s"]=max(stats["max_processing_queue_s"],round(now-received,6))
                        reason=timing_gap(at,received,now)
                        if reason:raise TransportGap(reason)
                        shadow.observe(engine.state.get("position"),price,at,now)
                        result=runner.reorder.push(price,at,now)
                        if result=="accepted":
                            last_trade=time.monotonic();backoff=1
                            if fast_stop:immediate_stop(engine,runner,price,at,now)
                        elif result=="late":raise TransportGap("trade_beyond_reorder_window")
                        elif result=="overflow":raise TransportGap("trade_reorder_overflow")
                # Refresh the clock after any synchronous risk/journal work.
                # Never replay an expired buffered trade or continue with an
                # invalidated candle after a confirmed gap.
                for price,at in runner.reorder.ready(received if item is not None else before_take):
                    dispatch=time.time()
                    stats["max_dispatch_age_s"]=max(stats["max_dispatch_age_s"],round(dispatch-at,6))
                    if dispatch-at>5:raise TransportGap("reorder_dispatch_stale")
                    if not runner.trade(price,at,dispatch):raise TransportGap("ordered_trade_rejected")
                now=time.time()
                if gap_protection and time.monotonic()-last_trade>3:
                    if gap_quote_stop(engine,runner,now):runner.gap_quote_stops+=1
                if time.monotonic()-last_trade>10:raise RuntimeError("trade feed stale")
        except (KeyboardInterrupt,SystemExit):raise
        except Exception as exc:
            reason=str(exc) if isinstance(exc,TransportGap) else type(exc).__name__
            stats["transport_gap_count"]+=1;stats["last_transport_gap"]=reason
            engine.event("feed_interrupted",error_type=type(exc).__name__,reason=reason,ingress=dict(stats))
            runner.disconnect()
            feed.failed()
            if ingress:
                ingress.close();ingress=None;ws=None
            elif ws:
                try:ws.close(timeout=1)
                except Exception:pass
                ws=None
            if gap_protection:
                end=time.monotonic()+backoff
                while time.monotonic()<end:
                    if gap_quote_stop(engine,runner,time.time()):runner.gap_quote_stops+=1
                    time.sleep(min(.1,max(0,end-time.monotonic())))
            else:time.sleep(backoff)
            backoff=min(30,backoff*2)
        finally:
            if ingress:ingress.close()
            elif ws:
                try:ws.close(timeout=1)
                except Exception:pass

def transport_metrics(runner):
    feed=getattr(runner,"feed",None);shadow=getattr(runner,"shadow",None)
    if feed is None or shadow is None:return {}
    quotes=getattr(runner,'quote_evidence',None)
    return dict(shared_public_feed=True,resilient_public_feed=True,public_feed_endpoint=feed.source,
        raw_stop_shadow_crossings=shadow.crossings,raw_stop_shadow_age_s=shadow.max_receive_age_s,
        common_transport=True,runtime_revision=3,gap_quote_stop_enabled=getattr(runner,"gap_quote_stop_enabled",False),gap_quote_stops=getattr(runner,"gap_quote_stops",0),shared_live_indicators_enabled=bool(os.environ.get('DELTA_SHARED_INDICATOR_CACHE')),receive_time_stop_enabled=getattr(runner,'fast_stop_enabled',False),**(quotes.status() if quotes else {}),**getattr(runner,"ingress_stats",{}),isolated_trade_ingress=True)
