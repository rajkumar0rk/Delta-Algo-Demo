"""Compile embedded Python heredocs in shell deployments, without executing them."""
import pathlib,re,sys
for name in sys.argv[1:]:
    lines=pathlib.Path(name).read_text().splitlines()
    i=0;count=0
    while i<len(lines):
        if re.search(r"<<'PY'\s*$",lines[i]):
            start=i+1;i=start
            while i<len(lines) and lines[i]!="PY":i+=1
            if i==len(lines):raise SystemExit(f"{name}:{start}: missing heredoc terminator")
            compile("\n".join(lines[start:i])+"\n",f"{name}:{start+1}","exec")
            count+=1
        i+=1
    if not count:raise SystemExit(f"{name}: no embedded Python blocks found")
    print(f"EMBEDDED_PYTHON_COMPILED {name} blocks={count}")
