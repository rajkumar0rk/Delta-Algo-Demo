"""Non-secret registration schema for dedicated multi-account demo lanes."""
import json
import re
from pathlib import Path

INSTANCE = re.compile(r"multi_[a-z][a-z0-9_]{0,24}")
PROFILE = "ema20_st_1h_100_50"

def validate_lanes(rows):
    if not isinstance(rows,list):raise ValueError("lanes must be a list")
    seen=set();out=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)!={"id","asset"}:raise ValueError("invalid lane registration")
        i,a=row["id"],row["asset"]
        if not isinstance(i,str) or not INSTANCE.fullmatch(i) or a not in ("BTC","ETH") or i in seen:
            raise ValueError("invalid or duplicate subaccount lane")
        seen.add(i);out.append({"id":i,"asset":a})
    return out

def registered(path):
    path=Path(path)
    if not path.exists():return []
    obj=json.loads(path.read_text())
    if set(obj)!={"version","lanes"} or obj["version"]!=1:raise ValueError("invalid registration version")
    return validate_lanes(obj["lanes"])
