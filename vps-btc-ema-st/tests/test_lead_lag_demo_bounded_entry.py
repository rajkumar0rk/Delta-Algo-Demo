import time
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from lead_lag_demo_protection import bounded_entry
from lead_lag_demo_orders import DEMO,IntentJournal
from lead_lag_demo_service import Lane

@pytest.mark.parametrize("asset,bid,ask,mark,side,tick,maint",[("ETH",1318.55,1318.60,1317.8931087,"sell",.05,.5),("BTC",43000.,43000.5,43000.,"buy",.1,.25)])
def test_price_bound_and_bracket(asset,bid,ask,mark,side,tick,maint):
    p,d=bounded_entry(asset,dict(bid=bid,ask=ask),mark,side,10,maint,tick)
    limit=float(p["limit_price"])
    assert p["time_in_force"]=="ioc" and p["order_type"]=="limit_order"
    if side=="sell":assert bid*(1-.0005)-1e-9<=limit<=bid and 1308.4<limit
    else:assert ask<=limit<=ask*(1+.0005)+1e-9
    assert p["bracket_stop_trigger_method"]=="mark_price"

def test_ioc_journal_payload_and_no_duplicate(tmp_path):
    api=SimpleNamespace(conf=SimpleNamespace(base_url=DEMO),place_order=Mock(return_value={}))
    j=IntentJournal(tmp_path/"orders.db","1",2)
    p,_=bounded_entry("ETH",dict(bid=1318.55,ask=1318.60),1317.89,"sell",10,.5,.05)
    j.submit(api,2,"OPEN_SHORT",0,p)
    assert api.place_order.call_args.args[0]["time_in_force"]=="ioc"
    from lead_lag_demo_orders import SafetyError
    with pytest.raises(SafetyError):j.submit(api,2,"OPEN_SHORT",0,p)
    assert api.place_order.call_count==1

def setup_lane(tmp_path,edit):
    api=SimpleNamespace(conf=SimpleNamespace(base_url=DEMO),position=lambda _:dict(size=-5,entry_price=1308.4,product_id=2))
    stop=dict(id=12,product_id=2,side="buy",size=5,unfilled_size=5,state="pending",reduce_only=True,stop_order_type="stop_loss_order",stop_trigger_method="mark_price",stop_price=1435.65)
    api.open_orders=lambda _: [dict(stop)]
    api.edit_stop=Mock(side_effect=lambda *a:edit(stop,*a))
    l=Lane(api,"1","ETH",tmp_path,dict(id=2,tick_size=.05,maintenance_margin=.5))
    l.mark_provider=lambda:(1310.78,time.time())
    active=dict(entry_cid="entry",entry=1308.4,size=-5,stop_id=12,stop_price=1435.65)
    return l,active

def test_exact_failed_eth_stop_repair(tmp_path):
    def edit(stop,pid,oid,price):stop["stop_price"]=price
    l,a=setup_lane(tmp_path,edit)
    assert l.repair_owned_stop(a,-5,1435.65,1432.45)
    l.api.edit_stop.assert_called_once_with(2,12,1432.45)
    assert l.get("stop_amend_attempt")["entry_cid"]=="entry"

def test_ambiguous_amend_no_retry(tmp_path):
    def edit(stop,*a):raise TimeoutError()
    l,a=setup_lane(tmp_path,edit)
    assert not l.repair_owned_stop(a,-5,1435.65,1432.45)
    assert not l.repair_owned_stop(a,-5,1435.65,1432.45)
    assert l.api.edit_stop.call_count==1

def test_amend_refused_on_crossed_mark_or_foreign_stop(tmp_path):
    l,a=setup_lane(tmp_path,lambda *a:None)
    l.mark_provider=lambda:(1440,time.time())
    assert not l.repair_owned_stop(a,-5,1435.65,1432.45)
    l.mark_provider=lambda:(1310,time.time())
    a["stop_id"]=99
    assert not l.repair_owned_stop(a,-5,1435.65,1432.45)
    l.api.edit_stop.assert_not_called()
