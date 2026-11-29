import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from public_market import PublicMarket
from resilient_public_client import PublicSession
from oi_expansion_runner import poll_oi

def test_opt_in_public_only(monkeypatch):
    monkeypatch.delenv("DELTA_RESILIENT_PUBLIC_FEED",raising=False)
    c=PublicMarket();assert not isinstance(c.session,PublicSession);c.session.close()
    monkeypatch.setenv("DELTA_RESILIENT_PUBLIC_FEED","1")
    c=PublicMarket();assert isinstance(c.session,PublicSession);c.session.close()

def test_oi_uses_public_client(monkeypatch):
    monkeypatch.setattr(PublicMarket,"ticker",lambda self,symbol:dict(symbol=symbol,oi="1200"))
    assert poll_oi()==1200
    monkeypatch.setattr(PublicMarket,"ticker",lambda self,symbol:dict(symbol="ETHUSD",oi="1200"))
    with pytest.raises(ValueError):poll_oi()

def test_fallback_503_and_refuse_private(monkeypatch):
    import requests
    seen=[]
    class Response:
        def __init__(self,status):self.status_code=status
    def read(self,method,url,**kw):
        seen.append(url);return Response(503 if len(seen)==1 else 200)
    monkeypatch.setattr(requests.Session,"request",read)
    with PublicSession() as p:
        assert p.get("https://api.india.delta.exchange/v2/tickers/BTCUSD").status_code==200
        assert len(seen)==2 and ":8771/" in seen[0] and ":8770/" in seen[1]
        with pytest.raises(ValueError):p.get("https://cdn-ind.testnet.deltaex.org/v2/positions")
