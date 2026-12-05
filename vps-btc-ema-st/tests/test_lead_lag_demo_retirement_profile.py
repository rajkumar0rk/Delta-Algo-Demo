from pathlib import Path
import pytest
from retired_strategy_profile import RETIRED,patch_lead_b_only,patch_single_group,patch_xaut
from lead_lag_shared_signal import patch_paper

@pytest.mark.parametrize("asset",["BTC","ETH"])
def test_retire_A_preserve_B_and_publish_before_ledger(asset):
    path=Path(__file__).resolve().parents[1]/("lead_lag_continuity_service.py" if asset=="BTC" else "eth_lead_lag_continuity_service.py")
    code=patch_lead_b_only(patch_paper(path.read_text(),asset),asset)
    assert 'self.ledger.decide(CANDLE' not in code
    assert 'self.ledger.decide(LIVE' in code
    assert 'for id in (LIVE,):' in code
    assert 'self.publish_current_bbo()' in code
    assert 's.stream("binance_kline"' not in code
    assert patch_lead_b_only(code,asset)==code

def test_only_requested_ids():
    assert len(RETIRED)==15
    assert not RETIRED&{"BTC-LEAD-LAG-L1","ETH-LEAD-LAG-L1","BTC-LEAD-LAG-L1-SUB1","ETH-LEAD-LAG-L1-SUB1","BTC-OI-RETEST-R8-FROZEN","XAUT-OI-EXPANSION-R6-FROZEN","XAUT-FLOW-REVERSAL-R19-FROZEN","ETH_futures_paper15m"}

def test_group_narrowing_compiles():
    root=Path(__file__).resolve().parents[1]
    assert "len(LANES)<1" in patch_single_group((root/"grouped_l2_runner.py").read_text())
    assert "for id,cls in selected" in patch_xaut((root/"xaut_l2_runner.py").read_text())
