"""ETH adaptation of BTC D dual-entry logic, with frozen ETH A/B ATR risk."""
import math
from btc_rsi_d import VersionD,FLAGS
from rsi_version_c import VersionC
from eth_rsi import ETH_PAPER_CONFIG

ID="eth_rsi14_swing_chandelier_d"

class EthVersionD(VersionD):
    asset="ETH"
    variant="D"
    quantity_key="quantity_eth"
    contract_value_key="contract_value_eth"
    paper_config=dict(ETH_PAPER_CONFIG,asset="ETH",variant="D")
    def __init__(self,tick,state=None,paper=True):
        if state is not None and state.get("eth_variant")!="D":raise ValueError("ETH D journal identity mismatch")
        VersionC.__init__(self,tick,state,paper)
        self.state["eth_variant"]="D"
    def entry_risk(self,price,side):
        a=self.state.get("current_atr")
        if not a or not math.isfinite(a) or a<=0 or price-side*4*a<=0:return None
        return dict(initial_distance=4*a,fee_activation=3*a,trail_activation=12*a,
                    entry_atr=a,trail_distance=self.distance(a))
