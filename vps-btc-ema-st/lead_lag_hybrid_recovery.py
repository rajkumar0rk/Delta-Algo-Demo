"""Bounded REST recovery for the already active hybrid reader.
No WebSocket execution authority, stale-cache fallback, POST retries or
relaxation of the request-start two-second gate.
"""
from urllib3.util import Timeout
def timeout():
    return Timeout(total=1.65,connect=.65,read=1.45)
def retry_delay(reason,consecutive):
    n=max(1,min(8,int(consecutive)))
    if reason=="HTTP_429":return min(60.,8.*2**(n-1))
    if reason=="DEMO_READ_TIMEOUT_OR_NETWORK":return min(2.,.75*2**(n-1))
    return min(8.,1.5*2**(n-1))

def patch_poll(src):
    a="from lead_lag_demo_orders import DEMO,SafetyError"
    b="timeout=(.5,1.0)"
    assert src.count(a)==src.count(b)==1,"poll_anchor_mismatch"
    src=src.replace(a,a+"\nfrom lead_lag_hybrid_recovery import timeout as hybrid_timeout").replace(b,"timeout=hybrid_timeout()")
    compile(src,"lead_lag_poll.py","exec")
    return src

def patch_hybrid(src):
    def rep(a,b):
        nonlocal src
        assert src.count(a)==1,"hybrid_anchor_mismatch:"+a[:55]
        src=src.replace(a,b,1)
    rep("from lead_lag_private_ws import AccountShadow,run_stream","from lead_lag_private_ws import AccountShadow,run_stream\nfrom lead_lag_hybrid_recovery import retry_delay")
    rep("self.event_count=0","self.event_count=0;self.discarded_reads=0;self.stale_reads=0")
    rep("            if started<=self.event_at:return","""            if started<=self.event_at:
                self.discarded_reads+=1;return
            if not 0<=finished-started<=MAX_READ_AGE:
                self.value=None;self.error="READ_AGE_EXCEEDED";self.last_error=self.error
                self.failures+=1;self.stale_reads+=1;return""")
    rep('        with self.lock:d["private_event_invalidations"]=self.event_count','''        with self.lock:
            d["private_event_invalidations"]=self.event_count
            d["discarded_inflight_reads"]=self.discarded_reads
            d["over_age_reads"]=self.stale_reads''')
    rep("        return d\n\ndef complete_orders","""        return d
    def run(self,stop,read):
        # Only the wallet uses this loop. Offset it from grouped REST
        # startup, and do not let event wakes bypass rate-limit backoff.
        if stop.wait(.375):return
        consecutive=0;previous=None
        while not stop.is_set():
            self.wake.clear();started=time.time();began=time.monotonic()
            try:
                value=read();self.publish(started,time.time(),value)
                consecutive=0;previous=None
                if self.wake.wait(max(.05,READ_INTERVAL-(time.monotonic()-began))):stop.wait(.05)
            except Exception as exc:
                reason=getattr(exc,"reason",type(exc).__name__)
                self.invalidate(reason)
                consecutive=consecutive+1 if reason==previous else 1;previous=reason
                stop.wait(retry_delay(reason,consecutive))

def complete_orders""")
    rep("\n        group_delay=READ_INTERVAL\n","\n        group_failures=0;group_previous=None\n        lane_failures={a:0 for a in self.products};lane_previous={a:None for a in self.products}\n")
    rep("retry_at[a]=0.;backoff[a]=READ_INTERVAL","retry_at[a]=0.;lane_failures[a]=0;lane_previous[a]=None")
    rep("                        backoff[a]=min(8.,max(1.5,backoff[a]*2));retry_at[a]=time.monotonic()+backoff[a]","""                        lane_failures[a]=lane_failures[a]+1 if reason==lane_previous[a] else 1
                        lane_previous[a]=reason;retry_at[a]=time.monotonic()+retry_delay(reason,lane_failures[a])""")
    rep("""                    group_delay=min(60.,max(8. if rate_limited else 1.5,group_delay*2))
                    stop.wait(group_delay)
                else:
                    group_delay=READ_INTERVAL""","""                    reason="HTTP_429" if rate_limited else group_error
                    group_failures=group_failures+1 if reason==group_previous else 1;group_previous=reason
                    stop.wait(retry_delay(reason,group_failures))
                else:
                    group_failures=0;group_previous=None""")
    rep("max_read_age_s=MAX_READ_AGE)","max_read_age_s=MAX_READ_AGE,recovery_policy_revision=2)")
    compile(src,"lead_lag_hybrid.py","exec")
    return src
