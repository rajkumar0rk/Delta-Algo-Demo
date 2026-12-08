"""Independent Subaccount 1 XAUT R19 Demo writer.

Consumes the existing verified R19 paper engine's signal journal read-only.
Never adopts paper fills or positions. No extra public websocket, no order
retry after ambiguous submission, no change to BTC/ETH or the frozen engine.
"""
import argparse, fcntl, json, math, os, signal, sqlite3, time, uuid
from datetime import datetime
from pathlib import Path
from lead_lag_demo_orders import DEMO, SafetyError, private_credentials, verify_account
from lead_lag_demo_service import position, active_orders, get_order
from lead_lag_demo_fast import wallet_available
from lead_lag_fill_audit import fetch_fills
from public_market import validate_futures_quote

SYMBOL="XAUTUSD"
PROFILE="XAUT-FLOW-REVERSAL-R19-FROZEN"
LOT=.001
HOLD=3600
COOL=3615
LAT=.25
MAX_SIGNAL_AGE=5
MAX_HEARTBEAT_AGE=5

def require(ok, reason):
    if not ok: raise SafetyError(reason)

def product(api):
    p=api.product(SYMBOL)
    require(p["symbol"]==SYMBOL and p["trading_status"]=="operational"
            and p["contract_type"]=="perpetual_futures" and p["is_quanto"] is False
            and float(p["contract_value"])==LOT and float(p["tick_size"])==.01
            and int(p["id"])>0,"demo_product_mismatch")
    return int(p["id"])

def source(path, now):
    # One coherent SQLite read transaction; the database must already exist.
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.2) as db:
        db.execute("BEGIN")
        s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
        h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
    require(s.get("profile")==PROFILE and h.get("profile")==PROFILE
            and h.get("symbol")==SYMBOL and h.get("paper") is True
            and h.get("market_data_source")=="india_production_public_l2",
            "source_identity")
    book_fresh=(h.get("book_verified") is True
           and h.get("market_data_status")=="healthy"
           and 0<=now-float(h["now"])<=MAX_HEARTBEAT_AGE
           and 0<=now-float(h["last_trade_at"])<=MAX_HEARTBEAT_AGE)
    return dict(fresh=book_fresh and h.get("signal_ready") is True,book_fresh=book_fresh,gaps=int(h["gaps"]),at=float(h["now"]),
                last_trade_at=float(h["last_trade_at"]),signal=s.get("last_signal"))

def valid_signal(feed, cursor, now):
    if not feed or not feed["fresh"] or not isinstance(feed.get("signal"),dict):return None
    s=feed["signal"]
    at=float(s["at"]);side=s["side"]
    if type(side) is not int or side not in (-1,1):return None
    if not (cursor<at and LAT<=now-at<=MAX_SIGNAL_AGE and at<=feed["last_trade_at"]):return None
    return at,side

def payload(pid, side, closing):
    require(type(side) is int and side in (-1,1),"invalid_side")
    return dict(product_id=pid,size=1,side="buy" if side==1 else "sell",
                order_type="market_order",reduce_only=closing,
                client_order_id="xr19-"+uuid.uuid4().hex[:24])

