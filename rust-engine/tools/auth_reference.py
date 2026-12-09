"""One read-only control request; no raw exchange bodies or credentials in logs."""
import os,sys,time,json,hmac,hashlib
from pathlib import Path
import requests
from dotenv import dotenv_values
p=Path.home()/"delta-algo-demo/shared/lane-env/multi_btc_a.env"
s=p.lstat()
assert not p.is_symlink() and p.is_file() and s.st_uid==os.getuid() and not s.st_mode&0o077
e=dotenv_values(p,interpolate=False)
path="/v2/users/trading_preferences"
stamp=str(int(time.time()))
sig=hmac.new(e["DELTA_DEMO_API_SECRET"].encode(),("GET"+stamp+path).encode(),hashlib.sha256).hexdigest()
try:
    with requests.Session() as session:
        r=session.get("https://cdn-ind.testnet.deltaex.org"+path,headers={"api-key":e["DELTA_DEMO_API_KEY"],"timestamp":stamp,"signature":sig,"Accept":"application/json"},timeout=(3,12),allow_redirects=False)
        status=r.status_code
        try:d=r.json()
        except ValueError:d={}
        if not isinstance(d,dict):d={}
        text=str(d.get("error","")).lower()
        if status==200 and d.get("success") is True and isinstance(d.get("result"),dict) and str(d["result"].get("user_id"))==str(e["EXPECTED_DELTA_ACCOUNT_ID"]):reason="authenticated"
        elif "ip" in text and any(x in text for x in ("white","allow","restrict","mismatch","not authorized","not permitted","invalid_ip")):reason="ip_restriction"
        elif "signature" in text:reason="signature_rejected"
        elif "timestamp" in text:reason="timestamp_rejected"
        elif "api_key" in text or "api key" in text:reason="api_key_rejected"
        elif "permission" in text:reason="permission_denied"
        elif status==403 and "json" not in r.headers.get("Content-Type",""):reason="non_json_forbidden"
        else:reason="unclassified"
        print("PYTHON_AUTH_REFERENCE",json.dumps(dict(endpoint=path,http_status=status,reason=reason,orders_enabled=False)),flush=True)
except requests.RequestException as ex:
    print("PYTHON_AUTH_REFERENCE",json.dumps(dict(endpoint=path,reason=type(ex).__name__,orders_enabled=False)),flush=True)
    sys.exit(1)
# Respect access denial. Do not attempt another client when the reference is denied.
sys.exit(0 if reason=="authenticated" else 1)
