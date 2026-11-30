import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from lead_lag import *
from lead_lag_service import binance_book,binance_close

def q(now,bid,ask,size=10):return Quote(now-.1,now,bid,ask,size,size)
def market(now=120):
    return dict(terms=dict(maintenance=.0025,initial=.005,threshold=100000,fee=.00059),interval=28800,next_due=28800,rate_at=now-1,product_at=now-1,mark=90000,mark_at=now-1,settlements={})
def test_thresholds():
    assert action(0,100,100)=="OPEN_LONG"
    assert action(0,-100,-100)=="OPEN_SHORT"
    assert action(1,20,25)=="CLOSE_LONG"
    assert action(-1,-25,-20)=="CLOSE_SHORT"
    assert action(0,99,101)=="HOLD"
    assert action(1,25,26)=="HOLD"
    assert action(-1,-26,-25)=="HOLD"
def test_close_same_completed_minute_and_no_stale():
    b=Close(120,90150,120.1);d=Close(120,90000,122.1)
    assert close_signal(b,d,122.2)["long_spread"]==150
    assert close_signal(b,Close(60,90000,60.1),122.2) is None
    assert close_signal(b,d,129) is None
    assert close_signal(b,d,121) is None
def test_live_exact_bid_ask_and_reject_skew():
    b=q(120,90151,90152);d=q(120,90000,90001)
    s=live_signal(b,d,120)
    assert s["long_spread"]==150 and s["short_spread"]==152
    assert live_signal(q(118.5,90150,90151),d,120) is None
    assert live_signal(b,d,123) is None
def test_delta_close_initial_partial_and_gap():
    d=DeltaMinutes()
    assert d.trade(100,61,63) is None
    assert d.trade(101,120.1,122.2) is None
    d.trade(102,179.8,181.9)
    assert d.trade(103,180.1,182.2)==Close(180,102,182.2)
    assert d.trade(105,300.1,302.2) is None
    assert d.trade(106,360.1,362.2) is None
def test_independent_wallets_duplicate_minute_and_exit(tmp_path):
    l=LeadLagLedger(tmp_path/"ledger.db",120)
    b=Close(120,90150,120.1);d=Close(120,90000,120.1)
    s=close_signal(b,d,120.2);l.decide(CANDLE,s,q(120.2,89999,90001),market(),120.2)
    assert l.lane(CANDLE)["state"]["position"]["entry"]==90001
    assert l.lane(LIVE)["state"]["position"] is None
    assert l.decide(CANDLE,s,q(120.3,89999,90001),market(),120.3)=="HOLD"
    exit=close_signal(Close(180,90160,180.1),Close(180,90140,180.1),180.2)
    l.decide(CANDLE,exit,q(180.2,90139,90141),market(180),180.2)
    assert l.lane(CANDLE)["state"]["closed"]==1
    assert l.lane(CANDLE)["state"]["cash"]==pytest.approx(100+(90139-90001)*.005-(90001+90139)*.005*.00059)
    l.close()
    l=LeadLagLedger(tmp_path/"ledger.db",181)
    assert l.decide(CANDLE,exit,q(181,90139,90141),market(181),181)=="HOLD"
    l.close()
def test_no_depth_no_fill_and_exit_waits(tmp_path):
    l=LeadLagLedger(tmp_path/"ledger.db",120)
    s=live_signal(q(120,90151,90152),q(120,90000,90001),120)
    l.decide(LIVE,s,q(120,90000,90001,1),market(),120)
    assert l.lane(LIVE)["state"]["position"] is None
    l.decide(LIVE,s,q(120,90000,90001),market(),120)
    s=live_signal(q(121,90020,90021),q(121,90000,90001),121)
    l.decide(LIVE,s,q(121,90000,90001,1),market(121),121)
    assert l.lane(LIVE)["state"]["position"]["pending_exit"]
    l.advance(LIVE,122,q(122,90000,90001),market(122))
    assert l.lane(LIVE)["state"]["position"] is None
    l.close()
def test_binance_parsers():
    assert binance_book(dict(e="bookTicker",s="BTCUSDT",T=120000,b="100",a="101",B="1",A="2"),120.1).bid==100
    k=dict(e="kline",s="BTCUSDT",k=dict(s="BTCUSDT",i="1m",t=60000,T=119999,c="100",x=False))
    assert binance_close(k,120.1) is None
    k["k"]["x"]=True
    assert binance_close(k,120.1)==Close(120,100,120.1)


def test_funding_heartbeat_does_not_relax_entry_freshness(tmp_path):
    l=LeadLagLedger(tmp_path/"ledger.db",500)
    m=market(500);m["rate_at"]=199
    s=live_signal(q(500,90151,90152),q(500,90000,90001),500)
    l.decide(LIVE,s,q(500,90000,90001),m,500)
    assert l.lane(LIVE)["state"]["position"] is None
    assert l.lane(LIVE)["state"]["unfilled"]==1
    l.close()


def test_funding_connection_heartbeat_and_subscription():
    from lead_lag_service import FundingConnection
    c=FundingConnection(100)
    assert not c.subscribed
    assert c.control({"type":"subscriptions","channels":[{"name":"funding_rate","symbols":["BTCUSD"]}]},101)
    assert c.subscribed
    assert c.control({"type":"heartbeat"},130)
    assert c.control({"type":"heartbeat"},160)
    assert c.remaining(190)==5
    assert not c.control({"type":"funding_rate"},191)
    with pytest.raises(RuntimeError,match="funding_heartbeat_missing"):c.remaining(195)

def test_funding_subscription_must_be_confirmed():
    from lead_lag_service import FundingConnection
    c=FundingConnection(100)
    c.control({"type":"heartbeat"},130)
    with pytest.raises(RuntimeError,match="funding_subscription_unconfirmed"):c.remaining(135)
    c=FundingConnection(100)
    with pytest.raises(RuntimeError,match="funding_subscription_rejected"):
        c.control({"type":"subscriptions","channels":[{"name":"funding_rate","symbols":["ETHUSD"]}]},101)
