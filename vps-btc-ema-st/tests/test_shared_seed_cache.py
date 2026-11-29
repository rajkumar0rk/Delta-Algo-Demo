import sys,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from shared_seed_cache import read_seed
from rsi_version_c import Bar
def test_exact_seed_reuse_and_profile_isolation(tmp_path):
    end=3600*1024
    called=[]
    def load(n=256):
        called.append(n)
        return ([Bar(end-900*(256-i),100,101,99,100) for i in range(256)],
                [Bar(end-3600*(n-i),100,101,99,100) for i in range(n)],[])
    a=read_seed(tmp_path,"BTC",end,"normal",load)
    b=read_seed(tmp_path,"BTC",end,"normal",lambda:pytest.fail("unnecessary history read"))
    assert a==b and called==[256]
    read_seed(tmp_path,"BTC",end,"swing",lambda:load(1024))
    assert called==[256,1024]
    (tmp_path/f"v1-BTC-{end}-normal.json").write_text('invalid')
    assert read_seed(tmp_path,"BTC",end,"normal",load)==a
def test_seed_gap_rejected(tmp_path):
    with pytest.raises(ValueError):read_seed(tmp_path,"ETH",3600*1024,"normal",lambda:([],[],[]))
