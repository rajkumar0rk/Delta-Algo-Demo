import pytest
from types import SimpleNamespace
from unittest.mock import Mock,patch
import requests
from lead_lag_poll import PollDelta
from lead_lag_demo_orders import DEMO,SafetyError
from delta import DeltaReadUnavailable
from lead_lag_production_adapter import ProductionReadSession,production_client,PRODUCTION,prepare_order,preflight

def test_background_poll_single_bounded_get_and_no_write():
    response=SimpleNamespace(status_code=502)
    session=Mock();session.request.return_value=response
    client=PollDelta(SimpleNamespace(conf=SimpleNamespace(base_url=DEMO,key="test",secret="test"),session=session))
    with pytest.raises(DeltaReadUnavailable):client.open_orders(2)
    assert session.request.call_count==1
    assert session.request.call_args.kwargs["timeout"]==(.5,1.0)
    with pytest.raises(SafetyError):client.place_order({})
    assert session.request.call_count==1

def test_production_transport_rejects_all_writes_and_demo_urls():
    session=ProductionReadSession()
    with patch.object(requests.Session,"request") as transport:
        for method in ("POST","PUT","DELETE"):
            with pytest.raises(SafetyError):session.request(method,PRODUCTION+"/v2/orders")
        with pytest.raises(SafetyError):session.request("GET",DEMO+"/v2/products/BTCUSD")
        with pytest.raises(SafetyError):session.request("GET",PRODUCTION+".evil.invalid/v2/products/BTCUSD")
        transport.assert_not_called()
        transport.return_value=SimpleNamespace(status_code=200)
        session.request("GET",PRODUCTION+"/v2/products/BTCUSD")
        assert transport.call_args.kwargs["allow_redirects"] is False

def product(asset="BTC"):
    return dict(id=27,symbol=asset+"USD",contract_value=.001 if asset=="BTC" else .01,trading_status="operational",tick_size=.1,maintenance_margin=.25)
def quote():
    return dict(bid=43000,ask=43001,bid_size=5,ask_size=5,timestamp=99.9)

@pytest.mark.parametrize("action,owned,side,reduce",[("OPEN_LONG",0,"buy",False),("OPEN_SHORT",0,"sell",False),("CLOSE_LONG",1,"sell",True),("CLOSE_SHORT",-1,"buy",True)])
def test_production_order_contract(action,owned,side,reduce):
    p=prepare_order("BTC",product(),action,owned,"lllive-test1234",quote(),(43000,99.9),100.)
    assert p["product_id"]==27 and p["size"]==1 and p["side"]==side and p["reduce_only"] is reduce
    assert ("bracket_stop_loss_price" in p) is not reduce
    if not reduce:assert p["bracket_stop_trigger_method"]=="mark_price"

def test_production_refuses_stale_quote_wrong_position_and_wrong_product():
    for action,owned,p,q in [("OPEN_LONG",1,product(),quote()),("OPEN_SHORT",0,product("ETH"),quote()),("OPEN_SHORT",0,product(),dict(quote(),timestamp=90.))]:
        with pytest.raises(SafetyError):prepare_order("BTC",p,action,owned,"lllive-test1234",q,(43000,99.9),100.)
def test_public_preflight_never_uses_private_reads():
    api=Mock(conf=SimpleNamespace(base_url=PRODUCTION))
    api.product.side_effect=lambda symbol:product(symbol[:-3])
    api.ticker.side_effect=lambda symbol:dict(symbol=symbol)
    r=preflight(api)
    assert not r["authenticated"] and not r["order_writes"] and set(r["products"])=={"BTC","ETH"}
    api.account_positions.assert_not_called();api.place_order.assert_not_called();api.set_leverage.assert_not_called()
