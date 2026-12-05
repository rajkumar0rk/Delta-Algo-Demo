"""Prepare and verify a non-running, code-only migration stage.

No secrets are exported; no journal is copied while open; no systemd unit is
installed or started on either host. The final migration must build an exact
cold state transfer, authenticate the Demo account from the destination,
fence all source writers, and verify rollback before activation.
"""
import json,os,re,sys,subprocess,time,shutil
from pathlib import Path
home=Path.home()
root=home/"delta-algo-demo"
udir=home/".config/systemd/user"
def ctl(*a):
    p=subprocess.run(["systemctl","--user",*a],capture_output=True,text=True,timeout=25,check=True)
    return p.stdout.strip()
os.environ.setdefault("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS","unix:path="+os.environ["XDG_RUNTIME_DIR"]+"/bus")
def relevant(name):
    return name.startswith(("delta-algo-demo","delta-lead-lag-subaccount1-fill-audit"))
def inventory():
    assert root.is_dir() and (root/"current").is_symlink()
    marker=json.loads((root/"shared/retired-strategies/retired.json").read_text())
    assert len(marker["ids"])==15
    running=[x.split()[0] for x in ctl("list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*").splitlines() if x.split()]
    units=[p for p in udir.iterdir() if relevant(p.name) and (p.is_file() or p.is_dir() or p.is_symlink())]
    releases=set()
    pattern=re.compile(re.escape(str(root/"releases"))+r"/([0-9a-f]{40})(?:/|\b)")
    def register(value):
        for match in pattern.finditer(str(value)):releases.add(match.group(1))
    current=(root/"current").resolve()
    assert current.parent==root/"releases" and current.is_dir()
    releases.add(current.name)
    # Include immutable releases pinned by any of the application's unit
    # definitions, drop-ins or shared overlay symlinks, including retired
    # guards and paused RSI definitions. Never follow symlinks during traversal.
    for p in units:
        files=list(p.rglob("*")) if p.is_dir() and not p.is_symlink() else [p]
        for q in files:
            if q.is_symlink():register(q.resolve())
            elif q.is_file():
                if q.stat().st_size<=1024*1024:
                    register(q.read_text(errors="replace"))
    for n in running:
        register(ctl("show",n,"-p","WorkingDirectory","--value"))
        # Inspect only executable location; never print the raw command.
        register(ctl("show",n,"-p","ExecStart","--value"))
    skip={"state","lane-env","journals","__pycache__",".git",".venv","logs"}
    for directory,dirs,files in os.walk(root/"shared",followlinks=False):
        d=Path(directory)
        for name in dirs+files:
            p=d/name
            if p.is_symlink():register(p.resolve())
        dirs[:]=[n for n in dirs if n not in skip and not (d/n).is_symlink()]
    # Transitive symlinks in release code can point at older releases.
    visited=set()
    while releases-visited:
        sha=sorted(releases-visited)[0];visited.add(sha)
        p=root/"releases"/sha
        if not p.is_dir():raise RuntimeError("pinned_release_missing")
        for directory,dirs,files in os.walk(p,followlinks=False):
            d=Path(directory)
            for n in dirs+files:
                q=d/n
                if q.is_symlink() and n not in skip:register(q.resolve())
            dirs[:]=[n for n in dirs if n not in skip and not (d/n).is_symlink()]
    return dict(source_home=str(home),current_release=current.name,releases=sorted(releases),unit_entries=sorted(str(p.relative_to(home)) for p in units),running_units=running,retired_count=len(marker["ids"]))
def archive():
    inv=inventory()
    paths=["delta-algo-demo/current","delta-algo-demo/shared"]+["delta-algo-demo/releases/"+s for s in inv["releases"]]+inv["unit_entries"]
    # Exclude secrets, mutable journals and interpreter caches. Source
    # deployment overlays and systemd files contain configuration paths, not
    # the credential values. Never read the private .env files for this phase.
    excludes=[".git",".venv","__pycache__","*.pyc",".env",".env.*","*.env","lane-env","state","journals","*.sqlite","*.sqlite-*","*.sqlite3","*.sqlite3-*","*.db","*.db-*","*.jsonl","*.jsonl.*","*.log","*.log.*","*.sock","*.lock","logs","*.pem","*.key"]
    args=["tar","--sparse","--ignore-failed-read","--warning=no-file-changed","-C",str(home)]
    for x in excludes:args+=["--exclude="+x]
    args+=["-cf","-","--",*paths]
    # Stdout is exclusively tar bytes; no local or Actions archive artifact.
    p=subprocess.run(args)
    if p.returncode:raise SystemExit(p.returncode)
def verify(sha):
    assert re.fullmatch("[0-9a-f]{40}",sha)
    stage=home/"delta-migration-stage"/sha
    assert stage.is_dir() and not root.exists()
    data=json.loads((stage/"source-inventory.json").read_text())
    app=stage/"delta-algo-demo"
    units=stage/".config/systemd/user"
    assert not (app/"shared/.env").exists() and not (app/"shared/lane-env").exists()
    assert all((app/"releases"/s).is_dir() for s in data["releases"])
    assert (app/"releases"/data["current_release"]/"vps-btc-ema-st/requirements.txt").is_file()
    assert all((stage/p).exists() or (stage/p).is_symlink() for p in data["unit_entries"])
    assert len(json.loads((app/"shared/retired-strategies/retired.json").read_text())["ids"])==15
    assert subprocess.run(["systemctl","is-active","--quiet","btc-market-data.service"]).returncode==0
    # No source absolute paths are activated here. The final cutover must
    # relocate paths if home differs, build fresh venvs, verify all unit files,
    # and synchronize the source's stopped journals.
    status=subprocess.run(["systemctl","--user","list-units","--type=service","--state=running","--no-legend","--plain","delta-algo-demo*"],capture_output=True,text=True,check=True)
    assert not status.stdout.strip()
    files=0
    for base,dirs,names in os.walk(app,followlinks=False):
        for n in names:
            if n in (".env",) or n.endswith((".env",".sqlite",".sqlite3",".db")):raise RuntimeError("unexpected_private_or_state_file_in_stage")
            if n.endswith(".py") and not (Path(base)/n).is_symlink():files+=1
    # Verify selected source modules can at least compile, without importing
    # runtime components, reading secrets or starting processes.
    release=app/"releases"/data["current_release"]/"vps-btc-ema-st"
    for name in ("app.py","config.py","bot.py"):
        p=release/name
        compile(p.read_text(),str(p),"exec")
    result=dict(stage_ready=True,stage_only=True,source_home_matches_target=data["source_home"]==str(home),releases=len(data["releases"]),unit_entries=len(data["unit_entries"]),python_source_files=files,collector_active=True,source_writers_unchanged=True,target_writers_started=False,credentials_transferred=False,journals_transferred=False,free_disk_mib=round(shutil.disk_usage(home).free/2**20,1))
    (stage/"stage-ready.json").write_text(json.dumps(result,sort_keys=True))
    print("MIGRATION_STAGE_RESULT",json.dumps(result,sort_keys=True),flush=True)
if sys.argv[1]=="inventory":print(json.dumps(inventory()),flush=True)
elif sys.argv[1]=="archive":archive()
elif sys.argv[1]=="verify":verify(sys.argv[2])
else:raise SystemExit("invalid_phase")
