"""Bounded private GET polling policy for the existing Demo order writer.

No change to ownership, signal, quote, wallet or order freshness gates.
The 2-second request-start age remains authoritative. A timeout is not a
successful read. No POST retry, no stale fallback, no order-side API changes.
"""
import math
from urllib3.util import Timeout

# A slow but usable read may finish before the two-second admission gate.
# urllib3's timeout budgets connect and response reading together; the cache
# still independently rejects an over-age response (e.g. OS scheduling/DNS).
READ_TOTAL=1.65
CONNECT_TIMEOUT=.65
READ_TIMEOUT=1.45

def poll_timeout():
    return Timeout(total=READ_TOTAL,connect=CONNECT_TIMEOUT,read=READ_TIMEOUT)

def recovery_delay(reason,consecutive):
    """At most the normal poll rate for network failures, exponential
    cooldown for service errors, and at least 8 seconds for rate limits."""
    n=max(1,min(8,int(consecutive)))
    if reason=="DEMO_READ_TIMEOUT_OR_NETWORK":
        return min(2.,.75*2**(n-1))
    if reason=="HTTP_429":
        return min(60.,8.*2**(n-1))
    return min(8.,1.5*2**(n-1))

def phase_offset(role):
    # Spread independent private GET groups without slowing signal evaluation.
    return {"BTC":0.0,"ETH":.25,"wallet":.5}.get(role,0.0)

def patch_poll(source):
    if "timeout=poll_timeout()" in source:return source
    a="from lead_lag_demo_orders import DEMO,SafetyError"
    b="timeout=(.5,1.0)"
    assert source.count(a)==source.count(b)==1,"pinned_poll_source_mismatch"
    source=source.replace(a,a+"\nfrom lead_lag_read_reliability import poll_timeout",1)
    source=source.replace(b,"timeout=poll_timeout()",1)
    compile(source,"lead_lag_poll.py","exec")
    return source

def patch_fast(source):
    if "from lead_lag_read_reliability import recovery_delay,phase_offset" in source:return source
    def rep(a,b):
        nonlocal source
        assert source.count(a)==1,"pinned_fast_anchor:"+a[:75]
        source=source.replace(a,b,1)
    rep("from lead_lag_failure_log import error_detail,scalar","from lead_lag_failure_log import error_detail,scalar\nfrom lead_lag_read_reliability import recovery_delay,phase_offset")
    rep("    def run(self,stop,read):\n        delay=READ_INTERVAL\n        while not stop.is_set():","    def run(self,stop,read,role=None):\n        delay=READ_INTERVAL;consecutive=0;previous_reason=None\n        if stop.wait(phase_offset(role)):return\n        while not stop.is_set():")
    rep("                delay=max(.05,READ_INTERVAL-(time.monotonic()-began))","                consecutive=0;previous_reason=None\n                delay=max(.05,READ_INTERVAL-(time.monotonic()-began))")
    rep('                delay=min(8.,max(1.5,delay*2))\n                if reason=="HTTP_429":delay=max(8.,delay)','                consecutive=consecutive+1 if reason==previous_reason else 1\n                previous_reason=reason\n                delay=recovery_delay(reason,consecutive)')
    rep("args=(stop,read),daemon=True","args=(stop,read,asset),daemon=True")
    # An explicit wallet fault should not masquerade as fully ready in the
    # dashboard. Actual reserve/ownership checks still decide all orders.
    compile(source,"lead_lag_demo_fast.py","exec")
    return source

def patch_service(source):
    if 'wallet_cache.run(stop,lambda:wallet_available(wallet_client),"wallet")' in source:return source
    a="wallet_cache.run(stop,lambda:wallet_available(wallet_client))"
    assert source.count(a)==1,"pinned_wallet_source_mismatch"
    source=source.replace(a,'wallet_cache.run(stop,lambda:wallet_available(wallet_client),"wallet")',1)
    compile(source,"lead_lag_demo_service.py","exec")
    return source
