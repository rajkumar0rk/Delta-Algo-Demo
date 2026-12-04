import sys,zlib,asyncio,pytest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from shared_l2_relay import Relay,snapshot,MAX_QUEUE
from optimized_oi_book import DeltaBook,BadBook
def msg(sym="ETHUSD"):
    m=dict(type="ob_updates",sy=sym,action="snapshot",seq=10,a=[["1701","10"]],b=[["1700","10"]])
    m["cs"]=zlib.crc32(b"1701:10|1700:10")&0xffffffff
    return m
def test_verified_snapshot_and_delta_parity():
    r=Relay();r.connected_symbols.update(("BTCUSD","ETHUSD"));r.accept(msg(),10)
    c=r.attach("ETHUSD",10.1)
    _,m=c[1].get_nowait();b=DeltaBook("ETHUSD")
    b.update(m);assert b.checkpoint()==r.books["ETHUSD"].checkpoint()
    update=dict(type="ob_updates",sy="ETHUSD",action="update",seq=11,a=[["1701","12"]],b=[])
    update["cs"]=zlib.crc32(b"1701:12|1700:10")&0xffffffff
    r.accept(update,10.2);_,m=c[1].get_nowait();b.update(m)
    assert b.checkpoint()==r.books["ETHUSD"].checkpoint()
    with pytest.raises(BadBook):r.accept(dict(update,seq=13),10.3)
    r.reset();assert c[1].get_nowait() is None
def test_no_stale_snapshot_or_cross_asset():
    r=Relay();r.connected_symbols.update(("BTCUSD","ETHUSD"));r.accept(msg(),10)
    with pytest.raises(BadBook):r.attach("ETHUSD",13)
    with pytest.raises(BadBook):r.attach("BTCUSD",10.1)
    c=r.attach("ETHUSD",10.1);c[1].get_nowait()
    r.accept(dict(type="trades",sy="BTCUSD"),10.2)
    assert c[1].empty()
    for i in range(MAX_QUEUE+1):r.accept(dict(type="trades",sy="ETHUSD"),10.2)
    assert c not in r.clients and c[1].get_nowait() is None

def test_btc_failure_does_not_interrupt_eth():
    r=Relay();r.connected_symbols.update(("BTCUSD","ETHUSD"))
    r.accept(msg("BTCUSD"),10);r.accept(msg("ETHUSD"),10)
    btc=r.attach("BTCUSD",10.1);eth=r.attach("ETHUSD",10.1)
    btc[1].get_nowait();eth[1].get_nowait()
    r.reset_symbol("BTCUSD")
    assert btc[1].get_nowait() is None
    assert eth in r.clients and eth[1].empty()
    assert r.status(10.2)["symbols"]["ETHUSD"]["book_verified"]
    assert not r.status(10.2)["symbols"]["BTCUSD"]["book_verified"]
    update=dict(type="ob_updates",sy="ETHUSD",action="update",seq=11,a=[["1701","12"]],b=[])
    update["cs"]=zlib.crc32(b"1701:12|1700:10")&0xffffffff
    r.accept(update,10.2)
    assert eth[1].get_nowait()[1]["seq"]==11
    r.connected_symbols.add("BTCUSD");r.accept(msg("BTCUSD"),10.3)
    assert r.status(10.3)["symbols"]["BTCUSD"]["book_verified"]
    assert eth in r.clients
