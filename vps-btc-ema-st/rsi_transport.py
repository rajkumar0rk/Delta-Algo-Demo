"""Common transport for the eight RSI paper lanes. No exchange order API.
Ordering and gap semantics stay identical to the existing resilient clients.
"""
import json,os,time
from public_market import _timestamp
from resilient_public_client import StreamFailover
from runtime_safety import RiskObservation
from paper_fast_stop import immediate_stop
from paper_quote_evidence import QuoteEvidenceWorker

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
    while True:
        ws=None
        try:
            ws=feed.connect(websocket,timeout=8)
            ws.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"trades","symbols":[symbol]}]}}))
            ws.settimeout(.25)
            last_trade=time.monotonic();runner.reorder=reorder_factory()
            while True:
                msg=None
                try:msg=json.loads(ws.recv())
                except websocket.WebSocketTimeoutException:pass
                now=time.time()
                if isinstance(msg,dict) and msg.get("type")=="trades" and msg.get("sy")==symbol:
                    at=_timestamp(msg["t"]);price=float(msg["p"])
                    shadow.observe(engine.state.get("position"),price,at,now)
                    result=runner.reorder.push(price,at,now)
                    if result=="accepted":
                        last_trade=time.monotonic();backoff=1
                        if fast_stop:immediate_stop(engine,runner,price,at,now)
                    elif result=="late":runner.handle_late(now,at)
                    elif result=="overflow":raise RuntimeError("trade reorder buffer overflow")
                for price,at in runner.reorder.ready(now):
                    if not runner.trade(price,at,time.time()):runner.handle_late(time.time(),at)
                if time.monotonic()-last_trade>10:raise RuntimeError("trade feed stale")
        except (KeyboardInterrupt,SystemExit):raise
        except Exception as exc:
            engine.event("feed_interrupted",error_type=type(exc).__name__)
            runner.disconnect()
            feed.failed()
            time.sleep(backoff);backoff=min(30,backoff*2)
        finally:
            if ws:
                try:ws.close(timeout=1)
                except Exception:pass

def transport_metrics(runner):
    feed=getattr(runner,"feed",None);shadow=getattr(runner,"shadow",None)
    if feed is None or shadow is None:return {}
    quotes=getattr(runner,'quote_evidence',None)
    return dict(shared_public_feed=True,resilient_public_feed=True,public_feed_endpoint=feed.source,
        raw_stop_shadow_crossings=shadow.crossings,raw_stop_shadow_age_s=shadow.max_receive_age_s,
        common_transport=True,runtime_revision=2,shared_live_indicators_enabled=bool(os.environ.get('DELTA_SHARED_INDICATOR_CACHE')),receive_time_stop_enabled=getattr(runner,'fast_stop_enabled',False),**(quotes.status() if quotes else {}))
