import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from paper_execution_service import MarketEvidence

def test_causal_funding_and_quote():
    m=MarketEvidence("BTCUSD");due=28800
    assert m.accept(dict(type="funding_rate",sy="BTCUSD",ts=due-60,fr=.01,nfr=due,fi=28800),due-59.9)
    assert m.accept(dict(type="mark_price",sy="MARK:BTCUSD",ts=due-1,p="60000"),due-.9)
    assert not m.settle(due-.1)
    result=m.settle(due+.1)[str(due)]
    assert result["rate"]==pytest.approx(.0001) and result["mark"]==60000
    assert not m.settle(due+.2)
    assert m.accept(dict(type="ob_l1",sy="BTCUSD",ts=due,bp="60000",ap="60001",bs="10",**{"as":"10"}),due+.1)
    assert m.quote.fill(1,5,due+.1)==60001
    assert m.quote.fill(1,11,due+.1) is None
def test_no_post_boundary_rate_or_mark_substitution():
    m=MarketEvidence("BTCUSD");due=28800
    m.accept(dict(type="funding_rate",sy="BTCUSD",ts=due-60,fr=.01,nfr=due,fi=28800),due-59.9)
    m.accept(dict(type="mark_price",sy="MARK:BTCUSD",ts=due+1,p=60000),due+1.1)
    assert not m.settle(due+2)
