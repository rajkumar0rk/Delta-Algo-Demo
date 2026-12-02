"""Guarded lead-lag transport-only rollout. Preserve original journals, dependencies and rules."""
import os,sys,time,json,sqlite3,subprocess,shutil,urllib.request,fcntl
from pathlib import Path
root=Path.home()/"delta-algo-demo";sha=sys.argv[1];assert len(sha)==40 and all(c in "0123456789abcdef" for c in sha)
src=root/"releases"/sha/"vps-btc-ema-st";units=Path.home()/".config/systemd/user"
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
lock=open(root/"shared/.lead-continuity.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
def ctl(*args,check=True):
    r=subprocess.run(["systemctl","--user",*args],capture_output=True,text=True,timeout=40)
    if check and r.returncode:raise RuntimeError("systemctl "+args[0]+" "+r.stderr[:150])
    return r.stdout.strip()
def running():
    return {u:ctl("show",u,"-p","MainPID","--value") for u in (x.split()[0] for x in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines())}
def flat(path):
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
        rows=db.execute("SELECT state FROM lanes").fetchall()
        return len(rows)==2 and all(not json.loads(r[0]).get("position") for r in rows)
before=running();done=[];deferred=[];errors=[];changed=set()
base=root/"shared/state/demo"
for asset,port,db in (("btc",8774,root/"shared/lead-lag/state/lead_lag.sqlite3"),("eth",8775,base/"eth-lead-lag/lead_lag.sqlite3"),("xaut",8779,base/"xaut-lead-lag/lead_lag.sqlite3")):
    unit="delta-algo-demo-"+asset+"-lead-lag.service"
    try:
        if unit not in before or not flat(db):deferred.append((asset,"inactive or open position"));continue
        old=Path(ctl("show",unit,"-p","WorkingDirectory","--value"));assert old.is_dir() and old.is_relative_to(root)
        pid=before[unit];args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().rstrip(chr(0)).split(chr(0))
        assert len(args)>=2 and args[1].endswith(".py") and all(a and not any(c.isspace() or c in '"\\;%$' for c in a) for a in args)
        original_path=next((x.split("=",1)[1] for x in Path("/proc/"+pid+"/environ").read_bytes().decode().split(chr(0)) if x.startswith("PYTHONPATH=")),"")
        runner=Path(args[1]).name;expected=("lead_lag_service.py" if asset=="btc" else asset+"_lead_lag_service.py")
        assert runner==expected
        # Patch exact pinned runtime source, not a different repository revision.
        text=(old/runner).read_text()
        replacements=[
            ('    def reset_delta(self):\n        self.market.quote=None;self.market.mark=None;self.market.mark_at=0.;self.dclose=None\n        self.minutes.reset();self.order=TradeReorder();self.last_trade_at=0.',
             '    def reset_trade_continuity(self):\n        self.dclose=None;self.latest_pair=None;self.minutes.reset();self.order=TradeReorder();self.last_trade_at=0.\n    def reset_delta(self):\n        self.market.quote=None;self.market.mark=None;self.market.mark_at=0.\n        self.reset_trade_continuity()'),
            ('if result in ("late","overflow"):raise RuntimeError("trade continuity lost")','if result in ("late","overflow"):\n                                    self.reset_trade_continuity();self.errors["delta_trade_continuity"]=result\n                                    continue'),
            ('if result=="accepted":self.last_trade_at=now','if result=="accepted":\n                                    self.last_trade_at=now;self.errors.pop("delta_trade_continuity",None)'),
            ('if self.last_trade_at and now-self.last_trade_at>10:self.reset_delta()','if self.last_trade_at and now-self.last_trade_at>10:\n                self.reset_trade_continuity();self.errors["delta_trade_continuity"]="trade_silence"')
        ]
        if "def reset_trade_continuity(self):" in text:
            done.append(asset);print("LEAD_CONTINUITY_ALREADY_INSTALLED",asset,flush=True);continue
        if not all(text.count(a)==1 for a,b in replacements):deferred.append((asset,"pinned source differs; review required"));continue
        for a,b in replacements:text=text.replace(a,b)
        compile(text,runner,"exec")
        stage=root/"shared/lead-continuity/releases"/sha/asset;stage.mkdir(parents=True,exist_ok=True,mode=0o700)
        for p in old.iterdir():
            if p.is_file() and p.suffix==".py":shutil.copy2(p,stage/p.name)
            elif p.is_dir() and not p.name.startswith(".") and p.name not in ("state","lane-env","__pycache__") and not (stage/p.name).exists():(stage/p.name).symlink_to(p.resolve(),target_is_directory=True)
        (stage/runner).write_text(text);args[1]=str(stage/runner)
        env=dict(os.environ,MODE="demo",TRADING_ENABLED="false",PYTHONPATH=":".join(x for x in (str(stage),str(old),original_path) if x))
        probe=subprocess.run([args[0],"-c","import aiohttp"],cwd=stage,env=env,capture_output=True,text=True,timeout=30)
        if probe.returncode:
            subprocess.run([args[0],"-m","pip","install","--disable-pip-version-check","--target",str(stage/"deps"),"aiohttp>=3.9,<4"],check=True,timeout=120)
            env["PYTHONPATH"]=str(stage/"deps")+":"+env["PYTHONPATH"]
        subprocess.run([args[0],"-c","import "+runner[:-3]],cwd=stage,env=env,check=True,timeout=30)
        if not flat(db):deferred.append((asset,"new position during preflight"));continue
        drop=units/(unit+".d")/"zzzzzz-trade-continuity.conf";assert not drop.exists();drop.parent.mkdir(parents=True,exist_ok=True)
        drop.write_text("[Service]\nWorkingDirectory="+str(stage)+"\nEnvironment=PYTHONPATH="+env["PYTHONPATH"]+"\nExecStart=\nExecStart="+" ".join(args)+"\n")
        try:
            ctl("daemon-reload")
            if not flat(db):drop.unlink();ctl("daemon-reload");deferred.append((asset,"position opened before restart"));continue
            changed.add(unit);ctl("restart",unit)
            for _ in range(60):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health",timeout=15) as r:h=json.load(r)
                    assert h["paper_only"] and not h["trading_enabled"] and h["connected"]["delta"] and h["market"]["quote_age_s"]<=2 and h["loop_age_s"]<=2
                    assert h["connected"]["binance_book"] and h["connected"]["binance_kline"] and h["connected"]["delta_funding"]
                    break
                except Exception:time.sleep(2)
            else:raise RuntimeError("lead-lag health verification failed")
            done.append(asset);print("LEAD_CONTINUITY_VERIFIED",asset,h["connected"],flush=True)
        except Exception:
            if flat(db):drop.unlink(missing_ok=True);ctl("daemon-reload");ctl("restart",unit)
            else:print("LEAD_CONTINUITY_OPEN_POSITION_REVIEW",asset,flush=True)
            raise
    except Exception as ex:errors.append(asset);print("LEAD_CONTINUITY_ERROR",asset,type(ex).__name__,str(ex)[:150],flush=True)
after=running();unexpected={u:(pid,after.get(u)) for u,pid in before.items() if u not in changed and after.get(u)!=pid}
print("LEAD_CONTINUITY_RESULT",json.dumps(dict(done=done,deferred=deferred,errors=errors,unexpected_pid_changes=unexpected)),flush=True)
if errors or unexpected:sys.exit(3)
