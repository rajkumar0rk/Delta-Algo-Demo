import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from paper_execution_ledger import Ledger,Quote,product_terms
from rsi_version_c import PAPER_CONFIG

def market():
    return dict(terms=dict(maintenance=.0025,initial=.005,threshold=100000,fee=.00059),interval=28800,next_due=28800,rate_at=99,product_at=99,mark=60000,mark_at=99,settlements={})
def q(now,bid=59999,ask=60001,size=10):return Quote(now-.1,now,bid,ask,size,size)
def test_quote_execution_and_delayed_exit(tmp_path):
    l=Ledger(tmp_path/"ledger.db");l.register("a",10,PAPER_CONFIG,100)
    l.consume("a",11,"entry",dict(side=1,entry_at=100),100,100,q(100),market())
    p=l.lane("a")["state"]["position"];assert p["entry"]==60001
    l.consume("a",12,"trade_closed",dict(entry_at=100,reason="initial_sl"),101,101,None,market())
    l.advance("a",101,None,market());assert l.lane("a")["state"]["position"]["pending_exit"]
    l.close();l=Ledger(tmp_path/"ledger.db")
    l.advance("a",102,q(102,58999,59001),market())
    assert l.lane("a")["state"]["position"] is None
    import json
    event=json.loads(l.db.execute("SELECT payload FROM events WHERE kind='modeled_trade_closed'").fetchone()[0])
    assert event["exit"]==58999 and event["exit_delay_s"]==1 and event["net_usd"]==pytest.approx((-1002-119000*.00059)*.005)
    l.consume("a",12,"trade_closed",{},102,102,q(102),market())
    assert l.lane("a")["state"]["closed"]==1;l.close()
def test_missing_depth_and_portfolio_admission(tmp_path):
    l=Ledger(tmp_path/"ledger.db",max_positions=1)
    for id in ("a","b"):l.register(id,0,PAPER_CONFIG,100)
    l.consume("a",1,"entry",dict(side=1,entry_at=100),100,100,q(100,size=1),market())
    assert l.lane("a")["state"]["unfilled"]==1
    l.consume("a",2,"entry",dict(side=1,entry_at=100),100,100,q(100),market())
    l.consume("b",1,"entry",dict(side=1,entry_at=100),100,100,q(100),market())
    assert l.exposure()[0]==1 and l.lane("b")["state"]["unfilled"]==1;l.close()
def test_unknown_funding_never_becomes_zero(tmp_path):
    l=Ledger(tmp_path/"ledger.db");l.register("a",0,PAPER_CONFIG,100)
    l.consume("a",1,"entry",dict(side=1,entry_at=100),100,100,q(100),market())
    l.advance("a",28801,q(28801),market())
    l.consume("a",2,"trade_closed",dict(entry_at=100),28801,28801,q(28801),market())
    l.advance("a",28801,q(28801),market())
    s=l.lane("a")["state"];assert s["cash"] is None and s["missing_funding"]==1 and s["closed"]==1;l.close()
def test_product_tier_and_margin_breach(tmp_path):
    p=dict(symbol="BTCUSD",contract_type="perpetual_futures",is_quanto=False,maintenance_margin=".25",initial_margin=".5",max_leverage_notional="100000",taker_commission_rate=".0005")
    assert product_terms(p,"BTCUSD",.005,60000)["maintenance"]==.0025
    with pytest.raises(ValueError):product_terms(p,"BTCUSD",2,60000)
    l=Ledger(tmp_path/"ledger.db");l.register("a",0,PAPER_CONFIG,100)
    l.consume("a",1,"entry",dict(side=1,entry_at=100),100,100,q(100),market())
    m=market();m.update(mark=53000,mark_at=101)
    l.advance("a",101,q(101,52999,53001),m)
    assert l.lane("a")["state"]["closed"]==1;l.close()
