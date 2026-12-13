"""Read-only service source identification; never output command lines, env or raw source."""
import subprocess, json, pathlib, re, hashlib, ast, os
def cmd(args):
    try:
        r=subprocess.run(args,capture_output=True,text=True,timeout=10)
        return r.stdout.strip() if r.returncode==0 else ""
    except Exception:return ""
for name in ("btc-delta-compaction-report.service","delta-algo-demo@ETH_options_1h.service","delta-algo-demo@BTC_options_1h.service"):
    for scope in ([],["--user"]):
        s=cmd(["systemctl",*scope,"show",name,"-p","LoadState","-p","ActiveState","-p","MainPID","-p","UnitFileState","-p","ExecStart","-p","WorkingDirectory"])
        fields=dict(x.split("=",1) for x in s.splitlines() if "=" in x)
        if fields.get("LoadState") not in ("loaded","masked"):continue
        out={k:fields.get(k) for k in ("LoadState","ActiveState","UnitFileState","MainPID")}
        paths=re.findall(r'(?<![A-Za-z0-9])(?:/[A-Za-z0-9_.-]+)+\.py\b',fields.get("ExecStart",""))
        # Some units call a shell wrapper. Report only basename and hash,
        # never shell arguments, environment, private records or source.
        wrappers=re.findall(r'(?<![A-Za-z0-9])(?:/[A-Za-z0-9_.-]+)+\.sh\b',fields.get("ExecStart",""))
        found=[]
        for p in dict.fromkeys(paths+wrappers):
            f=pathlib.Path(p)
            try:
                if not f.is_file() or f.stat().st_size>2_000_000:continue
                raw=f.read_bytes()
                info={"file":f.name,"sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw)}
                if f.suffix==".py":
                    tree=ast.parse(raw)
                    info["functions"]=[n.name for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))]
                found.append(info)
            except (OSError,SyntaxError):continue
        print("SUPPORT_SOURCE_INVENTORY",json.dumps({"unit":name,"scope":"user" if scope else "system","state":out,"sources":found},sort_keys=True),flush=True)
print("READ_ONLY_INVENTORY_COMPLETE",flush=True)
