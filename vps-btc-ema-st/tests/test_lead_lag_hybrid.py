import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from lead_lag_demo_orders import SafetyError
from lead_lag_hybrid import EventReadCache,EventShadow,complete_orders,patch_fast,patch_service

class API:
    def __init__(self,data):self.data=data;self.calls=[]
    def request(self,*args,**kw):self.calls.append((args,kw));return self.data
def envelope(rows,after=None):
    return dict(success=True,result=rows,meta=dict(after=after,before=None))
def test_shared_orders_partition_and_one_get():
    a=API(envelope([dict(product_id=27,id=1,state="pending",reduce_only=True),dict(product_id=28,id=2,state="open")]))
    rows=complete_orders(a,(27,28))
    assert [r["id"] for r in rows[27]]==[1] and [r["id"] for r in rows[28]]==[2]
    assert len(a.calls)==1 and a.calls[0][0][2]["product_ids"]=="27,28"
    assert a.calls[0][1]==dict(auth=True,envelope=True)
@pytest.mark.parametrize("data",[
    envelope([],"next"),dict(success=True,result=[]),
    envelope([dict(product_id=99,id=1,state="open")]),
    envelope([dict(product_id=27,id=1,state="closed")]),
    envelope([dict(product_id=27,id=1,state="open")]*2)
])
def test_incomplete_or_invalid_orders_fail_closed(data):
    with pytest.raises(SafetyError):complete_orders(API(data),(27,28))
def test_ws_event_discards_inflight_and_old_rest():
    c=EventReadCache();start=time.time()-.1;c.publish(start,time.time(),("flat",[]))
    assert c.get(time.time()) is not None
    c.event_refresh();assert c.get(time.time()) is None
    c.publish(start,time.time(),("flat",[]));assert c.get(time.time()) is None
    start=time.time();c.publish(start,time.time(),("flat",[]))
    assert c.get(time.time()) and c.get(start+2.01) is None
    assert c.get(time.time(),start) is None
def test_ws_hint_cannot_publish_and_disconnect_invalidates():
    c=EventReadCache();s=EventShadow("123",{"BTCUSD":27,"ETHUSD":28},c.event_refresh)
    s.accept(dict(type="key-auth",success=True),time.time())
    start=time.time();c.publish(start,time.time(),("flat",[]))
    s.accept(dict(type="heartbeat"),time.time())
    assert c.get(time.time())
    s.accept(dict(type="orders",action="update",unrecognized=True),time.time())
    assert c.get(time.time()) is None and s.status()["execution_authority"] is False
    start=time.time();c.publish(start,time.time(),("flat",[]));s.reset()
    assert c.get(time.time()) is None
def test_exact_source_anchors_compile():
    root=Path(__file__).resolve().parent.parent
    compile(patch_fast((root/"lead_lag_demo_fast.py").read_text()),"fast","exec")
    compile(patch_service((root/"lead_lag_demo_service.py").read_text()),"service","exec")
