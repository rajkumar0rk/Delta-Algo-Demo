"""Reference-only fixture exporter. Offline synthetic data, never a runtime dependency."""
import json, pathlib, runpy, subprocess, sys, hashlib
root=pathlib.Path(__file__).resolve().parents[1]
scripts={
    "parity":"parity.py",
    "execution-parity":"execution_parity.py",
    "r19-paper-parity":"r19_paper_parity.py",
    "oi-paper-parity":"oi_paper_parity.py",
    "lead-paper-parity":"lead_paper_parity.py",
    "eth-paper-parity":"eth_paper_parity.py",
    "runtime-contract-parity":"runtime_contract_parity.py",
}
def export_one(binary,out,mode):
    script=root/scripts[mode]
    sys.argv=[str(script),str(binary)]
    d=runpy.run_path(str(script),run_name="__main__")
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
    (out/(mode+".meta")).write_text(json.dumps({"cases":len(rows),"sha256":hashlib.sha256(p.read_bytes()).hexdigest()}))
def main():
    binary=pathlib.Path(sys.argv[1]).resolve();out=pathlib.Path(sys.argv[2]).resolve()
    if len(sys.argv)==4:
        export_one(binary,out,sys.argv[3]);return
    out.mkdir(parents=True,exist_ok=False)
    manifest={}
    for mode in scripts:
        # Separate interpreter per source script to prevent module/path contamination.
        subprocess.run([sys.executable,__file__,str(binary),str(out),mode],check=True)
        meta=out/(mode+".meta");manifest[mode]=json.loads(meta.read_text());meta.unlink()
    (out/"manifest.json").write_text(json.dumps(manifest,sort_keys=True)+"\n")
    print("REFERENCE_FIXTURES_EXPORTED",sum(x["cases"] for x in manifest.values()))
if __name__=="__main__":main()
