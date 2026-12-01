"""Bounded, ordered public L2 ingress independent of RSI dependencies."""
import queue,threading,time
class TransportGap(RuntimeError):
    pass

class TradeIngress:
    def __init__(self,ws,websocket,capacity=2048,clock=time.time):
        self.ws=ws;self.websocket=websocket;self.clock=clock
        self.items=queue.Queue(maxsize=capacity);self.stop=threading.Event()
        self.failure=None;self.peak=0
        self.thread=threading.Thread(target=self.read,daemon=True,name="l2-ingress")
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

