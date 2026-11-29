import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from paper_risk_models import FundingEvidence,modeled_funding,isolated_margin_estimate,portfolio_entry_gate

def test_funding_is_causal_and_missing_stays_unknown():
    e=FundingEvidence(99,100,.001,60000)
    assert modeled_funding(1,.005,100,e)==pytest.approx(-.3)
    assert modeled_funding(-1,.005,100,e)==pytest.approx(.3)
    assert modeled_funding(1,.005,100,FundingEvidence(101,100,.001,60000)) is None
    assert modeled_funding(1,.005,100,None) is None
def test_isolated_proxy_with_supplied_tier():
    q=isolated_margin_estimate(1,.005,60000,54000,30,.005,.00059)
    assert q["at_risk"] and not q["verified_exchange_liquidation"]
    assert isolated_margin_estimate(1,.005,60000,60000,30,.005,.00059)["at_risk"] is False
def test_entry_gate_requires_explicit_limits_and_fresh_evidence():
    assert portfolio_entry_gate({})==(True,"disabled")
    assert portfolio_entry_gate({},max_open_positions=3)==(False,"incomplete_risk_evidence")
    v=dict(paper_open_positions=3,paper_equity_usd=1000,unhealthy=[],incomplete_equity_lanes=[])
    assert portfolio_entry_gate(v,max_open_positions=3)==(False,"position_limit")
    assert portfolio_entry_gate(v,max_open_positions=4)==(True,"eligible")
