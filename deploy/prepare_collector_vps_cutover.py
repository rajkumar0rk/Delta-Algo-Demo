"""Prepare a staged, non-running runtime. No live state or unit activation."""
import json,os,sys,subprocess,platform,sysconfig,tarfile,io,shutil,re,time
from pathlib import Path
os.umask(0o077)
home=Path.home();root=home/"delta-algo-demo"
phase,sha=sys.argv[1:3]
assert re.fullmatch("[a-f0-9]{40}",sha)
stage=home/"delta-migration-stage"/sha
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def ctl(*a):
    return subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,check=True,timeout=30).stdout.strip()
def abi():
    return [platform.machine(),sysconfig.get_config_var("SOABI"),platform.libc_ver()]
def running():
    return sorted(x.split()[0] for x in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines() if x.split())
def source_inventory():
    # Use the same exact release discovery logic as the verified stage.
    script=root/"releases"/"506c8fd98b8242ab281fa17b289d64423e424bcc"/"deploy/stage_collector_vps_migration.py"
    # The stage script itself is sent via stdin, not present in older releases.
    # Derive referenced releases from installed units and overlay symlinks.
    udir=home/".config/systemd/user"
    rels={ (root/"current").resolve().name }
    pat=re.compile(re.escape(str(root/"releases"))+r"/([a-f0-9]{40})(?:/|\b)")
    def reg(x):
        rels.update(pat.findall(str(x)))
    for p in udir.iterdir():
        if not p.name.startswith(("delta-algo-demo","delta-lead-lag-subaccount1-fill-audit")):continue
        for q in (p.rglob("*") if p.is_dir() and not p.is_symlink() else [p]):
            if q.is_symlink():reg(q.resolve())
            elif q.is_file() and q.stat().st_size<=1024*1024:reg(q.read_text(errors="replace"))
    names=running();writers=[]
    for name in names:
        reg(ctl("show",name,"-p","WorkingDirectory","--value"))
        reg(ctl("show",name,"-p","ExecStart","--value"))
        pid=ctl("show",name,"-p","MainPID","--value")
        assert int(pid)>0
        env=dict(x.split("=",1) for x in (Path("/proc")/pid/"environ").read_bytes().decode().split(chr(0)) if "=" in x)
        args=(Path("/proc")/pid/"cmdline").read_bytes().decode().split(chr(0))
        if env.get("TRADING_ENABLED","").lower() in ("true","yes","1") or "--enable-demo-orders" in args:
            assert env.get("MODE","demo")=="demo"
            writers.append(name)
    skip={"state","lane-env","journals","__pycache__",".git",".venv","logs"}
    def links(p):
        for directory,dirs,files in os.walk(p,followlinks=False):
            d=Path(directory)
            for n in dirs+files:
                q=d/n
                if q.is_symlink() and n not in skip:reg(q.resolve())
            dirs[:]=[n for n in dirs if n not in skip and not (d/n).is_symlink()]
    links(root/"shared");visited=set()
    while rels-visited:
        s=sorted(rels-visited)[0];visited.add(s)
        assert (root/"releases"/s).is_dir()
        links(root/"releases"/s)
    venvs=[]
    for s in sorted(rels):
        v=root/"releases"/s/"vps-btc-ema-st/.venv"
        if v.is_dir():venvs.append(str(v.relative_to(home)))
    assert venvs
    return dict(home=str(home),abi=abi(),releases=sorted(rels),running_units=names,venvs=venvs,writers=sorted(writers))
if phase=="inventory":
    print(json.dumps(source_inventory()),flush=True)
elif phase=="prepare":
    assert not root.exists() and (stage/"stage-ready.json").is_file()
    inv=json.loads((stage/"source-inventory.json").read_text())
    assert json.loads((stage/"stage-ready.json").read_text())["stage_ready"]
    assert subprocess.run(["systemctl","is-active","--quiet","btc-market-data.service"]).returncode==0
    print(json.dumps(dict(home=str(home),abi=abi(),releases=inv["releases"],running_units=sorted(inv["running_units"]))),flush=True)
elif phase=="dependencies":
    inv=source_inventory()
    # Source environment has the same absolute install location and ABI.
    # Copy exact installed packages, rather than silently updating dependencies.
    subprocess.run(["tar","--sparse","-C",str(home),"--exclude=__pycache__","--exclude=*.pyc","-cf","-","--",*inv["venvs"]],check=True)
