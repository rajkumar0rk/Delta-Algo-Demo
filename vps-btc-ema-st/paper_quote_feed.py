"""Production-only paper quotes; mark, L1 and last price retain distinct timestamps."""
import json
import os
import math
import threading
import time
from collections import deque
from public_market import _timestamp, MarketDataError, validate_futures_quote

PRODUCTION_WS = "wss://public-socket.india.delta.exchange"


class PaperQuoteFeed:
    def __init__(self, symbol, wake, max_age=15):
        if symbol not in ("BTCUSD","ETHUSD"):
            raise ValueError("Unsupported paper symbol")
        self.symbol=symbol
        self.wake=wake
        self.max_age=max_age
        self.lock=threading.Lock()
        self.stopped=threading.Event()
        self.parts={}
        self.queue=deque(maxlen=2048)
        self.dropped=0
        self.last_mark_queued=0
        self.thread=None

    def snapshot_locked(self,now):
        if not all(k in self.parts for k in ("mark","book","last")):
            return None
        mark,mt=self.parts["mark"]
        book,bt=self.parts["book"]
        last,lt=self.parts["last"]
        if not (0<=now-mt<=min(4,self.max_age) and
                0<=now-bt<=min(7,self.max_age) and
                0<=now-lt<=min(10,self.max_age)):
            return None
        ticker={"symbol":self.symbol,"close":last,"mark_price":mark,
                "timestamp":mt,"quotes":book}
        try:
            last,mark,q=validate_futures_quote(ticker,self.symbol,self.max_age,now=now)
        except MarketDataError:
            return None
        q.update(book_timestamp=bt,last_timestamp=lt,transport="websocket",
                 observed_at=now)
        return last,mark,q

    def accept(self,message,now=None):
        now=time.time() if now is None else now
        if not isinstance(message,dict):return False
        try:
            kind=message.get("type")
            stamp=_timestamp(message["ts"])
            if not 0<=now-stamp<=self.max_age:return False
            if kind=="mark_price" and message.get("sy")=="MARK:"+self.symbol:
                name="mark";value=float(message["p"])
                vals=(value,)
            elif kind=="ob_l1" and message.get("sy")==self.symbol:
                name="book"
                value={"best_bid":float(message["bp"]),"best_ask":float(message["ap"]),
                       "bid_size":float(message["bs"]),"ask_size":float(message["as"])}
                vals=tuple(value.values())
            elif kind=="ticker":
                row=next(x for x in message["d"] if x.get("s")==self.symbol)
                name="last";value=float(row["ohlc"][3]);vals=(value,)
            else:return False
            if not all(math.isfinite(x) and x>0 for x in vals):return False
        except (KeyError,TypeError,ValueError,StopIteration,IndexError,MarketDataError):
            return False
        with self.lock:
            previous=self.parts.get(name)
            if previous and stamp<=previous[1]:return False
            self.parts[name]=(value,stamp)
            snapshot=self.snapshot_locked(now)
            if snapshot and snapshot[2]["timestamp"]>self.last_mark_queued:
                if len(self.queue)==self.queue.maxlen:self.dropped+=1
                self.queue.append(snapshot)
                self.last_mark_queued=snapshot[2]["timestamp"]
                self.wake.set()
        return True

    def latest(self,now=None):
        with self.lock:
            return self.snapshot_locked(time.time() if now is None else now)

    def drain(self):
        with self.lock:
            result=list(self.queue);self.queue.clear()
            dropped=self.dropped;self.dropped=0
        return result,dropped

    def start(self):
        self.thread=threading.Thread(target=self.run,name="paper-production-ws",daemon=True)
        self.thread.start()

    def run(self):
        import websocket
        backoff=1
        from resilient_public_client import StreamFailover
        shared=os.environ.get('DELTA_RESILIENT_PUBLIC_FEED')=='1'
        feed=StreamFailover() if shared else None
        while not self.stopped.is_set():
            conn=None
            try:
                conn=feed.connect(websocket,timeout=7) if feed else websocket.create_connection(PRODUCTION_WS,timeout=7)
                conn.send(json.dumps({"type":"subscribe","payload":{"channels":[
                    {"name":"mark_price","symbols":["MARK:"+self.symbol]},
                    {"name":"ob_l1","symbols":[self.symbol]},
                    {"name":"ticker","symbols":[self.symbol]}]}}))
                last_valid=time.monotonic()
                while not self.stopped.is_set():
                    raw=conn.recv()
                    if not raw:break
                    if self.accept(json.loads(raw)):backoff=1
                    if self.latest() is not None:last_valid=time.monotonic()
                    if time.monotonic()-last_valid>15:raise RuntimeError('incomplete quote feed')
            except Exception:
                pass
            finally:
                with self.lock:self.parts.clear()
                # Preserve already observed protective-stop samples; the consumer
                # still rejects expired samples and refuses stale new entries.
                if feed:feed.failed()
                self.wake.set()
                if conn:
                    try:conn.close(timeout=1)
                    except Exception:pass
            self.stopped.wait(backoff)
            backoff=min(30,backoff*2)

    def close(self):
        self.stopped.set();self.wake.set()
