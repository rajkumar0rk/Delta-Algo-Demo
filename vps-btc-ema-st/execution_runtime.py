"""Demo runtime helpers: isolated read workers and uncredentialed mark feed.

Only the Bot owner thread may reconcile positions or submit orders.
"""
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import deque

from public_market import _timestamp, MarketDataError
from signals import quantize_stop

DEMO_MARK_URL = "wss://socket-ind-pub.testnet.deltaex.org"


class DemoMarkFeed:
    def __init__(self, symbol, wake, max_age=4):
        if symbol not in ("BTCUSD", "ETHUSD"):
            raise ValueError("Unsupported Demo mark symbol")
        self.symbol = "MARK:" + symbol
        self.wake = wake
        self.max_age = max_age
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.sample = None
        self.history = deque(maxlen=2048)
        self.thread = None

    def accept(self, message, now=None):
        if not isinstance(message, dict) or message.get("type") != "mark_price" or message.get("sy") != self.symbol:
            return False
        now = time.time() if now is None else now
        try:
            mark = float(message["p"])
            stamp = _timestamp(message["ts"])
            if not math.isfinite(mark) or mark <= 0 or not 0 <= now-stamp <= self.max_age:
                return False
        except (KeyError, TypeError, ValueError, MarketDataError):
            return False
        with self.lock:
            if self.history and stamp <= self.history[-1][1]:
                return False
            self.sample = (mark, stamp)
            self.history.append(self.sample)
        self.wake.set()
        return True

    def latest(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            sample = self.sample
        return sample if sample and 0 <= now-sample[1] <= self.max_age else None

    def samples_between(self, after, through):
        """Ordered observed marks, never invented gap data or future marks."""
        with self.lock:
            lost = len(self.history)==self.history.maxlen and after<self.history[0][1]
            return [p for p in self.history if after<p[1]<=through],lost

    def start(self):
        self.thread = threading.Thread(target=self.run, name="demo-mark-feed", daemon=True)
        self.thread.start()

    def run(self):
        import websocket
        backoff = 1
        while not self.stopped.is_set():
            conn = None
            try:
                conn = websocket.create_connection(DEMO_MARK_URL, timeout=6)
                conn.send(json.dumps({"type":"subscribe","payload":{"channels":[
                    {"name":"mark_price","symbols":[self.symbol]}]}}))
                while not self.stopped.is_set():
                    raw = conn.recv()
                    if not raw:
                        break
                    if self.accept(json.loads(raw)):
                        backoff = 1
            except Exception:
                # The owner thread detects stale/missing marks and uses Demo REST.
                pass
            finally:
                with self.lock:
                    self.sample = None
                self.wake.set()
                if conn:
                    try:
                        conn.close(timeout=1)
                    except Exception:
                        pass
            self.stopped.wait(backoff)
            backoff = min(30, backoff*2)

    def close(self):
        self.stopped.set()
        self.wake.set()


class ReadJobs:
    """At most one in-flight read per named task; no queued backlog."""
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="demo-read")
        self.jobs = {}

    def submit(self, name, fn):
        if name not in self.jobs:
            self.jobs[name] = self.pool.submit(fn)

    def take(self, name):
        future = self.jobs.get(name)
        if future is None or not future.done():
            return False, None
        del self.jobs[name]
        return True, future.result()

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)


def trailing_step(side, entry, best, active, mark, activation, distance, tick):
    """Pure strategy formula shared by live observations and offline replay."""
    active = active or (mark-entry)*side >= activation
    if not active:
        return best, False, None
    best = max(best,mark) if side==1 else min(best,mark)
    target = quantize_stop(best-side*distance,tick,"buy" if side==1 else "sell")
    return best, True, target


class AuditStageError(RuntimeError):
    """Sanitized diagnostics; raw authenticated response/exception never logged."""
    def __init__(self,stage,exc):
        self.stage=stage
        self.error_type=type(exc).__name__
        reason=getattr(exc,"reason",None)
        import re
        self.reason=(reason if isinstance(reason,str) and re.fullmatch(
            r"HTTP_(429|500|502|503|504)|DEMO_READ_TIMEOUT_OR_NETWORK",reason)
            else "AUDIT_READ_OR_VALIDATION_FAILED")
        super().__init__(stage+"_"+self.reason)
    def details(self):
        return dict(stage=self.stage,error_type=self.error_type,reason=self.reason)


class AuditRetry:
    """Monotonic retry schedule, no overlapping jobs and no stale success."""
    def __init__(self):
        self.failures=0;self.next_attempt=0.;self.inflight=False
        self.last_error=None;self.last_success=None
    def due(self,now):return not self.inflight and now>=self.next_attempt
    def started(self):self.inflight=True
    def failed(self,now,detail):
        self.inflight=False;self.failures+=1;self.last_error=dict(detail)
        delay=min(300,15*2**min(5,self.failures-1))
        self.next_attempt=now+delay
        return delay
    def succeeded(self,now):
        prior=self.failures
        self.inflight=False;self.failures=0;self.last_error=None
        self.last_success=now;self.next_attempt=now+60
        return prior
    def snapshot(self,now):
        return dict(status="running" if self.inflight else "degraded" if self.failures else "healthy" if self.last_success is not None else "starting",
                    failures=self.failures,retry_after_s=None if self.inflight else max(0,self.next_attempt-now),
                    last_error=self.last_error,last_success_age_s=None if self.last_success is None else max(0,now-self.last_success))
