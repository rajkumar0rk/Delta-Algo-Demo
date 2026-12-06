from pathlib import Path
import time,types,sys,threading
from lead_lag_hybrid_recovery import timeout,retry_delay,patch_hybrid,patch_poll
def module():
    root=Path(__file__).resolve().parent.parent
    m=types.ModuleType("hybrid_recovery_candidate")
    exec(compile(patch_hybrid((root/"lead_lag_hybrid.py").read_text()),"hybrid","exec"),m.__dict__)
    return m
def test_bounded_timeout_and_backoff():
    assert timeout().total==1.65
    assert timeout().connect_timeout==.65
    assert [retry_delay("DEMO_READ_TIMEOUT_OR_NETWORK",n) for n in range(1,5)]==[.75,1.5,2.,2.]
    assert [retry_delay("HTTP_429",n) for n in range(1,5)]==[8.,16.,32.,60.]
def test_source_anchors_compile():
    root=Path(__file__).resolve().parent.parent
    assert "timeout=hybrid_timeout()" in patch_poll((root/"lead_lag_poll.py").read_text())
    assert module().MAX_READ_AGE==2
def test_stale_and_invalidated_responses_never_published():
    c=module().EventReadCache()
    start=time.time()-3
    c.publish(start,start+2.01,("flat",[]))
    assert c.get(time.time()) is None and c.metrics()["over_age_reads"]==1
    start=time.time();c.event_refresh()
    c.publish(start,time.time(),("flat",[]))
    assert c.get(time.time()) is None and c.metrics()["discarded_inflight_reads"]==1
    start=time.time();c.publish(start,time.time(),("flat",[]))
    assert c.get(time.time()) and c.get(start+2.01) is None
