"""Read-only comparison of Rust-captured public quotes against Python kernels.
Reports counts only. The input is a bounded temporary public quote trace.
No credential reads, network requests, exchange writes or live service imports.
"""
import ast,json,math,sys
from pathlib import Path
from types import SimpleNamespace
root=Path(sys.argv[1]);trace=Path(sys.argv[2])
def load(file,entry,exit):
    p=root/file
    tree=ast.parse(p.read_text())
    body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ("live_signal","action")]
    assert len(body)==2
    env=dict(math=math,ENTRY=entry,EXIT=exit,MAX_AGE=2.,MAX_SKEW=1.)
    exec(compile(ast.Module(body=body,type_ignores=[]),file,"exec"),env)
    return env
refs={"BTC":load("lead_lag.py",100.,25.),"ETH":load("eth_lead_lag.py",.00125,.0003125)}
counts={"BTC":0,"ETH":0};actions={"BTC":0,"ETH":0};mismatches=0
assert trace.stat().st_size<40*1024*1024,"trace_bound"
def q(v):
    return SimpleNamespace(**dict(zip(("at","observed","bid","ask","bid_size","ask_size"),v)))
with trace.open() as f:
    for line in f:
        v=json.loads(line);asset=v["asset"];ref=refs[asset];counts[asset]+=1
        sig=ref["live_signal"](q(v["binance"]),q(v["delta"]),v["at"])
        expected=[ref["action"](side,sig["long_spread"],sig["short_spread"]) if sig else "HOLD" for side in (-1,0,1)]
        mismatches+=sum(a!=b for a,b in zip(expected,v["actions"]))
        actions[asset]+=3
        assert len(v["actions"])==3
print("LIVE_QUOTE_PARITY",json.dumps(dict(samples=counts,decisions=actions,mismatches=mismatches,orders_enabled=False)),flush=True)
assert min(counts.values())>=100 and mismatches==0
