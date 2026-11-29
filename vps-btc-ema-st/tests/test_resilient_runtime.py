import sys,pytest,asyncio
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from runtime_observer import portfolio
from resilient_public_client import PublicSession,StreamFailover
from resilient_market_data import Hub
def test_portfolio_does_not_double_count_exchange_or_stale_paper():
    data=dict(lanes=[dict(id="a",paper=True,state="healthy",paper_equity_bid_usd=100),
        dict(id="b",paper=True,state="degraded",paper_equity_bid_usd=100),
        dict(id="c",order_writes=True,exchange_equity_usd=1000,state="healthy")])
    r=portfolio(data);assert r["paper_equity_usd"] is None and r["exchange_equity_usd"] is None
    data["lanes"][1]["state"]="healthy";assert portfolio(data)["paper_equity_usd"]==200
def test_private_api_rejected():
    with pytest.raises(ValueError):PublicSession().get("https://api.india.delta.exchange/v2/orders")
def test_failover_rotation():
    s=StreamFailover();assert ":8771/" in s.source
    s.failed();assert ":8770/" in s.source
    s.failed();assert s.source.startswith("wss://")
def test_hub_budget():
    h=Hub()
    assert all(h.budget.admit() for _ in range(20)) and not h.budget.admit()

def test_public_rest_failover_and_429(monkeypatch):
    import requests
    urls=[]
    class Response:
        def __init__(self,status):self.status_code=status
    def request(self,method,url,**kwargs):
        urls.append(url)
        if len(urls)==1:raise requests.ConnectionError()
        return Response(429)
    monkeypatch.setattr(requests.Session,"request",request)
    assert PublicSession().get("https://api.india.delta.exchange/v2/tickers/BTCUSD").status_code==429
    assert len(urls)==2 and ":8771/" in urls[0] and ":8770/" in urls[1]
