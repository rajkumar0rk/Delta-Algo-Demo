import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from grouped_l2_runner import specification
def test_group_identity():
    for asset in ("BTC","ETH"):
        lanes,metrics,hold=specification(asset)
        assert len(lanes)==4 and hold==3600*10**9
        for id,cls in lanes:
            e=cls()
            assert e.state["profile"]==id and id.startswith(asset+"-")
            assert e.state["paper_account"]["config"]["contracts"]==1
            assert e.state["paper_account"]["config"]["leverage"]==1
            assert e.state["position"] is None
        assert len({id for id,_ in lanes})==4
