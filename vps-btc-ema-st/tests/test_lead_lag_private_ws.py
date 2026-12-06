import pytest
from lead_lag_private_ws import AccountShadow,StreamFault,auth_message,subscription
def cache():
    c=AccountShadow("123",{"BTCUSD":27,"ETHUSD":28})
    c.connected=True;c.accept({"type":"key-auth","success":True},1)
    c.accept(dict(type="positions",action="snapshot",success=True,result=[]),2)
    for s in ("BTCUSD","ETHUSD"):
        c.accept(dict(type="orders",action="snapshot",success=True,symbol=s,meta={"seq_no":7},result=[]),2)
    return c
def test_auth_shape_and_channels():
    m=auth_message("test","test-secret",100)
    assert m["type"]=="key-auth" and m["payload"]["timestamp"]==100
    assert len(m["payload"]["signature"])==64
    assert {x["name"] for x in subscription()["payload"]["channels"]}=={"positions","orders","margins","v2/user_trades"}
def test_snapshot_comparison_and_wallet_not_inferred():
    c=cache();p={s:{"size":0} for s in c.products};o={s:[] for s in p}
    token=(c.generation,c.version)
    v=c.compare(p,o,100,token)
    assert v["positions_match"] and v["orders_match"] and not v["wallet_match"] and not v["wallet_observed"]
    c.accept(dict(type="margins",user_id=123,asset_symbol="USD",available_balance="100"),3)
    assert not c.compare(p,o,100,token)["comparable"]
    assert c.compare(p,o,100,(c.generation,c.version))["wallet_match"]
    c.reset()
    assert not c.view()["connected"] and not c.view()["position_snapshot"] and not c.view()["wallet_received"]
def test_order_lifecycle_and_gap():
    c=cache()
    base=dict(type="orders",symbol="BTCUSD",product_id=27,order_id=42)
    c.accept(dict(base,action="create",state="open",seq_no=8,size=5),3)
    assert c.view()["order_counts"]["BTCUSD"]==1
    c.accept(dict(base,action="delete",state="closed",seq_no=9),4)
    assert c.view()["order_counts"]["BTCUSD"]==0
    with pytest.raises(StreamFault,match="order_sequence_gap"):
        c.accept(dict(base,action="create",state="open",seq_no=11),5)
def test_position_and_fill_continuity():
    c=cache()
    c.accept(dict(type="positions",action="create",symbol="ETHUSD",product_id=28,size=-5),3)
    assert c.view()["position_sizes"]["ETHUSD"]==-5
    c.accept(dict(type="v2/user_trades",sy="ETHUSD",u=123,se=9,po=-5),4)
    c.accept(dict(type="v2/user_trades",sy="ETHUSD",u=123,se=10,po=0),5)
    with pytest.raises(StreamFault,match="fill_sequence_gap"):
        c.accept(dict(type="v2/user_trades",sy="ETHUSD",u=123,se=12,po=0),6)
def test_account_and_product_rejected():
    c=cache()
    with pytest.raises(StreamFault,match="wrong_account"):
        c.accept(dict(type="margins",asset_symbol="USD",available_balance="100",user_id=124),3)
    with pytest.raises(StreamFault,match="wrong_product"):
        c.accept(dict(type="positions",action="create",symbol="BTCUSD",product_id=28,size=5),3)
    assert c.view()["execution_authority"] is False

def test_unscoped_snapshot_never_implies_flat_and_logs_only_schema():
    c=AccountShadow("123",{"BTCUSD":27,"ETHUSD":28})
    c.connected=True;c.accept({"type":"key-auth","success":True},1)
    c.accept(dict(type="orders",action="snapshot",success=True,result=[],meta={"seq_no":7}),2)
    v=c.view()
    assert v["order_snapshots"]==[] and v["connected"]
    assert v["schemas"]["unscoped_orders_snapshot"]["symbol"]=="missing"
    assert v["schemas"]["unscoped_orders_snapshot"]["result_count"]==0
    assert not c.compare({}, {}, 0, (c.generation,c.version))["comparable"]
    assert v["legacy_candidate_received"] and not v["sequence_verified"]
    c.accept(dict(type="positions",action="snapshot",success=True,result=[]),3)
    result=c.compare({s:{"size":0} for s in c.products},{s:[] for s in c.products},100,(c.generation,c.version))
    assert result["comparable"] and result["orders_match"] and not result["order_continuity_verified"]
    assert not c.view()["execution_authority"]
def test_explicit_symbol_alias_snapshot():
    c=AccountShadow("123",{"BTCUSD":27,"ETHUSD":28})
    c.connected=True;c.accept({"type":"key-auth","success":True},1)
    c.accept(dict(type="orders",action="snapshot",success=True,sy="ETHUSD",result=[],meta={"seq_no":7}),2)
    assert c.view()["order_snapshots"]==["ETHUSD"]
