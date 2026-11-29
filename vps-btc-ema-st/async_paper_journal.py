"""One durable paper journal writer, coalesced noncritical telemetry.
A position, stop or event mutation is acknowledged only after commit.
Superseded telemetry never rolls a durable state backwards.
"""
import copy,queue,threading,time
from types import SimpleNamespace

class AsyncPaperJournal:
    def __init__(self,path,factory=None):
        if factory is None:
            from rsi_version_c_runner import Journal
            factory=Journal
        self._queue=queue.Queue(maxsize=8);self._ready=threading.Event()
        self._condition=threading.Condition();self._telemetry=None;self._generation=0
        self._error=None;self._closed=False;self.saved=None
        self.commits=0;self.max_commit_s=0.;self.telemetry_coalesced=0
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
                with self._condition:
                    while self._queue.empty() and self._telemetry is None:self._condition.wait()
                    try:job=self._queue.get_nowait();critical=True
                    except queue.Empty:
                        job=self._telemetry;self._telemetry=None;critical=False
                if job is None:break
                state,events,hb,done,generation=job
                if not critical and generation!=self._generation:continue
                try:
                    started=time.monotonic()
                    j.save(SimpleNamespace(state=state,events=events),hb)
                    if critical:
                        self.commits+=1;self.max_commit_s=max(self.max_commit_s,time.monotonic()-started)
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
        if not changed:
            with self._condition:
                self.telemetry_coalesced+=int(self._telemetry is not None)
                self._telemetry=(state,events,hb,None,self._generation)
                self._condition.notify()
            return
        done=threading.Event()
        with self._condition:
            self._generation+=1
            if self._telemetry is not None:self.telemetry_coalesced+=1;self._telemetry=None
            self._queue.put_nowait((state,events,hb,done,self._generation))
            self._condition.notify()
        if not done.wait(10):raise RuntimeError("journal durability barrier timeout")
        self._check();self.saved=state;engine.events.clear()
    def metrics(self):
        return dict(durable_commits=self.commits,max_durable_commit_s=round(self.max_commit_s,6),telemetry_coalesced=self.telemetry_coalesced)
    def close(self):
        if self._closed:return
        self._check()
        with self._condition:
            # Flush the latest heartbeat before closing. A final heartbeat
            # isn't a substitute for a durable state transition.
            if self._telemetry is not None:
                self._queue.put_nowait(self._telemetry);self._telemetry=None
            self._queue.put_nowait(None);self._condition.notify()
        self._thread.join(15)
        if self._thread.is_alive():raise RuntimeError("journal shutdown timeout")
        self._check();self._closed=True
