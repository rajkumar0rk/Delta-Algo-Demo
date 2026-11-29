import sys,pytest,multiprocessing,json,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from host_public_budget import HostPublicBudget
from shared_candle_aggregate import shared_aggregate
from rsi_version_c import Bar,aggregate

def _attempt(root,result):
    result.put(HostPublicBudget(root,limit=5,clock=lambda:100.).admit())

def test_host_budget_concurrent_processes(tmp_path):
    root=tmp_path/"budget"
    ctx=multiprocessing.get_context("fork");result=ctx.Queue()
    jobs=[ctx.Process(target=_attempt,args=(root,result)) for _ in range(16)]
    for p in jobs:p.start()
    for p in jobs:p.join(5);assert p.exitcode==0
    accepted=sum(result.get(timeout=1) for _ in jobs)
    assert 1<=accepted<=5
    a=HostPublicBudget(root,limit=5,clock=lambda:100.)
    while a.admit():accepted+=1
    assert accepted==5
    assert HostPublicBudget(root,limit=5,clock=lambda:101.).admit()
    (root/"budget.json").write_text("broken")
    assert not a.admit()

def test_direct_fallback_uses_same_budget(monkeypatch,tmp_path):
    import requests
    from resilient_public_client import PublicSession
    monkeypatch.setenv("DELTA_HOST_PUBLIC_BUDGET",str(tmp_path/"budget"))
    monkeypatch.setattr(requests.Session,"request",lambda self,method,url,**kw: (_ for _ in ()).throw(requests.ConnectionError()) if "127.0.0.1" in url else pytest.fail("must not bypass exhausted budget"))
    s=PublicSession();monkeypatch.setattr(s.host_budget,"admit",lambda:False)
    assert s.get("https://api.india.delta.exchange/v2/tickers/BTCUSD").status_code==429

@pytest.mark.parametrize("period",[900,3600])
def test_exact_aggregate_reuse_and_data_mismatch(tmp_path,period):
    bars=[Bar(period+i*60,100+i,101+i,99+i,100+i) for i in range(period//60)]
    root=tmp_path/"candles"
    result,hit=shared_aggregate(bars,period,root);assert not hit and result==aggregate(bars,period)
    again,hit=shared_aggregate(list(bars),period,root);assert hit and again==result
    changed=list(bars);b=changed[1];changed[1]=Bar(b.ts,b.o,b.h+100,b.l,b.c)
    result,hit=shared_aggregate(changed,period,root);assert not hit and result==aggregate(changed,period)
    with pytest.raises(ValueError):shared_aggregate(bars[:-1],period,root)
