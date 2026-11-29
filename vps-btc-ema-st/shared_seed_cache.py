"""Cross-process cache of exact completed warmup candles.
Identical symbol, bounds, seed schema and profile only. No pickle or partial data.
Fail closed on validation; local computation remains the causal reference.
"""
import fcntl,json,os,time,tempfile,hashlib
from pathlib import Path
from dataclasses import asdict
from rsi_version_c import Bar

def read_seed(root,asset,cutoff,profile,loader):
    if asset not in ("BTC","ETH") or profile not in ("normal","swing") or not isinstance(cutoff,int) or cutoff%60:raise ValueError("invalid seed key")
    root=Path(root);root.mkdir(mode=0o700,parents=True,exist_ok=True)
    key=f"v1-{asset}-{cutoff}-{profile}"
    path=root/(key+".json")
    # Fixed sharded locks bound inode growth, serialize identical warmups.
    slot=int(hashlib.sha256(key.encode()).hexdigest()[:4],16)%16
    with open(root/f"lock-{slot}","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        def validate(groups):
            if len(groups)!=3:raise ValueError("invalid seed groups")
            for bars,seconds,count,end in zip(groups,(900,3600,60),(256,1024 if profile=="swing" else 256,(cutoff%3600)//60),(cutoff//900*900,cutoff//3600*3600,cutoff)):
                if len(bars)!=count or any(b.ts!=end-count*seconds+i*seconds for i,b in enumerate(bars)):raise ValueError("seed continuity")
            return tuple(list(bars) for bars in groups)
        try:
            obj=json.loads(path.read_text())
            if obj["key"]!=key:raise ValueError("wrong seed identity")
            return validate([[Bar(**v) for v in group] for group in obj["groups"]])
        except (OSError,ValueError,KeyError,TypeError):pass
        groups=validate(loader())
        with tempfile.NamedTemporaryFile(mode="w",dir=root,delete=False) as f:
            tmp=Path(f.name)
            try:
                json.dump(dict(key=key,groups=[[asdict(b) for b in group] for group in groups]),f,allow_nan=False)
                f.flush();os.fsync(f.fileno())
            except BaseException:tmp.unlink(missing_ok=True);raise
        os.replace(tmp,path)
        # Exact minute-key data older than two hours is never needed for a new
        # startup. Do not delete in-flight files or lock files.
        for old in root.glob("v1-*.json"):
            try:
                if time.time()-old.stat().st_mtime>7200:old.unlink(missing_ok=True)
            except OSError:pass
        return groups