elif phase=="verify":
    assert not root.exists()
    inv=json.loads((stage/"source-inventory.json").read_text())
    release=stage/"delta-algo-demo/releases"/inv["current_release"]/"vps-btc-ema-st"
    v=release/".venv/bin/python"
    assert v.exists()
    checked=0
    for s in inv["releases"]:
        d=stage/"delta-algo-demo/releases"/s/"vps-btc-ema-st"
        if (d/".venv").is_dir():
            p=d/".venv/bin/python"
            subprocess.run([str(p),"-I","-c","import sys,requests,dotenv; assert sys.prefix!=sys.base_prefix"],check=True,capture_output=True,timeout=30)
            checked+=1
    assert checked>0
    # The auth helper uses the staged source module; imports do not run a bot.
    helper=r'''import sys,os,json,io,tarfile,tempfile,subprocess
from pathlib import Path
os.umask(0o077)
stage=Path.home()/"delta-migration-stage"/sys.argv[1]
inv=json.loads((stage/"source-inventory.json").read_text())
release=stage/"delta-algo-demo/releases"/inv["current_release"]/"vps-btc-ema-st"
venv=release/".venv/bin/python"
payload=sys.stdin.buffer.read(65537)
assert len(payload)<=65536
with tempfile.TemporaryDirectory(prefix="auth-check-",dir=stage) as temp:
    d=Path(temp)
    with tarfile.open(fileobj=io.BytesIO(payload),mode="r:") as t:
        assert sorted(m.name for m in t.getmembers())==["account.env","identity.json"]
        for m in t.getmembers():
            assert m.isfile() and 0<m.size<=32768
            p=d/m.name;p.write_bytes(t.extractfile(m).read());p.chmod(0o600)
    code="""import sys,json,time,hmac,hashlib
from pathlib import Path
from dotenv import dotenv_values
import requests
d=Path(sys.argv[1]);i=json.loads((d/"identity.json").read_text())
e=dotenv_values(d/"account.env",interpolate=False)
uid=e["EXPECTED_DELTA_ACCOUNT_ID"];key=e["DELTA_DEMO_API_KEY"];secret=e["DELTA_DEMO_API_SECRET"]
assert len({str(uid),str(i["main_uid"]),str(i["other_uid"])})==3
session=requests.Session()
session.headers.update({"Accept":"application/json","User-Agent":"ema-st-btc-eth-vps/2.0"})
def get(path,auth=True):
    stamp=str(int(time.time()));headers={}
    if auth:headers={"api-key":key,"timestamp":stamp,"signature":hmac.new(secret.encode(),("GET"+stamp+path).encode(),hashlib.sha256).hexdigest()}
    try:r=session.get("https://cdn-ind.testnet.deltaex.org"+path,headers=headers,timeout=(3,12),allow_redirects=False)
    except requests.RequestException as ex:
        print("PROBE_TRANSPORT_FAILURE",type(ex).__name__);raise SystemExit(3)
    try:data=r.json()
    except ValueError:data={}
    if r.status_code!=200 or data.get("success") is not True:
        err=data.get("error",{});c=err.get("code","unknown") if isinstance(err,dict) else "unknown"
        allowed={"ip_not_whitelisted","ip_address_not_whitelisted","invalid_api_key","invalid_signature","signature_expired","unauthorized","forbidden","permission_denied","invalid_timestamp","api_key_not_found","api_key_expired","ip_restricted","rate_limit_exceeded","ip_address_mismatch","ip_not_allowed","invalid_ip_address"}
        print("PROBE_API_REJECTED",json.dumps(dict(http_status=r.status_code,code=c if isinstance(c,str) and c in allowed else "unclassified",endpoint=path.split("?")[0])))
        raise SystemExit(4)
    return data.get("result")
try:
    pref=get("/v2/users/trading_preferences")
    identity=get("/v2/profile")
    if str(identity.get("id"))!=str(uid) or str(pref.get("user_id"))!=str(uid) or identity.get("margin_mode")!="isolated":
        print("PROBE_IDENTITY_OR_MARGIN_MISMATCH");raise SystemExit(5)
    for asset,contract in (("BTC",.001),("ETH",.01)):
        product=get("/v2/products/"+asset+"USD",False)
        assert product["symbol"]==asset+"USD" and float(product["contract_value"])==contract and product["trading_status"]=="operational"
    positions=get("/v2/positions/margined")
    orders=get("/v2/orders?states=open%2Cpending")
    assert isinstance(positions,list) and isinstance(orders,list)
    flat=not any(float(p["size"])!=0 for p in positions) and not orders
    print(json.dumps(dict(authenticated=True,isolated_margin=True,account_match=True,flat_at_probe=flat,orders_submitted=0)))
finally:session.close()
"""
    p=subprocess.run([str(venv),"-I","-c",code,str(d)],capture_output=True,text=True,timeout=100)
    if p.returncode:
        for line in p.stdout.splitlines():
            if line.startswith(("PROBE_API_REJECTED ","PROBE_TRANSPORT_FAILURE ","PROBE_IDENTITY_OR_MARGIN_MISMATCH")):print(line,flush=True)
        print("DESTINATION_AUTH_PROBE_EXIT",p.returncode,flush=True)
        raise SystemExit("DESTINATION_DEMO_AUTH_UNVERIFIED")
    result=json.loads(p.stdout.strip().splitlines()[-1])
    assert result["authenticated"] and result["orders_submitted"]==0
    (stage/"auth-verified.json").write_text(json.dumps(result))
    print("DESTINATION_DEMO_READ_ONLY_AUTH",json.dumps(result),flush=True)
'''
    (stage/"read_only_auth.py").write_text(helper)
    print("STAGED_INTERPRETERS_VERIFIED",json.dumps(dict(venvs=checked,collector_active=subprocess.run(["systemctl","is-active","--quiet","btc-market-data.service"]).returncode==0,free_disk_mib=round(shutil.disk_usage(home).free/2**20,1),target_units_started=False)),flush=True)
elif phase=="auth_payload":
    cred=root/"shared/lane-env"
    def private(p):
        assert p.is_file() and not p.is_symlink() and p.stat().st_uid==os.getuid() and not p.stat().st_mode&0o077
        return p.read_bytes()
    a=private(cred/"multi_btc_a.env")
    other=private(cred/"multi_btc_b.env").decode()
    match=re.search(r"^EXPECTED_DELTA_ACCOUNT_ID\s*=\s*['\"]?([0-9]+)['\"]?\s*$",other,re.M)
    assert match
    main=json.loads(private(root/"shared/lead-lag-subaccount1/ownership.json"))["main_uid"]
    identity=json.dumps(dict(main_uid=main,other_uid=match.group(1))).encode()
    with tarfile.open(fileobj=sys.stdout.buffer,mode="w|") as t:
        for name,content in (("account.env",a),("identity.json",identity)):
            m=tarfile.TarInfo(name);m.size=len(content);m.mode=0o600
            t.addfile(m,io.BytesIO(content))
else:raise SystemExit("unknown_phase")
