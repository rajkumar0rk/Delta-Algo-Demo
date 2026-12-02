import random,zlib,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from optimized_oi_book import DeltaBook,ReferenceDeltaBook,BadBook
import pytest
def test_indexed_book_exact_parity():
    rng=random.Random(20261202);r=ReferenceDeltaBook("BTCUSD");b=DeltaBook("BTCUSD")
    asks={str(61000+i*.5):"2" for i in range(200)};bids={str(60999-i*.5):"3" for i in range(200)}
    def msg(seq,action,a,bb):
        fmt=lambda xs:','.join(f'{p}:{q}' for p,q in xs)
        crc=zlib.crc32((fmt(sorted(asks.items(),key=lambda x:float(x[0]))[:10])+'|'+fmt(sorted(bids.items(),key=lambda x:-float(x[0]))[:10])).encode())&0xffffffff
        return dict(type="ob_updates",sy="BTCUSD",action=action,seq=seq,cs=crc,a=a,b=bb)
    m=msg(1,"snapshot",[list(x) for x in asks.items()],[list(x) for x in bids.items()])
    for x in (r,b):x.update(m)
    for seq in range(2,1002):
        aa=[];bb=[]
        for side,changes,base,d in ((asks,aa,61000,1),(bids,bb,60999,-1)):
            for _ in range(4):
                p=str(base+d*rng.randrange(300)*.5);q=str(rng.randrange(6))
                if q=="0":side.pop(p,None)
                else:side[p]=q
                changes.append([p,q])
        m=msg(seq,"update",aa,bb)
        assert r.update(m)==b.update(m)
        assert r.levels()==b.levels() and r.checkpoint()==b.checkpoint()
    for x in (r,b):
        with pytest.raises(BadBook):x.update(dict(m,seq=1003))
