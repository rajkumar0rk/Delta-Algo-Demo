"""Dedicated Demo subaccount batch preflight and guarded activation.

Uses the existing per-account futures strategy, account lock and native stop
reconciliation. Public inputs use the shared resilient market-data hub.
Credentials remain in private VPS lane-env files, never in this manifest.
"""
import argparse
import contextlib
import json
import math
import fcntl
import os
from pathlib import Path
import sqlite3
import subprocess
import urllib.request

from dotenv import dotenv_values
from config import Config
from delta import Delta
from multi_account_inventory import PROFILE, registered, validate_lanes

REQUIRED = {
    "MODE":"demo", "MARKET":"futures", "TRADING_ENABLED":"true",
    "FUTURES_PAPER_ENABLED":"false", "FUTURES_STRATEGY_PROFILE":PROFILE,
    "DEDICATED_SUBACCOUNT_CONFIRMED":"true", "SHARED_ACCOUNT_1H_DEMO_ACK":"false",
    "MARGIN_MODE":"isolated", "ISOLATED_MARGIN_CONFIRMED":"true",
    "PRELIQ_STOP_ENABLED":"true", "DELTA_RESILIENT_PUBLIC_FEED":"1",
}

def load_manifest(path):
    obj=json.loads(path.read_text())
    if set(obj)!={"version","main_account_id","accounts"} or obj["version"]!=1:
        raise ValueError("invalid account manifest")
    main=str(obj["main_account_id"])
    if not main.isdigit() or int(main)<=0 or str(int(main))!=main:raise ValueError("invalid manual account id")
    rows=obj["accounts"]
    if not isinstance(rows,list) or len(rows)<2:raise ValueError("at least two dedicated accounts required")
    if any(not isinstance(r,dict) or set(r)!={"id","asset","account_id"} for r in rows):
        raise ValueError("invalid account row")
    lanes=validate_lanes([{"id":r["id"],"asset":r["asset"]} for r in rows])
    ids=[str(r["account_id"]) for r in rows]
    if len(set(ids))!=len(ids) or any(not i.isdigit() or int(i)<=0 or str(int(i))!=i or i==main for i in ids):
        raise ValueError("each bot must have a distinct dedicated subaccount")
    return main,[dict(lane,account_id=account) for lane,account in zip(lanes,ids)]

def unit(row):
    return "delta-algo-demo@"+row["id"]+".service"

def command(*args):
    return subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=30)

@contextlib.contextmanager
def environment(values):
    # No inherited API credentials can accidentally become another bot's key.
    old=dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update({k:v for k,v in old.items() if k in ("HOME","PATH","LANG","TZ")})
        os.environ.update(values)
        yield
    finally:
        os.environ.clear();os.environ.update(old)

def read_config(root,row,main):
    path=root/"shared/lane-env"/(row["id"]+".env")
    if path.is_symlink() or not path.is_file() or path.stat().st_uid!=os.getuid() or path.stat().st_mode&0o077:
        raise ValueError("missing private mode-600 lane environment")
    values=dotenv_values(path,interpolate=False)
    expected=dict(REQUIRED,ASSET=row["asset"],STRATEGY_INSTANCE_ID=row["id"],
                  EXPECTED_DELTA_ACCOUNT_ID=row["account_id"],MAIN_MANUAL_DELTA_ACCOUNT_ID=main,
                  STATE_DIR=str(root/"shared/state/demo"/row["id"]))
    for k,v in expected.items():
        if str(values.get(k,""))!=v:raise ValueError("invalid explicit setting: "+k)
    if not values.get("DELTA_DEMO_API_KEY") or not values.get("DELTA_DEMO_API_SECRET"):
        raise ValueError("missing dedicated Demo credentials")
    if any(v is None for v in values.values()):raise ValueError("incomplete environment")
    for k in ("PORTFOLIO_BUDGET_USD","MARGIN_PER_TRADE_USD","LEVERAGE"):
        if not values.get(k):raise ValueError("explicit sizing required: "+k)
    with environment(values):
        cfg=Config.read(require_keys=True)
    if not cfg.trading or not cfg.dedicated_subaccount_confirmed or cfg.mode!="demo" or cfg.margin_mode!="isolated":
        raise ValueError("not dedicated isolated Demo order configuration")
    if cfg.state_dir.resolve()!=Path(expected["STATE_DIR"]) or cfg.state_dir.is_symlink():
        raise ValueError("journal path mismatch")
    return cfg

def journal_flat(path,account):
    path=path/"bot.sqlite3"
    if not path.exists():return
    if path.is_symlink():raise ValueError("journal may not be a symlink")
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3) as conn:
        keys=("active","pending","exit_pending","paper_position","halted","native_exit_wait","strategy_exchange_account_id")
        data={k:json.loads(v) for k,v in conn.execute("SELECT key,value FROM kv WHERE key IN (?,?,?,?,?,?,?)",keys)}
        if any(data.get(k) for k in keys[:-1]):raise ValueError("journal is not flat or has unresolved state")
        bound=data.get("strategy_exchange_account_id")
        if bound is not None and str(bound)!=account:raise ValueError("journal account mismatch")
        if conn.execute("SELECT COUNT(*) FROM intents WHERE status='submitted_or_unknown'").fetchone()[0]:
            raise ValueError("unresolved order intent")

