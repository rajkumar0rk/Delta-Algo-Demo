"""Bounded single-writer RSI journal. Only telemetry is asynchronous.
All state mutations and events retain synchronous durability barriers.
Never use this wrapper for exchange-order intents.
"""
import copy,queue,threading
from types import SimpleNamespace

class AsyncPaperJournal:
    def __init__(self,path,factory=None):
        if factory is None:
            from rsi_version_c_runner import Journal
            factory=Journal
        self._queue=queue.Queue(maxsize=8);self._ready=threading.Event()
        self._error=None;self._closed=False;self.saved=None
        self._thread=threading.Thread(target=self._worker,args=(path,factory),daemon=True,name="paper-journal")
        self._thread.start();self._ready.wait(15);self._check()
        if not self._ready.is_set():raise RuntimeError("journal start timeout")
    def _check(self):
        if self._error is not None:raise RuntimeError("paper journal writer failed") from self._error
        if self._closed:raise RuntimeError("journal closed")
    def _worker(self,path,factory):
        j=None
        try:
            j=factory(path);self.saved=copy.deepcopy(j.saved);self._ready.set()
            while True:
                job=self._queue.get()
                if job is None:break
                state,events,hb,done=job
                try:j.save(SimpleNamespace(state=state,events=events),hb)
                except BaseException as exc:
                    self._error=exc;raise
                finally:
                    if done:done.set()
        except BaseException as exc:self._error=exc;self._ready.set()
        finally:
            if j is not None:j.close()
    def save(self,engine,heartbeat=None):
        self._check()
        changed=self.saved!=engine.state or bool(engine.events)
        if not changed and heartbeat is None:return
        state=copy.deepcopy(engine.state);events=copy.deepcopy(engine.events);hb=copy.deepcopy(heartbeat)
        done=threading.Event() if changed else None
        # A dropped heartbeat is safer than blocking a risk decision. State
        # transitions are NEVER dropped or reordered.
        if not changed:
            try:self._queue.put_nowait((state,events,hb,None))
            except queue.Full:pass
            return
        self._queue.put((state,events,hb,done),timeout=5)
        if not done.wait(10):raise RuntimeError("journal durability barrier timeout")
        self._check();self.saved=state;engine.events.clear()
    def close(self):
        if self._closed:return
        self._check();self._queue.put(None,timeout=5);self._thread.join(15)
        if self._thread.is_alive():raise RuntimeError("journal shutdown timeout")
        self._check();self._closed=True
