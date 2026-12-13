"""Offline runtime contracts against actual Python reference functions.
No network, VPS, credentials, paper/real orders or live account data.
"""
import copy, hashlib, hmac, json, random, sqlite3, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"vps-btc-ema-st"))
import lead_lag_demo_orders as auth
import lead_lag_auto_recovery as recovery
import lead_lag_fill_audit as audit

cases=[];expected=[];counts={}
def add(kind,v,result):
    cases.append(dict(kind=kind,**v));expected.append(result);counts[kind]=counts.get(kind,0)+1
rng=random.Random(611)
# Match real Python verify_account, with synthetic profile and preferences.
for n in range(240):
    uid=str(42+n);other=str(400+n);main=str(1000+n)
    pref={"user_id":int(uid)};profile={"id":uid,"margin_mode":"isolated"}
    scenario=n%6
    if scenario==1:other=uid
    elif scenario==2:main=uid
    elif scenario==3:profile["margin_mode"]="portfolio"
    elif scenario==4:profile["id"]=other
    elif scenario==5:pref["user_id"]=int(other)
    class Api:
        def account_identity(self):
            if str(pref["user_id"])!=str(profile["id"]):raise ValueError("profile mismatch")
            return dict(user_id=str(profile["id"]),margin_mode=profile["margin_mode"])
    try:auth.verify_account(Api(),uid,main,other);ok=True
    except (ValueError,auth.SafetyError):ok=False
    add("auth",dict(expected=uid,main=main,other=other,preferences=pref,profile=profile),ok)
# Independently compute signed byte sequence with Python's HMAC.
for k in range(250):
    method=["GET","POST","PUT","DELETE"][k%4];ts=1796860800+k
    path="/v2/fills" if method=="GET" else "/v2/orders"
    query="?product_ids=7&after=a%2Bb%3D" if method=="GET" else ""
    body="" if method=="GET" else json.dumps(dict(size=k%5+1,reduce_only=k%2==0),separators=(",",":"))
    secret=f"synthetic_fixture_{k}"
    add("sign",dict(secret=secret,method=method,timestamp=ts,path=path,query=query,body=body),hmac.new(secret.encode(),(method+str(ts)+path+query+body).encode(),hashlib.sha256).hexdigest())
class FillApi:
    def __init__(self,rows):self.rows=rows
    def fills_page(self,pid,start,cursor):return {"result":self.rows,"meta":{"after":None}}
# Compare the audit's normalized Python record, including GST inputs
# and microsecond timestamps (but not any private identifiers).
for k in range(240):
    f=dict(id=f"f{k}",order_id=100+k,product_id=7,side=["buy","sell"][k%2],size=str(k%5+1),price=str(1000+k/10),commission=str(k/10000),created_at=f"2026-12-10T00:00:{k%60:02d}.{k%1000:03d}Z",fill_type=["normal","liquidation","adl","settlement"][k%4])
    if k%4==1:f["meta_data"]={"liquidation_fee_in_settling_asset":"0.02"}
    ref=audit.fetch_fills(FillApi([f]),7,0)[0]
    add("fill",dict(fill=f),ref)

# Run the actual Python closed_pair_evidence on SQLite and a synthetic GET-only
# adapter. The authenticated historical-entry lookup is replaced by the exact
# terminal fixture ID, while the real Python pairing/sequence algorithm runs.
old_entry=recovery.historical_entry;old_fills=recovery.fetch_fills
try:
    for k in range(360):
        d=1 if k%2==0 else -1;qty=k%5+1;side="buy" if d>0 else "sell";close_side="sell" if d>0 else "buy"
        ec=f"llb-{k*2+1:024x}";cc=f"llb-{k*2+2:024x}"
        t=1796860800.
        ep=dict(product_id=7,size=5,side=side,order_type="limit_order",reduce_only=False,client_order_id=ec,time_in_force="ioc",limit_price="80010",bracket_stop_loss_price="73500",bracket_stop_trigger_method="mark_price")
        cp=dict(product_id=7,size=qty,side=close_side,order_type="market_order",reduce_only=True,client_order_id=cc)
        e=dict(cid=ec,action="OPEN_LONG" if d>0 else "OPEN_SHORT",payload=ep,status="reconciled",at=t)
        c=dict(cid=cc,action="CLOSE_LONG" if d>0 else "CLOSE_SHORT",payload=cp,status="reconciled",at=t+5)
        eo=dict(id=99,product_id=7,size=5,unfilled_size=5-qty,side=side,reduce_only=False,client_order_id=ec,state="closed")
        co=dict(id=100,product_id=7,size=qty,unfilled_size=0,side=close_side,reduce_only=True,client_order_id=cc,state="closed")
        def f(fid,oid,sd,at,sz):
            return dict(id=fid,order_id=oid,product_id=7,side=sd,size=sz,price="80001",commission="0.1",fill_type="normal",created_at=at)
        rows=[f("a",99,side,"2026-12-10T00:00:01Z",qty),f("b",100,close_side,"2026-12-10T00:00:06Z",qty)]
        scenario=k%6
        if scenario==1:rows.pop()
        elif scenario==2:rows[1]["order_id"]=101
        elif scenario==3:rows[1]["fill_type"]="liquidation"
        elif scenario==4:rows[1]["side"]=side
        elif scenario==5:rows[1]["size"]=qty+1
        normalized=audit.fetch_fills(FillApi(rows),7,t)
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE intents(cid TEXT,action TEXT,payload TEXT,status TEXT,created REAL)")
        for v in (e,c):db.execute("INSERT INTO intents VALUES(?,?,?,?,?)",(v["cid"],v["action"],json.dumps(v["payload"]),v["status"],v["at"]))
        recovery.historical_entry=lambda api,pid,active,*args,**kw:str(eo["id"] if active["entry_cid"]==ec else co["id"])
        recovery.fetch_fills=lambda *args:normalized
        try:ref=recovery.closed_pair_evidence(SimpleNamespace(conf=SimpleNamespace(base_url=auth.DEMO)),7,db,"BTC",None)
        except (auth.SafetyError,ValueError):ref=None
        finally:db.close()
        add("pair",dict(pid=7,entry=e,close=c,entry_order=eo,close_order=co,rows=rows),ref)
finally:
    recovery.historical_entry=old_entry;recovery.fetch_fills=old_fills

out=subprocess.run([sys.argv[1],"runtime-contract-parity"],input="".join(json.dumps(v)+"\n" for v in cases),text=True,capture_output=True,check=True)
results=[json.loads(v) for v in out.stdout.splitlines()]
assert len(results)==len(expected),(len(results),len(expected))
for i,(a,b) in enumerate(zip(results,expected)):
    assert a==b,(i,cases[i]["kind"],a,b)
print("PYTHON_RUST_RUNTIME_CONTRACT_PARITY_PASSED",len(cases),counts)
