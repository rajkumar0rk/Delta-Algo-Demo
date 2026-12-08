"""Exact journal parity for infrastructure-only execution-loop optimization.

The old scheduler always called advance/protect/advance. The candidate skips
the last advance only if protect did not persist an exit request. Compare
every durable row, not merely net P&L, at each identical observation time.
No real orders, network calls, or historical coverage claims.
"""
import copy,sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import lead_lag,eth_lead_lag
from paper_execution_ledger import Quote
from shared_l2_relay import Relay
from oi_book import DeltaBook
from optimized_oi_book import BadBook
import zlib

def journal(l):
    return (list(map(tuple,l.db.execute("SELECT * FROM lanes ORDER BY id"))),
            list(map(tuple,l.db.execute("SELECT * FROM events ORDER BY id"))))

def legacy(l,mod,t,q,m,signals):
    for lane in mod.LANES:
        l.advance(lane,t,q,m)
        l.protect(lane,t,q,m)
        l.advance(lane,t,q,m)
    return [l.decide(lane,signals[lane],q,m,t) for lane in mod.LANES]

def candidate(l,mod,t,q,m,signals):
    for lane in mod.LANES:
        l.advance(lane,t,q,m)
        if l.protect(lane,t,q,m):
            l.advance(lane,t,q,m)
    return [l.decide(lane,signals[lane],q,m,t) for lane in mod.LANES]

@pytest.mark.parametrize("mod,price",[(lead_lag,60000.),(eth_lead_lag,2000.)])
@pytest.mark.parametrize("side",[1,-1])
@pytest.mark.parametrize("case",["hold","convergence","missing_depth","funding","missing_funding","margin_breach","pre_liquidation","stale_market"])
def test_legacy_vs_optimized_complete_journal(tmp_path,monkeypatch,mod,price,side,case):
    a=mod.LeadLagLedger(tmp_path/"old.sqlite",1000.)
    b=mod.LeadLagLedger(tmp_path/"new.sqlite",1000.)
    due=1200
    def market(t,mark=price,settlements=None):
        return dict(terms=dict(maintenance=.005,initial=.01,threshold=1000000.,fee=.00059),interval=28800,next_due=due if t<due else due+28800,rate_at=t-1,product_at=t-1,mark=mark,mark_at=t-1,settlements=settlements or {})
    def q(t,p=price,size=10):
        return Quote(t-.01,t,p-0.1,p+0.1,size,size)
    def step(t,quote,m,spread=None):
        signals={}
        for lane in mod.LANES:
            signals[lane]=None if spread is None else dict(long_spread=spread,short_spread=spread,signal_observed_at=t,minute_end=int(t//60)*60 if lane==mod.CANDLE else None)
        assert legacy(a,mod,t,quote,copy.deepcopy(m),signals)==candidate(b,mod,t,quote,copy.deepcopy(m),signals)
        assert journal(a)==journal(b)
    try:
        step(1000.,q(1000.),market(1000.),side*mod.ENTRY*2)
        assert all(a.lane(i)["state"]["position"] for i in mod.LANES)
        step(1000.05,q(1000.05),market(1000.05),side*mod.ENTRY*2)
        if case=="hold":
            step(1000.1,q(1000.1),market(1000.1))
        elif case=="convergence":
            step(1080.,q(1080.),market(1080.),0.)
            assert all(a.lane(i)["state"]["position"] is None for i in mod.LANES)
        elif case=="missing_depth":
            step(1080.,q(1080.,size=1),market(1080.),0.)
            assert all(a.lane(i)["state"]["position"]["pending_exit"] for i in mod.LANES)
            step(1080.05,None,market(1080.05))
            step(1080.1,q(1080.1),market(1080.1))
            assert all(a.lane(i)["state"]["position"] is None for i in mod.LANES)
        elif case in ("funding","missing_funding"):
            evidence={str(due):dict(due=due,rate_at=due-10,mark_at=due-1,mark=price,rate=.0001,interval=28800)} if case=="funding" else {}
            step(1200.,q(1200.),market(1200.,settlements=evidence))
            assert all(a.lane(i)["state"]["position"]["funding_complete"]==(case=="funding") for i in mod.LANES)
            step(1200.05,q(1200.05),market(1200.05,settlements=evidence),0.)
        elif case=="margin_breach":
            adverse=price*(.8 if side==1 else 1.2)
            step(1001.,q(1001.,adverse),market(1001.,mark=adverse))
            assert all(a.lane(i)["state"]["position"] is None for i in mod.LANES)
        elif case=="pre_liquidation":
            # Isolate the protective-buffer branch from ordinary margin breach.
            monkeypatch.setattr(mod,"isolated_margin_estimate",lambda *args,**kwargs:dict(at_risk=True))
            step(1001.,q(1001.),market(1001.))
            assert all(a.lane(i)["state"]["position"] is None for i in mod.LANES)
        elif case=="stale_market":
            stale=market(1001.)
            stale["mark_at"]=990.
            step(1001.,None,stale)
            assert all(a.lane(i)["state"]["position"] for i in mod.LANES)
        assert journal(a)==journal(b)
    finally:
        a.close();b.close()

@pytest.mark.parametrize("symbol,bid,ask",[("BTCUSD","59999","60000"),("ETHUSD","1999","2000")])
def test_direct_and_relay_book_parity(symbol,bid,ask):
    r=Relay();r.connected_symbols.add(symbol)
    direct=DeltaBook(symbol);local=DeltaBook(symbol)
    stamp=1796083200000000
    snap=dict(type="ob_updates",sy=symbol,action="snapshot",seq=100,a=[[ask,"10"]],b=[[bid,"15"]],ts=stamp)
    snap["cs"]=zlib.crc32(f"{ask}:10|{bid}:15".encode())&0xffffffff
    direct.update(snap);r.accept(snap,1.)
    client=r.attach(symbol,1.1)
    _,forwarded=client[1].get_nowait()
    assert forwarded["ts"]==stamp
    local.update(forwarded)
    assert local.checkpoint()==direct.checkpoint()
    for i in range(1,31):
        delta=dict(type="ob_updates",sy=symbol,action="update",seq=100+i,a=[[ask,str(10+i)]],b=[],ts=stamp+i*100000)
        delta["cs"]=zlib.crc32(f"{ask}:{10+i}|{bid}:15".encode())&0xffffffff
        direct.update(delta);r.accept(delta,1.+i*.1)
        _,forwarded=client[1].get_nowait()
        assert forwarded==delta
        local.update(forwarded)
        assert local.checkpoint()==direct.checkpoint()
        assert local.levels()==direct.levels()
    with pytest.raises(BadBook):r.accept(dict(delta,seq=999),4.2)
    r.reset();assert client[1].get_nowait() is None
