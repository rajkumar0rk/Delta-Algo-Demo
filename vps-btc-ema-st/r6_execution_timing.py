"""Timestamp and execution evidence for public R6 paper fills only."""
import math,time
from oi_book import BadBook
NS=10**9
MAX_BOOK_AGE_NS=5*NS
MAX_LOCAL_QUEUE_NS=2*NS
MAX_CLOCK_SKEW_NS=NS
def exchange_ns(raw):
    # Delta documents integer microseconds on ob_updates.
    if isinstance(raw,bool):raise BadBook("invalid_book_timestamp")
    try:n=int(raw)
    except (ValueError,TypeError,OverflowError):raise BadBook("missing_book_timestamp")
    if not 10**15<=n<10**16:raise BadBook("invalid_book_timestamp")
    return n*1000
def book_timestamp(msg,received_ns,processing_ns):
    stamp=exchange_ns(msg.get("ts"))
    if received_ns-stamp < -MAX_CLOCK_SKEW_NS:raise BadBook("book_clock_skew")
    if processing_ns-stamp>MAX_BOOK_AGE_NS:raise BadBook("stale_exchange_book")
    if not 0<=processing_ns-received_ns<=MAX_LOCAL_QUEUE_NS:raise BadBook("stale_local_book_queue")
    return stamp
def decision_evidence(engine,events,received_ns,exchange_stamp,processed_ns,seq):
    """Add evidence without changing the frozen engine or journal schema."""
    for e in events:
        kind=e.get("kind")
        if kind in ("entry_requested","exit_requested"):
            p=engine.state.get("pending")
            if p:
                d=dict(trigger_receive_ns=received_ns,trigger_exchange_ns=exchange_stamp,trigger_processing_ns=processed_ns,trigger_seq=seq,eligible_fill_ns=p[0],reason=p[2])
                engine.state["execution_timing"]=d;e["timing"]=dict(d)
        elif kind in ("entry","trade_closed"):
            previous=engine.state.pop("execution_timing",None)
            e["timing"]=dict(fill_receive_ns=received_ns,fill_exchange_ns=exchange_stamp,fill_processing_ns=processed_ns,fill_seq=seq)
            if previous:
                e["timing"].update(previous)
                e["timing"]["observed_trigger_to_fill_ms"]=(received_ns-previous["trigger_receive_ns"])/1e6
                e["timing"]["eligible_to_fill_ms"]=(received_ns-previous["eligible_fill_ns"])/1e6
        elif kind=="market_data_gap":engine.state.pop("execution_timing",None)
