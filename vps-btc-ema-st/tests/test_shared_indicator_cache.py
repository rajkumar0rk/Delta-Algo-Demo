import sys,copy,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from shared_indicator_cache import shared_close,state
from rsi_version_c import Bar
from rsi_version_c_runner import Indicators
from btc_rsi_d_runner import Indicators as Swing

@pytest.mark.parametrize("cls,hours",[(Indicators,256),(Swing,1024)])
def test_exact_live_transition_parity_and_cache_hit(tmp_path,cls,hours):
    tmp_path.chmod(0o700)
    t=1024*3600
    h15=[Bar(t-(256-i)*900,100+i*.01,101+i*.01,99+i*.01,100+i*.01) for i in range(256)]
    h60=[Bar(t-(hours-i)*3600,100+i*.01,101+i*.01,99+i*.01,100+i*.01) for i in range(hours)]
    original=cls(h15,h60,[],"ETH",True)
    a=copy.deepcopy(original);b=copy.deepcopy(original);ref=copy.deepcopy(original)
    for i in range(61):
        bar=Bar(t+i*60,100+i*.02,101+i*.02,99+i*.02,100+i*.02)
        want=ref.close(bar)
        one,hit=shared_close(a,bar,tmp_path);assert not hit and one==want
        two,hit=shared_close(b,bar,tmp_path);assert hit and two==want
        assert state(a)==state(b)==state(ref)
    assert len(list(tmp_path.glob("*.json")))<=256

def test_corrupt_cache_falls_back(tmp_path):
    tmp_path.chmod(0o700)
    t=1024*3600
    h15=[Bar(t-(256-i)*900,100,101,99,100) for i in range(256)]
    h60=[Bar(t-(256-i)*3600,100,101,99,100) for i in range(256)]
    a=Indicators(h15,h60,[]);b=copy.deepcopy(a)
    bar=Bar(t,100,101,99,100);x,_=shared_close(a,bar,tmp_path)
    for p in tmp_path.glob("*.json"):p.write_text("invalid")
    y,hit=shared_close(b,bar,tmp_path);assert not hit and x==y and state(a)==state(b)
