import pytest
from eth15m_exit_variants import exit_decision,FIXED,PROTECT

@pytest.mark.parametrize("side",["buy","sell"])
def test_fixed_target_and_original_stop(side):
    d=1 if side=="buy" else -1
    p=dict(side=side,entry=3000.,risk=30.,target=3000+d*60,stop=3000-d*30,best=3000.,protected=False,liq_proxy=None,preliq_stop=None)
    assert exit_decision(p,3000+d*59,.05,FIXED) is None
    assert p["stop"]==3000-d*30
    assert exit_decision(p,3000+d*60,.05,FIXED)=="take_profit"
    assert exit_decision(p,3000-d*30,.05,FIXED)=="underlying_atr"

@pytest.mark.parametrize("side",["buy","sell"])
def test_protection_activates_only_at_two_r_and_never_loosens(side):
    d=1 if side=="buy" else -1
    p=dict(side=side,entry=3000.,risk=30.,target=3000+d*60,stop=3000-d*30,best=3000.,protected=False,liq_proxy=None,preliq_stop=None)
    assert exit_decision(p,3000+d*59,.05,PROTECT) is None
    assert not p["protected"] and p["stop"]==3000-d*30
    assert exit_decision(p,3000+d*60,.05,PROTECT) is None
    assert p["protected"] and p["stop"]==pytest.approx(3000+d*52.5)
    assert exit_decision(p,3000+d*120,.05,PROTECT) is None
    assert p["stop"]==pytest.approx(3000+d*75)
    assert exit_decision(p,3000+d*90,.05,PROTECT) is None
    assert p["stop"]==pytest.approx(3000+d*75)
    assert exit_decision(p,3000+d*75,.05,PROTECT)=="profit_protection"

def test_liquidation_priority():
    p=dict(side="buy",entry=3000.,risk=30.,target=3060.,stop=2970.,best=3000.,protected=False,liq_proxy=2900.,preliq_stop=2900.2)
    assert exit_decision(p,2899.,.05,PROTECT)=="liquidation_proxy"
