import sys,time,threading,pytest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from runtime_safety import RequestBudget,FeedSelector,RiskObservation,closed_drawdown,executable_shadow
from async_paper_journal import AsyncPaperJournal
from rsi_version_c_runner import Journal
from rsi_version_c import Bar
from shared_indicator_engine import SharedIndicators

def test_request_budget_and_failover():
    now=[0];b=RequestBudget(2,1,lambda:now[0])
    assert b.admit() and b.admit() and not b.admit()
    now[0]=1;assert b.admit()
    s=FeedSelector(["primary","standby","direct"])
    assert s.url=="primary" and s.failed()=="standby" and s.failed()=="direct" and s.next_session()=="primary"
def test_drawdown_uses_peak():
    assert closed_drawdown([100,-20],100)==(20,10)
def test_quote_execution_shadow():
    a=executable_shadow(1,100,110,99,101,109,111,1)
    assert a["quote_net_usd"]<a["trade_net_usd"]
def test_shadow_never_changes_state():
    p=dict(side=1,entry_at=100,stop=95);r=RiskObservation()
    assert r.observe(p,94,101,101.1) and not r.observe(p,90,100,101.1)
    assert r.crossings==1 and p["stop"]==95
def test_async_journal_state_and_heartbeat(tmp_path):
    e=SimpleNamespace(state=dict(position=None),events=[dict(kind="init")])
    j=AsyncPaperJournal(tmp_path);j.save(e,dict(now=1))
    assert not e.events
    j.save(e,dict(now=2));e.state["position"]={"stop":90};e.events.append(dict(kind="entry"));j.save(e,dict(now=3));j.close()
    q=Journal(tmp_path)
    try:
        assert q.saved["position"]["stop"]==90
        assert q.db.execute("select count(*) from events").fetchone()[0]==2
    finally:q.close()
def test_shared_indicators_gap():
    h15=[Bar(i*900,3000,3010,2990,3000) for i in range(256)]
    h60=[Bar(i*3600,3000,3010,2990,3000) for i in range(1024)]
    x=SharedIndicators("ETH",h15,h60,[])
    t=1024*3600;x.trade(3000,t);y=x.trade(3001,t+60)
    assert y["end"]==t+60 and y["normal"]["ema"]==3000 and y["swing"]["ema4"]==3000
    assert x.trade(3002,t+180) is None and not x.valid

def test_performance_reports_actual_peak_drawdown():
    from dashboard_v3_data import performance_series
    rows=[dict(closed_at_utc="2025-01-01T00:00:00+00:00",net_pnl_usd=100.),
          dict(closed_at_utc="2025-01-02T00:00:00+00:00",net_pnl_usd=-20.)]
    s=performance_series(rows,baseline=100)["summary"]
    assert s["max_closed_drawdown_usd"]==20 and s["max_closed_drawdown_pct"]==10
