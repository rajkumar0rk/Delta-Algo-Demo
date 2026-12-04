import pytest
from types import SimpleNamespace
from lead_lag_demo_service import Quotes, Lane, get_order, owned_stop, position
from lead_lag_demo_orders import SafetyError,DEMO

def test_demo_ws_accepts_only_fresh_valid_quotes():
    q=Quotes()
    q.accept(dict(type="ob_l1",sy="BTCUSD",ts=99.5,bp=80000,ap=80001,bs=5,**{"as":6}),100)
    assert q.snapshot("BTC")[0]["bid_size"]==5
    q.accept(dict(type="ob_l1",sy="BTCUSD",ts=97,bp=70000,ap=70001,bs=5,**{"as":6}),100)
    assert q.snapshot("BTC")[0]["bid"]==80000
    q.accept(dict(type="mark_price",sy="MARK:ETHUSD",ts=99.5,p=2000),100)
    assert q.snapshot("ETH")[1]==(2000,99.5)

def test_exact_order_identity_and_fill_evidence():
    o=dict(client_order_id="llb-1",product_id=2,side="buy",size=5,state="closed",unfilled_size=0)
    api=SimpleNamespace(order_by_client_id=lambda _:o)
    assert get_order(api,"llb-1",2,dict(side="buy",size=5))[1]==5
    with pytest.raises(SafetyError):get_order(api,"other",2,dict(side="buy",size=5))
    o["state"]="open"
    assert get_order(api,"llb-1",2,dict(side="buy",size=5)) is None

def test_native_stop_owned_only_for_same_product_and_id():
    active=dict(size=5,stop_id=12)
    o=dict(id=12,product_id=2,reduce_only=True,side="sell",stop_order_type="stop_loss_order",stop_trigger_method="mark_price",size=5)
    assert owned_stop(o,active,2)
    assert not owned_stop(dict(o,id=13),active,2)
    assert not owned_stop(dict(o,product_id=3),active,2)
    assert not owned_stop(dict(o,reduce_only=False),active,2)

def test_unknown_close_durable_and_no_retry(tmp_path):
    class Fake:
        conf=SimpleNamespace(base_url=DEMO)
        calls=0
        def place_order(self,p):
            self.calls+=1
            assert p["reduce_only"] is True and p["size"]==3
            raise TimeoutError()
    api=Fake();lane=Lane(api,"11","BTC",tmp_path,dict(id=2,tick_size=.5))
    with pytest.raises(TimeoutError):lane.submit("CLOSE_LONG",3)
    assert lane.pending()
    with pytest.raises(SafetyError):lane.submit("CLOSE_LONG",3)
    assert api.calls==1

def test_position_is_not_coerced_from_fraction():
    with pytest.raises(SafetyError):position(SimpleNamespace(position=lambda _:dict(size=2.5)),2)