def flat_position(p):
    if isinstance(p,list):
        return not p or len(p)==1 and flat_position(p[0])
    if not isinstance(p,dict) or "size" not in p:raise ValueError("unknown exchange position")
    x=float(p["size"])
    return math.isfinite(x) and x==0

def verify_account(cfg,row,delta_factory=Delta):
    d=delta_factory(cfg)
    try:
        ident=d.account_identity()
        if str(ident["user_id"])!=row["account_id"] or ident["margin_mode"]!="isolated":
            raise ValueError("authenticated identity/margin mismatch")
        product=d.product(cfg.symbol)
        if product.get("symbol")!=cfg.symbol or product.get("contract_type")!="perpetual_futures":
            raise ValueError("product identity mismatch")
        pid=int(product["id"])
        if not flat_position(d.position(pid)):raise ValueError("exchange position not flat")
        orders=d.open_orders(pid)
        if isinstance(orders,dict):orders=orders.get("result")
        if not isinstance(orders,list) or orders:raise ValueError("open or unknown exchange orders")
    finally:d.session.close()

def preflight(root,rows,main):
    configs=[]
    for row in rows:
        result=command("is-active",unit(row))
        if result.stdout.strip() in ("active","activating","deactivating"):
            raise ValueError("lane already running: "+row["id"])
        cfg=read_config(root,row,main)
        journal_flat(cfg.state_dir,row["account_id"])
        verify_account(cfg,row)
        configs.append(cfg)
        print("SUBACCOUNT_PREFLIGHT_OK",row["id"],row["asset"],flush=True)
    return configs

def register(root,rows):
    path=root/"shared/multi-subaccounts/lanes.json"
    existing=registered(path)
    lanes=validate_lanes(existing+[{"id":r["id"],"asset":r["asset"]} for r in rows if r["id"] not in {x["id"] for x in existing}])
    if any(x["asset"]!=r["asset"] for x in existing for r in rows if x["id"]==r["id"]):
        raise ValueError("registered lane asset differs")
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    tmp=path.with_suffix(".tmp");tmp.write_text(json.dumps({"version":1,"lanes":lanes},sort_keys=True))
    tmp.chmod(0o600);tmp.replace(path)

def check_activation(root,rows):
    # Never silently add unmonitored order-writing bots on a constrained host.
    with urllib.request.urlopen("http://127.0.0.1:8765/api/dashboard",timeout=30) as r:data=json.load(r)
    ids={x["id"] for x in data["lanes"]}
    if not {x["id"] for x in rows}<=ids:raise ValueError("register and reload verified dashboard inventory first")
    available=int(next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines() if x.startswith("MemAvailable:")))
    if available<262144+65536*len(rows) or os.getloadavg()[0]>=os.cpu_count():
        raise ValueError("VPS resource headroom insufficient for additional order writers")
    service=command("cat","delta-algo-demo@.service")
    if service.returncode or "lane-env/%i.env" not in service.stdout:
        raise ValueError("unverified per-lane service template")

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--root",type=Path,default=Path.home()/"delta-algo-demo")
    ap.add_argument("--mode",choices=("preflight","register","activate","status"),default="preflight")
    a=ap.parse_args();root=a.root.resolve()
    os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
    manifest=root/"shared/multi-subaccounts/accounts.json"
    if not manifest.is_file():
        print("SUBACCOUNT_BLOCKED=missing_private_account_manifest",flush=True)
        return 4
    if manifest.is_symlink() or manifest.stat().st_uid!=os.getuid() or manifest.stat().st_mode&0o077:raise ValueError("manifest must be private")
    main,rows=load_manifest(manifest)
    if a.mode=="status":
        for r in rows:print("SUBACCOUNT_STATUS",r["id"],command("is-active",unit(r)).stdout.strip())
        return 0
    lock=open(root/"shared/multi-subaccounts/.batch.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    preflight(root,rows,main)
    if a.mode=="register":register(root,rows)
    if a.mode=="activate":
        check_activation(root,rows)
        # All account identities were verified before the first service starts.
        # The existing bot repeats identity verification and native stop checks.
        # Do not stop a previously started owner if a later start fails.
        for row in rows:
            result=command("start",unit(row))
            if result.returncode:raise RuntimeError("service start failed: "+row["id"])
            print("SUBACCOUNT_STARTED",row["id"],flush=True)
    print("SUBACCOUNT_BATCH",a.mode,len(rows),"demo_only",flush=True)
    return 0
if __name__=="__main__":
    try:raise SystemExit(main())
    except Exception as exc:
        # Never print exceptions containing authenticated API request payloads.
        print("SUBACCOUNT_PREFLIGHT_FAILED",type(exc).__name__,flush=True)
        raise SystemExit(3)
