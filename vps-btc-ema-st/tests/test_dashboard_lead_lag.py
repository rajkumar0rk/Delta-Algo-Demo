import sys,json,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from lead_lag import LeadLagLedger,CANDLE,LIVE
from dashboard_lead_lag import open_lane
from dashboard_v3_data import read_completed_trades

def test_separate_lanes_read_only_and_unknown_net(tmp_path):
    path=tmp_path/"lead_lag.sqlite3";l=LeadLagLedger(path,120)
    payload=dict(entry_at=120,entry=60000,exit=60100,side=1,gross_usd=.5,entry_fee_usd=.177,exit_fee_usd=.177295,net_usd=.145705,funding_usd=0.,reason="spread_convergence")
    with l.db:
        l.event(CANDLE,180,"modeled_trade_closed",**payload)
        s=l.lane(CANDLE)["state"];s.update(closed=1,cash=100.145705);l._save(CANDLE,180,s)
        payload["net_usd"]=None;payload["funding_usd"]=None
        l.event(LIVE,180,"modeled_trade_closed",**payload)
        s=l.lane(LIVE)["state"];s.update(closed=1,cash=None,missing_funding=1);l._save(LIVE,1,s)
    l.close()
    before=path.read_bytes()
    c=open_lane(path,CANDLE,h={},now=200);rows=read_completed_trades(c,"futures_paper")
    assert len(rows)==1 and rows[0]["net_pnl_usd"]==pytest.approx(.145705)
    assert c.execute("SELECT count(*) FROM events").fetchone()[0]==2
    c.close()
    c=open_lane(path,LIVE,h={},now=200)
    assert c.execute("SELECT net_pnl_usd FROM paper_trades").fetchone()[0] is None
    stats=json.loads(c.execute("SELECT value FROM kv WHERE key='paper_stats'").fetchone()[0])
    assert stats["unknown_net_trades"]==1 and "net_profit_usd" not in stats
    c.close();assert path.read_bytes()==before

def test_healthy_feed_and_wallet(tmp_path):
    path=tmp_path/"lead_lag.sqlite3";l=LeadLagLedger(path,120);l.close()
    h=dict(loop_age_s=.1,connected=dict(delta=True,delta_funding=True,binance_kline=True,binance_book=True),market=dict(quote_age_s=.1,mark_age_s=.1,funding_age_s=10,product_age_s=30),binance_kline_age_s=.1,delta_trade_age_s=.1,latest_live=dict(delta_bid=60000,delta_ask=60001,signal_observed_at=120),latest_pair=dict(minute_end=120))
    for id in (CANDLE,LIVE):
        c=open_lane(path,id,h=h,now=120.2)
        get=lambda key:json.loads(c.execute("SELECT value FROM kv WHERE key=?",(key,)).fetchone()[0])
        assert get("heartbeat")["market_data_status"]=="healthy"
        assert get("paper_wallet")==100 and get("paper_equity_bid_estimate")==100
        c.close()


@pytest.mark.parametrize("delay,expected",[(.2,"healthy"),(2.1,"degraded")])
def test_snapshot_time_after_fetch_and_stale_rejection(tmp_path,monkeypatch,delay,expected):
    import dashboard_lead_lag as adapter
    path=tmp_path/"lead_lag.sqlite3";l=LeadLagLedger(path,120);l.close()
    clock=[120.]
    def fetch():
        # The snapshot arrives after the request starts, with a new quote.
        clock[0]=121.+delay
        return dict(loop_age_s=.1,connected=dict(delta=True,delta_funding=True,binance_book=True),market=dict(quote_age_s=.1,mark_age_s=.1,funding_age_s=10,product_age_s=30),latest_live=dict(delta_bid=60000,delta_ask=60001,signal_observed_at=121.))
    monkeypatch.setattr(adapter,"health",fetch)
    monkeypatch.setattr(adapter.time,"time",lambda:clock[0])
    c=adapter.open_lane(path,LIVE)
    h=json.loads(c.execute("SELECT value FROM kv WHERE key='heartbeat'").fetchone()[0])
    assert h["market_data_status"]==expected
    assert bool(h["lead_lag_metrics"]["health_reasons"])==(expected=="degraded")
    assert h["now"]<=clock[0]
    c.close()

def test_disconnected_feed_stays_degraded(tmp_path):
    path=tmp_path/"lead_lag.sqlite3";l=LeadLagLedger(path,120);l.close()
    c=open_lane(path,LIVE,h=dict(loop_age_s=.1,connected=dict(delta=True,delta_funding=True,binance_book=False),market=dict(quote_age_s=.1,mark_age_s=.1,funding_age_s=10,product_age_s=30),latest_live=dict(delta_bid=60000,delta_ask=60001,signal_observed_at=120)),now=120.2)
    h=json.loads(c.execute("SELECT value FROM kv WHERE key='heartbeat'").fetchone()[0])
    assert h["market_data_status"]=="degraded"
    assert "binance_book_disconnected" in h["lead_lag_metrics"]["health_reasons"]
    c.close()
