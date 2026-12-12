"""Reference-only fixture exporter. Run offline against the legacy source; never ship this tool."""
import json, pathlib, runpy, sys, hashlib
root=pathlib.Path(__file__).resolve().parents[1]
binary=pathlib.Path(sys.argv[1]).resolve()
out=pathlib.Path(sys.argv[2])
out.mkdir(parents=True,exist_ok=False)
scripts=[
    ("parity.py","parity"),
    ("execution_parity.py","execution-parity"),
    ("r19_paper_parity.py","r19-paper-parity"),
    ("oi_paper_parity.py","oi-paper-parity"),
    ("lead_paper_parity.py","lead-paper-parity"),
    ("eth_paper_parity.py","eth-paper-parity"),
    ("runtime_contract_parity.py","runtime-contract-parity"),
]
manifest={}
for name,mode in scripts:
    sys.argv=[str(root/name),str(binary)]
    d=runpy.run_path(str(root/name),run_name="__main__")
    if mode=="r19-paper-parity": rows=d["fixtures"]
    elif mode=="lead-paper-parity":
        rows=[(p,d["py"](a,e)) for p,(a,e) in zip(d["payload"],d["cases"])]
    elif mode=="eth-paper-parity": rows=[(c,d["replay"](c)) for c in d["cases"]]
    elif mode=="runtime-contract-parity": rows=list(zip(d["cases"],d["expected"]))
    else: rows=d["cases"]
    p=out/(mode+".jsonl")
    with p.open("x") as f:
        for x,y in rows:
            f.write(json.dumps({"input":x,"expected":y},allow_nan=False,separators=(",",":"))+"\n")
    manifest[mode]={"cases":len(rows),"sha256":hashlib.sha256(p.read_bytes()).hexdigest()}
(out/"manifest.json").write_text(json.dumps(manifest,sort_keys=True)+"\n")
print("REFERENCE_FIXTURES_EXPORTED",sum(x["cases"] for x in manifest.values()))
