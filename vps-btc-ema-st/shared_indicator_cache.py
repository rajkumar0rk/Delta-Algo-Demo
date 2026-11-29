"""Exact-state, bounded tmpfs memoization of a completed indicator transition.
No network or database calls. A miss, corrupt file or busy lock uses local math.
Different seeds, ATR profiles, candle histories and indicator code cannot share a key.
"""
import fcntl,hashlib,json,math,os,time,tempfile
from pathlib import Path
from dataclasses import asdict
from rsi_version_c import Bar

VERSION="indicator-transition-v2"
MAX_FILES=256
MAX_BYTES=131072

def encode(v):
    if isinstance(v,Bar):return {"bar":asdict(v)}
    if isinstance(v,list):return [encode(x) for x in v]
    if v is None or isinstance(v,(bool,int,str)):return v
    if isinstance(v,float) and math.isfinite(v):return v
    raise ValueError("unsupported indicator value")

def decode(v):
    if isinstance(v,dict):
        if set(v)!={"bar"} or not isinstance(v["bar"],dict) or set(v["bar"])!={"ts","o","h","l","c"}:raise ValueError("invalid bar")
        return Bar(**v["bar"])
    if isinstance(v,list):return [decode(x) for x in v]
    return encode(v)

def dump(v):
    return json.dumps(v,sort_keys=True,separators=(",",":"),allow_nan=False).encode()

def digest(v):return hashlib.sha256(dump(v)).hexdigest()

def state(ind):
    out={}
    for k,v in vars(ind).items():
        if k in ("rsi","ema","atr") and v is not None:
            out[k]={name:encode(x) for name,x in vars(v).items()}
        else:out[k]=encode(v)
    return out

def restore(ind,after):
    if set(after)!=set(vars(ind)):raise ValueError("indicator shape")
    changes=[]
    for k,v in after.items():
        old=getattr(ind,k)
        if k in ("rsi","ema","atr") and old is not None:
            if not isinstance(v,dict) or set(v)!=set(vars(old)):raise ValueError("component shape")
            changes.extend((old,name,decode(x)) for name,x in v.items())
        else:changes.append((ind,k,decode(v)))
    # Decode and validate the complete state before mutating anything.
    for obj,k,v in changes:setattr(obj,k,v)

def code_identity(ind):
    # Actual source revisions, not just the class name. BTC and ETH D share
    # the same class; pinned legacy math remains isolated automatically.
    import inspect
    classes=[type(ind)]+[type(getattr(ind,k)) for k in ("rsi","ema","atr") if getattr(ind,k,None) is not None]
    return [(c.__module__,c.__name__,hashlib.sha256(inspect.getsource(c).encode()).hexdigest()) for c in classes]

def shared_close(ind,bar,root):
    try:
        root=Path(root);root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if root.is_symlink() or root.stat().st_uid!=os.getuid() or root.stat().st_mode&0o077:return ind.close(bar),False
        identity=getattr(ind,"_shared_code_identity",None)
        # Never add memoization metadata to the serialized indicator object.
        if identity is not None:raise ValueError("unexpected identity field")
        key=digest([VERSION,code_identity(ind),state(ind),encode(bar)])
        path=root/(key+".json")
        lock=open(root/("lock-"+str(int(key[:4],16)%16)),"a")
    except (OSError,ValueError,TypeError):return ind.close(bar),False
    with lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:return ind.close(bar),False
        try:
            if path.stat().st_size>MAX_BYTES:raise ValueError("cache size")
            obj=json.loads(path.read_bytes())
            payload=obj["payload"]
            if obj["digest"]!=digest(payload) or payload["key"]!=key:raise ValueError("cache identity")
            vals={k:decode(v) for k,v in payload["values"].items()}
            if set(vals)-{"bar15","rsi","previous_rsi","previous15","ema","ema4","atr"} or not {"bar15","rsi","previous_rsi","previous15","ema"}<=set(vals):raise ValueError("cache output shape")
            restore(ind,payload["state"])
            return vals,True
        except (OSError,ValueError,TypeError,KeyError):pass
        values=ind.close(bar)
        try:
            payload=dict(key=key,state=state(ind),values={k:encode(v) for k,v in values.items()})
            raw=dump(dict(payload=payload,digest=digest(payload)))
            if len(raw)>MAX_BYTES:return values,False
            # Limit total entries. A race between shards can only temporarily
            # add at most 15 files; tmpfs cache is never authoritative state.
            files=sorted(root.glob("*.json"),key=lambda p:p.stat().st_mtime)
            for old in files[:max(0,len(files)-MAX_FILES+1)]:
                old.unlink(missing_ok=True)
            with tempfile.NamedTemporaryFile(dir=root,delete=False) as f:
                tmp=Path(f.name);f.write(raw)
            try:os.replace(tmp,path)
            finally:tmp.unlink(missing_ok=True)
        except (OSError,TypeError,ValueError):pass
        return values,False
