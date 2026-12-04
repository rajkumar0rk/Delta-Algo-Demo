import pytest
from types import SimpleNamespace
from lead_lag_demo_orders import decision,order_payload,IntentJournal,SafetyError,DEMO,verify_account

def snapshot(bid=80150.,ask=80151.,d_bid=80000.,d_ask=80001.):
    return {"latest_live":{"mode":"synchronized_l1","binance_bid":bid,"binance_ask":ask,"delta_bid":d_bid,"delta_ask":d_ask,"signal_observed_at":99.5,"skew_s":.1},"connected":{"binance_book":True,"delta":True},"loop_age_s":.1,"binance_book_age_s":.5,"market":{"quote_age_s":.5}}

def quote(bid=80000.,ask=80001.,depth=10):
    return dict(bid=bid,ask=ask,bid_size=depth,ask_size=depth,timestamp=99.5)

def test_btc_production_signal_and_demo_execution_safety():
    assert decision("BTC",snapshot(),quote(),0,100)=="OPEN_LONG"
    assert decision("BTC",snapshot(),quote(80100,80101),0,100)=="OPEN_LONG"
    assert decision("BTC",snapshot(),quote(80300,80301),0,100)=="OPEN_LONG"
    assert decision("BTC",snapshot(80010,80011),quote(79700,79701),5,100)=="CLOSE_LONG"
    assert decision("BTC",snapshot(80010,80011),quote(79800,79801),0,100)=="HOLD"
    assert decision("BTC",snapshot(79800,79801),quote(79600,79601),0,100)=="OPEN_SHORT"
    assert decision("BTC",snapshot(79990,79991),quote(80100,80101),-5,100)=="CLOSE_SHORT"
    assert decision("BTC",snapshot(),quote(depth=4),0,100)=="HOLD"
    assert decision("BTC",snapshot(),quote(),0,103)=="HOLD"
    assert decision("BTC",snapshot(80010,80011),quote(),5,100)=="CLOSE_LONG"
    assert decision("BTC",snapshot(79800,79801),quote(),0,100)=="OPEN_SHORT"
    assert decision("BTC",snapshot(79990,79991),quote(),-5,100)=="CLOSE_SHORT"

def test_eth_relative_threshold():
    assert decision("ETH",snapshot(2004,2004.1,2000,2000.1),quote(2000,2000.1),0,100)=="OPEN_LONG"
    assert decision("ETH",snapshot(2002,2002.1,2000,2000.1),quote(1990,1990.1),0,100)=="HOLD"
    assert decision("ETH",snapshot(2004,2004.1,2000,2000.1),quote(2008,2008.1),0,100)=="OPEN_LONG"
    assert decision("ETH",snapshot(2000.1,2000.2,2000,2000.1),quote(1990,1990.1),5,100)=="CLOSE_LONG"

def test_order_ownership():
    assert order_payload(11,"CLOSE_LONG",5,"x")["reduce_only"] is True
    assert order_payload(11,"OPEN_SHORT",0,"x")["side"]=="sell"
    with pytest.raises(SafetyError):order_payload(11,"CLOSE_LONG",0,"x")

def test_account_rejects_main_and_other():
    api=SimpleNamespace(account_identity=lambda:dict(user_id="11",margin_mode="isolated"))
    verify_account(api,"11","12","13")
    with pytest.raises(SafetyError):verify_account(api,"11","11","13")
    with pytest.raises(SafetyError):verify_account(api,"12","11","13")

def test_ambiguous_order_never_retried(tmp_path):
    class Api:
        conf=SimpleNamespace(base_url=DEMO)
        calls=0
        def place_order(self,p):
            self.calls+=1
            raise TimeoutError()
    api=Api()
    journal=IntentJournal(tmp_path/"intent.db","11",100)
    with pytest.raises(TimeoutError):journal.submit(api,100,"OPEN_LONG",0)
    journal.db.close()
    journal=IntentJournal(tmp_path/"intent.db","11",100)
    with pytest.raises(SafetyError):journal.submit(api,100,"OPEN_LONG",0)
    assert api.calls==1
    journal.db.close()
    with pytest.raises(SafetyError):IntentJournal(tmp_path/"intent.db","12",100)

def test_production_only_signal_rejects_stale_or_disconnected_evidence():
    h=snapshot()
    h["connected"]["delta"]=False
    assert decision("BTC",h,quote(),0,100)=="HOLD"
    h=snapshot();h["latest_live"]["signal_observed_at"]=96
    assert decision("BTC",h,quote(),0,100)=="HOLD"
    q=quote();q["timestamp"]=96
    assert decision("BTC",snapshot(),q,0,100)=="HOLD"
    assert decision("BTC",snapshot(),quote(250000,250001),0,100)=="HOLD"
