import sys,queue,time,threading
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from rsi_transport import TradeIngress,TransportGap,timing_gap
from rsi_version_c_runner import TradeReorder

class SocketTimeout(Exception):pass
class WSModule:WebSocketTimeoutException=SocketTimeout
class Socket:
    def __init__(self,rows):
        self.rows=queue.Queue()
        for r in rows:self.rows.put(r)
        self.closed=False
    def recv(self):
        if self.closed:return ""
        try:return self.rows.get(timeout=.02)
        except queue.Empty:raise SocketTimeout
    def close(self,timeout=1):self.closed=True

def test_receive_is_independent_and_ordered_during_consumer_stall():
    ws=Socket(["first","second","third"])
    ingress=TradeIngress(ws,WSModule)
    ingress.start()
    try:
        deadline=time.monotonic()+1
        while ingress.items.qsize()<3 and time.monotonic()<deadline:time.sleep(.005)
        assert ingress.items.qsize()==3
        rows=[ingress.take() for _ in range(3)]
        assert [r[0] for r in rows]==["first","second","third"]
        assert rows[0][1]<=rows[1][1]<=rows[2][1]
    finally:ingress.close()

def test_queue_overflow_is_explicit_gap_not_silent_drop():
    ingress=TradeIngress(Socket(["a","b"]),WSModule,capacity=1)
    ingress.start()
    try:
        ingress.thread.join(1)
        with pytest.raises(TransportGap,match="ingress_queue_overflow"):ingress.take()
    finally:ingress.close()

def test_freshness_and_reorder_not_relaxed():
    assert TradeReorder().window==2
    assert timing_gap(100,101,102) is None
    assert timing_gap(100,106,106)=="upstream_trade_stale"
    assert timing_gap(100,101,106)=="local_processing_stale"
    assert timing_gap(101,100,102)=="future_exchange_timestamp"
    assert timing_gap(100,103,105) is None