class Store:
    def __init__(self,path,uid,pid,now):
        self.db=sqlite3.connect(path,timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS orders(cid TEXT PRIMARY KEY,created REAL NOT NULL,payload TEXT NOT NULL,proof TEXT);
        CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY,entry TEXT NOT NULL,exit TEXT NOT NULL,reason TEXT NOT NULL);
        """)
        row=self.db.execute("SELECT data FROM state WHERE id=1").fetchone()
        self.s=json.loads(row[0]) if row else dict(uid=uid,pid=pid,cursor=now,cool=0,active=None,pending=None,gap=False)
        require(self.s["uid"]==uid and self.s["pid"]==pid,"journal_identity")
        self.save()
    def _save(self):
        self.db.execute("INSERT INTO state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                        (json.dumps(self.s,allow_nan=False),))
    def save(self):
        with self.db:self._save()
    def intent(self,p,reason,now):
        require(self.s["pending"] is None,"pending_intent")
        self.s["pending"]=dict(payload=p,reason=reason,created=now)
        with self.db:
            self.db.execute("INSERT INTO orders VALUES(?,?,?,NULL)",(p["client_order_id"],now,json.dumps(p)))
            self._save()
    def reconcile(self,proof):
        pending=self.s["pending"];p=pending["payload"];active=self.s["active"]
        with self.db:
            if proof["size"]:
                if p["reduce_only"]:
                    require(active is not None,"missing_owned_entry")
                    self.db.execute("INSERT INTO trades(entry,exit,reason) VALUES(?,?,?)",
                                    (json.dumps(active),json.dumps(proof),pending["reason"]))
                    self.s["active"]=None;self.s["gap"]=False
                else:
                    require(active is None,"unexpected_owned_entry")
                    self.s["active"]=proof
                    self.s["gap"]=True if proof["at"]<time.time()-MAX_SIGNAL_AGE else self.s["gap"]
            self.db.execute("UPDATE orders SET proof=? WHERE cid=?",
                            (json.dumps(proof),p["client_order_id"]))
            self.s["pending"]=None;self._save()

def proof(api,pid,pending,current):
    p=pending["payload"];cid=p["client_order_id"]
    result=get_order(api,cid,pid,p)
    if result is None:return None
    o,n=result
    require(n in (0,1),"fill_quantity")
    side=1 if p["side"]=="buy" else -1
    expected=0 if (p["reduce_only"] and n) or (not p["reduce_only"] and not n) else (-side if p["reduce_only"] else side)
    if current!=expected:return None
    rows=fetch_fills(api,pid,pending["created"]-10)
    rows=[r for r in rows if r["order_id"]==str(o["id"])]
    if sum(r["size"] for r in rows)!=n:return None
    require(all(r["side"]==p["side"] and r["fill_type"]=="normal" for r in rows),"fill_identity")
    if n:
        at=max(datetime.fromisoformat(r["created_at"]).timestamp() for r in rows)
        price=sum(r["size"]*r["price"] for r in rows)/n
    else:at=pending["created"];price=None
    return dict(cid=cid,order_id=str(o["id"]),size=n,side=side,at=at,price=price,
                commission=sum(r["commission"] for r in rows),fills=rows)

def close_reason(active, gap, feed, now):
    if now>=active["at"]+HOLD:return "timeout"
    if gap and feed and feed["book_fresh"]:return "gap_recovery"
    return None

class Writer:
    def __init__(self,api,pid,store,source_path):
        self.api=api;self.pid=pid;self.store=store;self.source_path=source_path
        self.feed=None;self.last_gap_count=None
    def account(self):
        size=position(self.api,self.pid)["size"]
        require(abs(size)<=1,"foreign_position_size")
        return size,active_orders(self.api,self.pid)
    def quote(self,entry):
        _,_,q=validate_futures_quote(self.api.ticker(SYMBOL),SYMBOL,max_age=5,
                                     max_spread_pct=.02 if entry else 100)
        return q
    def submit(self,side,closing,reason,now):
        require(self.api.conf.base_url==DEMO,"demo_only")
        self.store.intent(payload(self.pid,side,closing),reason,now)
        # Intent is durable before POST. Never retry this POST/client ID.
        self.api.place_order(self.store.s["pending"]["payload"])
    def tick(self,now):
        st=self.store;s=st.s
        try:self.feed=source(self.source_path,now)
        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,IndexError,SafetyError):self.feed=None
        f=self.feed
        if s["active"] and (not f or not f["book_fresh"] or
                             self.last_gap_count is not None and f["gaps"]!=self.last_gap_count):
            if not s["gap"]:s["gap"]=True;st.save()
        if f:self.last_gap_count=f["gaps"]
        if s["pending"]:
            size,orders=self.account()
            require(all(o.get("client_order_id")==s["pending"]["payload"]["client_order_id"] for o in orders),"foreign_open_order")
            result=proof(self.api,self.pid,s["pending"],size)
            if result is None:return "reconciling"
            if orders:return "reconciling"
            st.reconcile(result);return "reconciled"
        if s["active"]:
            a=s["active"];why=close_reason(a,s["gap"],f,now)
            size,orders=self.account()
            require(size==a["side"] and not orders,"owned_position_mismatch")
            if why:
                self.quote(False)
                self.submit(-size,True,why,time.time())
                return "exit_submitted"
            return "holding"
        sig=valid_signal(f,s["cursor"],now)
        if not sig:return "ready" if f and f["fresh"] else "warming"
        at,side=sig;s["cursor"]=at;st.save()
        if at<s["cool"]:return "cooldown"
        s["cool"]=at+COOL;st.save()
        size,orders=self.account()
        require(size==0 and not orders,"foreign_exposure")
        require(float(self.api.get_leverage(self.pid)["leverage"])==1,"leverage_changed")
        q=self.quote(True)
        require(min(q["bid_size"],q["ask_size"])>=1,"insufficient_depth")
        need=max(q["bid"],q["ask"])*LOT*1.01
        require(need<=100 and wallet_available(self.api)>=need,"insufficient_margin")
        # Check source again after potentially slow REST reads.
        fresh=source(self.source_path,time.time())
        if valid_signal(fresh,at-1e-6,time.time())!=(at,side) or fresh["gaps"]!=f["gaps"]:
            return "entry_expired"
        self.submit(side,False,"signal",time.time());return "entry_submitted"

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--root",type=Path,required=True)
    ap.add_argument("--enable-demo-orders",action="store_true")
    args=ap.parse_args()
    require(args.enable_demo_orders and os.environ.get("MODE")=="demo","explicit_demo_only")
    os.umask(0o077);root=args.root.resolve()
    state=root/"shared/xaut-r19-subaccount1";state.mkdir(parents=True,exist_ok=True)
    lock=open(state/"runner.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    creds=root/"shared/lane-env"
    api,uid=private_credentials(creds/"multi_btc_a.env")
    other,uid2=private_credentials(creds/"multi_btc_b.env")
    try:require(str(other.account_identity()["user_id"])==uid2,"other_account_identity")
    finally:other.session.close()
    owner=json.loads((root/"shared/lead-lag-subaccount1/ownership.json").read_text())
    verify_account(api,uid,str(owner["main_uid"]),uid2)
    pid=product(api)
    common=root/"shared/state/demo"/("account_"+uid+"_xautusd_runner.lock")
    common.parent.mkdir(parents=True,exist_ok=True)
    symbol_lock=open(common,"a");fcntl.flock(symbol_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    path=root/"shared/state/demo"/PROFILE/"version_c.sqlite3"
    require(path.is_file(),"shared_signal_journal_missing")
    store=Store(state/"XAUT.sqlite3",uid,pid,time.time())
    writer=Writer(api,pid,store,path)
    if not store.s["active"] and not store.s["pending"]:
        size,orders=writer.account();require(size==0 and not orders,"startup_foreign_exposure")
        if float(api.get_leverage(pid)["leverage"])!=1:api.set_leverage(pid,1)
    require(float(api.get_leverage(pid)["leverage"])==1,"leverage_not_verified")
    if store.s["active"]:
        # A process restart breaks continuity; reconcile and exit on recovery.
        store.s["gap"]=True;store.save()
    stopped=False
    def stop(*_):
        nonlocal stopped
        stopped=True
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    last_identity=time.monotonic();last_report=0;last_status=None
    while not stopped:
        now=time.time();error=None
        try:
            if time.monotonic()-last_identity>=60:
                verify_account(api,uid,str(owner["main_uid"]),uid2);last_identity=time.monotonic()
            status=writer.tick(now)
        except Exception as exc:
            # No raw API error bodies or account identifiers in telemetry.
            status="blocked";error=type(exc).__name__
        if status!=last_status or time.monotonic()-last_report>=2:
            pending=store.s["pending"];active=store.s["active"]
            report=dict(at=time.time(),mode="demo",account="Subaccount 1",symbol=SYMBOL,
                        profile=PROFILE,order_writing_enabled=True,leverage=1,contracts=1,
                        status=status,error=error,owned_size=active["side"] if active else 0,
                        pending=bool(pending),signal_ready=bool(writer.feed and writer.feed["fresh"]),
                        entry_at=active["at"] if active else None,
                        actual_fills_verified=bool(active or store.db.execute("SELECT 1 FROM trades LIMIT 1").fetchone()),
                        closed_trades=store.db.execute("SELECT count(*) FROM trades").fetchone()[0])
            tmp=state/"health.tmp";tmp.write_text(json.dumps(report));tmp.replace(state/"health.json")
            if status!=last_status:print("XAUT_R19_DEMO",status,error or "",flush=True)
            last_report=time.monotonic();last_status=status
        time.sleep(2 if store.s["active"] or store.s["pending"] or status=="blocked" else .25)
    store.db.close();api.session.close()

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("XAUT_R19_START_BLOCKED",type(exc).__name__,flush=True)
        raise SystemExit(1)
