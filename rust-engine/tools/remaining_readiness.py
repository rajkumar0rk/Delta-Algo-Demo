"""Read-only migration readiness. No order writes, no restarts, no DB edits."""
import json, sqlite3, time, urllib.request, urllib.error, math
from pathlib import Path
root=Path.home()/"delta-algo-demo"
state=root/"shared"
def emit(tag,**kw):print(tag,json.dumps(kw,allow_nan=False),flush=True)
def read(p):return json.loads(p.read_text())
def db(p):return sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
def age(x):return round(time.time()-x,2) if isinstance(x,(int,float)) and math.isfinite(x) else None
def http(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health",timeout=4) as r:return json.load(r)
def finite(x):return x if isinstance(x,(int,float)) and math.isfinite(x) else None
def safe(x):return x if isinstance(x,str) and len(x)<=120 and all(c.isalnum() or c in "_:-." for c in x) else None
for lane in ("BTC-OI-RETEST-R8-FROZEN","XAUT-OI-EXPANSION-R6-FROZEN","XAUT-FLOW-REVERSAL-R19-FROZEN"):
    try:
        with db(state/"state/demo"/lane/"version_c.sqlite3") as c:
            s=json.loads(c.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
            h=json.loads(c.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
            p=s.get("position")
            emit("PAPER_READINESS",lane=lane,position_open=bool(p),pending=bool(s.get("pending")),pending_entry=bool(s.get("pending_entry")),pending_exit=bool(s.get("pending_exit")),entry_age_s=age(p.get("entry_at")) if isinstance(p,dict) else None,heartbeat_age_s=age(h.get("now")),runtime=h.get("runtime","python"),book_verified=h.get("book_verified"),trades=c.execute("SELECT count(*) FROM events WHERE kind IN ('exit','close')").fetchone()[0])
    except Exception as e:emit("PAPER_READINESS_ERROR",lane=lane,category=type(e).__name__)
for lane in ("ETH_futures_paper15m","ETH_futures_paper15m_3atr_2r","ETH_futures_paper15m_3atr_protect"):
    try:
        with db(state/"state/demo"/lane/"bot.sqlite3") as c:
            def kv(k):
                row=c.execute("SELECT value FROM kv WHERE key=?",(k,)).fetchone()
                return json.loads(row[0]) if row else None
            p=kv("paper_position");h=kv("heartbeat") or {}
            emit("PAPER_READINESS",lane=lane,position_open=bool(p),pending_exit=bool(p.get("pending_exit")) if isinstance(p,dict) else False,entry_age_s=age(p.get("entry_time")) if isinstance(p,dict) else None,heartbeat_age_s=age(h.get("now")),runtime=h.get("runtime","python"),market_data_status=safe(h.get("market_data_status")),trades=c.execute("SELECT count(*) FROM paper_trades").fetchone()[0])
    except Exception as e:emit("PAPER_READINESS_ERROR",lane=lane,category=type(e).__name__)
for a,port,threshold in (("BTC",8774,100.),("ETH",8775,.00125)):
    try:
        h=http(port);l=h.get("latest_live") or {}
        long=finite(l.get("long_spread"));short=finite(l.get("short_spread"))
        emit("SIGNAL_READINESS",asset=a,runtime=h.get("runtime"),connected=h.get("connected"),long_entry_now=long is not None and long>=threshold,short_entry_now=short is not None and short<=-threshold,signal_age_s=age(l.get("signal_observed_at")),market=h.get("market"))
    except Exception as e:emit("SIGNAL_READINESS_ERROR",asset=a,category=type(e).__name__)
try:
    h=read(state/"lead-lag-subaccount1/health.json")
    for a in ("BTC","ETH"):
        l=h.get("lanes",{}).get(a,{})
        with db(state/"lead-lag-subaccount1"/(a+".sqlite3")) as c:
            t=c.execute("SELECT count(*) FROM sqlite_master WHERE name='rust_terminal_proofs'").fetchone()[0]
            count=c.execute("SELECT count(*) FROM rust_terminal_proofs").fetchone()[0] if t else 0
            emit("WRITER_READINESS",asset=a,runtime=h.get("runtime"),heartbeat_age_s=age(h.get("at")),status=safe(l.get("status")),error=safe(l.get("error")),pending=l.get("pending"),halted=l.get("halted"),owned_size=l.get("owned_size"),private_authenticated=h.get("private_authenticated_heartbeat"),signal_packets=h.get("signal_packet_counts",{}).get(a),native_terminal_records=count)
except Exception as e:emit("WRITER_READINESS_ERROR",category=type(e).__name__)
# Single normal public GET, no alternate host or retry on refusal.
try:
    req=urllib.request.Request("https://api.india.delta.exchange/v2/products/XAUTUSD",headers={"Accept":"application/json"})
    with urllib.request.urlopen(req,timeout=8) as r:
        v=json.load(r);p=v.get("result") or {}
        emit("XAUT_PUBLIC_READINESS",status=r.status,product_verified=v.get("success") is True and p.get("symbol")=="XAUTUSD")
except urllib.error.HTTPError as e:emit("XAUT_PUBLIC_READINESS",status=e.code,product_verified=False)
except Exception as e:emit("XAUT_PUBLIC_READINESS",category=type(e).__name__,product_verified=False)
emit("READINESS_SCOPE",service_restarts=0,orders_sent=0,journal_writes=0)
