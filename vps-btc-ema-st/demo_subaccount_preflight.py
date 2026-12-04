"""Read-only onboarding check for independent Delta DEMO strategy accounts.

Manifest contains no credentials. Key files must be local, owner-only, and
each new account must be flat. Nothing creates services, places orders, changes
leverage, or alters existing bot journals.
"""
import argparse,json,os,re,stat
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from delta import Delta
DEMO_URL="https://cdn-ind.testnet.deltaex.org"
PROFILES={"legacy_15m","ema20_st_1h_100_50"}
def account_id(x):
    s=str(x)
    if not s.isdigit() or int(s)<=0:raise ValueError("invalid account id")
    return str(int(s))
def validate_manifest(doc):
    if not isinstance(doc,dict) or set(doc)!={"mode","main_account_id","writers"} or doc["mode"]!="demo":
        raise ValueError("demo-only manifest required")
    main=account_id(doc["main_account_id"]);rows=doc["writers"]
    if not isinstance(rows,list) or not rows:raise ValueError("writers required")
    unique={k:set() for k in ("instance","account_id","state_dir","credentials_file")}
    out=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)!=set(unique)|{"asset","profile"}:raise ValueError("invalid writer fields")
        x=dict(row);x["account_id"]=account_id(x["account_id"])
        if not isinstance(x["instance"],str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,30}",x["instance"]) or x["instance"]=="default":raise ValueError("invalid instance")
        if x["account_id"]==main:raise ValueError("main account cannot be a writer")
        if x["asset"] not in ("BTC","ETH") or x["profile"] not in PROFILES:raise ValueError("unsupported strategy")
        for key in ("state_dir","credentials_file"):
            p=Path(x[key]).expanduser()
            if not p.is_absolute():raise ValueError("absolute local path required")
            x[key]=str(p.resolve())
        for k,values in unique.items():
            if x[k] in values:raise ValueError("duplicate "+k)
            values.add(x[k])
        out.append(x)
    return main,out
def read_credentials(path):
    p=Path(path);st=p.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)&0o077:
        raise ValueError("credential file must be owned by current user and mode 0600 or stricter")
    values=dotenv_values(p,interpolate=False)
    if set(values)!={"DELTA_DEMO_API_KEY","DELTA_DEMO_API_SECRET"} or not all(isinstance(v,str) and v.strip() for v in values.values()):
        raise ValueError("credential file must contain only demo API key and secret")
    return values["DELTA_DEMO_API_KEY"],values["DELTA_DEMO_API_SECRET"]
def verify_writer(row,main,factory=Delta,credentials=read_credentials):
    key,secret=credentials(row["credentials_file"])
    api=factory(SimpleNamespace(base_url=DEMO_URL,key=key,secret=secret))
    try:
        actual=api.account_identity()
        if account_id(actual["user_id"])!=row["account_id"] or account_id(actual["user_id"])==main:
            raise ValueError("authenticated account mismatch")
        if actual["margin_mode"]!="isolated":raise ValueError("isolated margin required")
        positions=api.account_positions();orders=api.account_open_orders()
        if not isinstance(positions,list) or not isinstance(orders,list):raise ValueError("unverified account state")
        if any(float(p["size"])!=0 for p in positions) or orders:raise ValueError("new dedicated account must be flat with no open orders")
        # Do not adopt an existing strategy journal in onboarding.
        if (Path(row["state_dir"])/"bot.sqlite3").exists():raise ValueError("existing journal requires separate reconciliation")
        return dict(instance=row["instance"],asset=row["asset"],profile=row["profile"],identity_verified=True,flat=True,order_writes_enabled=False)
    finally:
        api.session.close()
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("manifest",type=Path);a=p.parse_args()
    main_id,rows=validate_manifest(json.loads(a.manifest.read_text()))
    results=[]
    for row in rows:
        try:results.append(verify_writer(row,main_id))
        except Exception as exc:
            # Never log credentials, API responses, account IDs or sensitive paths.
            print(json.dumps(dict(instance=row["instance"],status="failed",category=type(exc).__name__,order_writes_enabled=False)),flush=True)
            raise SystemExit(2)
    print(json.dumps(dict(mode="demo",ready=results,order_writes_enabled=False),indent=2))
if __name__=="__main__":main()
