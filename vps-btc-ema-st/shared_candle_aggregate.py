"""Reuse exact completed 15m/1h OHLC aggregation independent of RSI/EMA seed.
Input identity covers the full ordered set of minute bars, not merely time.
A miss or lock contention computes the original local aggregate.
"""
import hashlib,json,os,stat,tempfile,fcntl
from pathlib import Path
from dataclasses import asdict
from rsi_version_c import Bar,aggregate
from functools import lru_cache
import inspect

@lru_cache(maxsize=1)
def algorithm():
    return hashlib.sha256(inspect.getsource(aggregate).encode()).hexdigest()

def shared_aggregate(bars,period,root):
    if period not in (900,3600) or len(bars)!=period//60 or not bars or bars[0].ts%period or any(b.ts!=bars[0].ts+i*60 for i,b in enumerate(bars)):
        return aggregate(bars,period),False
    def dump(obj):return json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
    key=hashlib.sha256(dump([algorithm(),period,[asdict(b) for b in bars]])).hexdigest()
    path=Path(root)
    try:
        path.mkdir(mode=0o700,parents=True,exist_ok=True)
        st=path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:return aggregate(bars,period),False
        lock=open(path/("lock-"+str(int(key[:4],16)%16)),"a")
    except OSError:return aggregate(bars,period),False
    with lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:return aggregate(bars,period),False
        cache=path/(key+".json")
        try:
            if cache.stat().st_size>4096:raise ValueError("invalid cache size")
            obj=json.loads(cache.read_bytes())
            body=obj["bar"]
            if obj["key"]!=key or obj["digest"]!=hashlib.sha256(dump([key,body])).hexdigest():raise ValueError("invalid cache identity")
            result=Bar(**body)
            if result.ts!=bars[0].ts or result.o!=bars[0].o or result.c!=bars[-1].c:raise ValueError("cache boundary")
            return result,True
        except (OSError,ValueError,TypeError,KeyError):pass
        result=aggregate(bars,period)
        try:
            body=asdict(result);raw=dump(dict(key=key,bar=body,digest=hashlib.sha256(dump([key,body])).hexdigest()))
            files=sorted(path.glob("*.json"),key=lambda p:p.stat().st_mtime)
            for old in files[:max(0,len(files)-127)]:old.unlink(missing_ok=True)
            with tempfile.NamedTemporaryFile(dir=path,delete=False) as f:
                tmp=Path(f.name);f.write(raw)
            try:os.replace(tmp,cache)
            finally:tmp.unlink(missing_ok=True)
        except OSError:pass
        return result,False

hits=misses=0
def aggregate_completed(bars,period):
    global hits,misses
    root=os.environ.get("DELTA_SHARED_CANDLE_AGGREGATES")
    if not root:return aggregate(bars,period)
    bar,hit=shared_aggregate(bars,period,root)
    hits+=int(hit);misses+=int(not hit)
    return bar

def metrics():
    return dict(shared_candle_hits=hits,shared_candle_misses=misses,shared_candle_aggregation_enabled=bool(os.environ.get("DELTA_SHARED_CANDLE_AGGREGATES")))
