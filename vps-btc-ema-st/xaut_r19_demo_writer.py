"""Independent Subaccount 1 XAUT R19 Demo writer.

Consumes the existing verified R19 paper engine's signal journal read-only.
Never adopts paper fills or positions. No extra public websocket, no order
retry after ambiguous submission, no change to BTC/ETH or the frozen engine.
"""
import argparse, fcntl, json, math, os, signal, sqlite3, time, uuid, re
from contextlib import closing
from datetime import datetime
from pathlib import Path
from lead_lag_demo_orders import DEMO, SafetyError, private_credentials, verify_account
from lead_lag_demo_service import position, active_orders, get_order
from lead_lag_demo_fast import wallet_available
from lead_lag_fill_audit import fetch_fills
from public_market import validate_futures_quote, MarketDataError
from delta import DeltaError, DeltaReadUnavailable

SYMBOL="XAUTUSD"
PROFILE="XAUT-FLOW-REVERSAL-R19-FROZEN"
LOT=.001
HOLD=3600
COOL=3615
LAT=.25
MAX_SIGNAL_AGE=5
MAX_HEARTBEAT_AGE=5
DIAGNOSTIC_REVISION=2
REQUIRED_SAMPLES=261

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
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.2)) as db:
        db.execute("BEGIN")
        s=json.loads(db.execute("SELECT payload FROM state WHERE id=1").fetchone()[0])
        h=json.loads(db.execute("SELECT payload FROM heartbeat WHERE id=1").fetchone()[0])
        gap=db.execute("SELECT id,observed_at,payload FROM events WHERE kind='market_data_gap' ORDER BY id DESC LIMIT 1").fetchone()
    require(s.get("profile")==PROFILE and h.get("profile")==PROFILE
            and h.get("symbol")==SYMBOL and h.get("paper") is True
            and h.get("market_data_source")=="india_production_public_l2",
            "source_identity")
    book_fresh=(h.get("book_verified") is True
           and h.get("market_data_status")=="healthy"
           and 0<=now-float(h["now"])<=MAX_HEARTBEAT_AGE
           and h.get("last_trade_at") is not None
           and 0<=now-float(h["last_trade_at"])<=MAX_HEARTBEAT_AGE)
    sample_count=int((h.get("flow_metrics") or {}).get("sample_count",h.get("sample_count",0)))
    last_gap=None
    if gap:
        raw=str(json.loads(gap[2]).get("reason",""))
        categories=("sequence gap","checksum mismatch","book_silence","stale_local_queue","new_snapshot","receive_clock_reversed","restart","WebSocketTimeoutException","WebSocketConnectionClosedException","exchange_book_age","book_timestamp","queue","overflow","timestamp","ConnectionError","TimeoutError")
        reason=next((x for x in categories if x.lower() in raw.lower()),"other_public_feed_gap")
        last_gap=dict(id=gap[0],at=gap[1],reason=reason.replace(" ","_").lower())
    hb_age=now-float(h["now"])
    trade_age=now-float(h["last_trade_at"]) if h.get("last_trade_at") is not None else None
    reason=("heartbeat_stale" if not 0<=hb_age<=MAX_HEARTBEAT_AGE else "book_stale" if trade_age is None or not 0<=trade_age<=MAX_HEARTBEAT_AGE else "book_unverified" if not book_fresh else "insufficient_samples" if sample_count<REQUIRED_SAMPLES else "sample_window_invalid" if h.get("signal_ready") is not True else "signal_ready")
    return dict(fresh=book_fresh and h.get("signal_ready") is True,book_fresh=book_fresh,gaps=int(h["gaps"]),at=float(h["now"]),
                last_trade_at=float(h["last_trade_at"]) if h.get("last_trade_at") is not None else 0.,signal=s.get("last_signal"),reason=reason,
                samples=sample_count,required_samples=REQUIRED_SAMPLES,heartbeat_age_s=round(hb_age,3),book_age_s=round(trade_age,3) if trade_age is not None else None,last_gap=last_gap)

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
        CREATE TABLE IF NOT EXISTS diagnostics(id INTEGER PRIMARY KEY,at REAL NOT NULL,kind TEXT NOT NULL,reason TEXT NOT NULL,details TEXT NOT NULL);
        """)
        row=self.db.execute("SELECT data FROM state WHERE id=1").fetchone()
        self.s=json.loads(row[0]) if row else dict(uid=uid,pid=pid,cursor=now,cool=0,active=None,pending=None,gap=False)
        require(self.s["uid"]==uid and self.s["pid"]==pid,"journal_identity")
        self.save()
    def diagnostic(self,kind,reason,**details):
        at=time.time()
        with self.db:
            self.db.execute("INSERT INTO diagnostics(at,kind,reason,details) VALUES(?,?,?,?)",
                            (at,kind,reason,json.dumps(details,allow_nan=False)))
            self.db.execute("DELETE FROM diagnostics WHERE id <= (SELECT max(id)-20000 FROM diagnostics)")
        print("XAUT_R19_DIAG",json.dumps(dict(at=at,kind=kind,reason=reason,**details),allow_nan=False),flush=True)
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

def error_reason(exc):
    if isinstance(exc,SafetyError):
        raw=str(exc)
        return raw if re.fullmatch(r"[a-z_]{1,80}",raw) else "safety_check_failed"
    if isinstance(exc,MarketDataError):return exc.reason if re.fullmatch(r"[A-Z_]{1,80}",exc.reason) else "quote_invalid"
    if isinstance(exc,DeltaError):
        raw=str(exc)
        match=re.search(r"^HTTP[ _](\d{3})",raw)
        if match:return "HTTP_"+match.group(1)
        if isinstance(exc,DeltaReadUnavailable):
            return "DEMO_READ_TIMEOUT_OR_NETWORK" if "TIMEOUT_OR_NETWORK" in raw else "DEMO_READ_UNAVAILABLE"
        if raw.startswith("Transport outcome unclear"):return "TRANSPORT_OUTCOME_UNKNOWN"
        return "DELTA_API_ERROR"
    return type(exc).__name__

def instrument_api(api,store):
    original=api.request
    def request(method,path,*args,**kw):
        endpoint=re.sub(r"/client_order_id/[^/]+","/client_order_id/:id",path)
        endpoint=re.sub(r"/[0-9]+(?=/|$)","/:id",endpoint)
        start=time.monotonic()
        try:return original(method,path,*args,**kw)
        except Exception as exc:
            reason=error_reason(exc)
            store.diagnostic("api_error",reason,method=method,endpoint=endpoint,
                elapsed_ms=round((time.monotonic()-start)*1000),http_status=int(reason[5:]) if re.fullmatch(r"HTTP_\d{3}",reason) else None)
            raise
    api.request=request

def close_reason(active, gap, feed, now):
    if now>=active["at"]+HOLD:return "timeout"
    if gap and feed and feed["book_fresh"]:return "gap_recovery"
    return None

class Writer:
    def __init__(self,api,pid,store,source_path):
        self.api=api;self.pid=pid;self.store=store;self.source_path=source_path
        self.feed=None;self.last_gap_count=None;self.last_gap_id=None;self.source_error=None;self.phase="idle"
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
        self.phase="feed_read";self.source_error=None
        try:self.feed=source(self.source_path,now)
        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,IndexError,SafetyError) as exc:
            self.feed=None;self.source_error=error_reason(exc)
        f=self.feed
        if f and f.get("last_gap"):
            g=f["last_gap"]
            if self.last_gap_id!=g["id"]:
                st.diagnostic("feed_gap_observed",g["reason"],source_event_at=g["at"],source_gap_count=f["gaps"],sample_count=f["samples"])
                self.last_gap_id=g["id"]
        if (s["active"] or s["pending"]) and (not f or not f["book_fresh"] or
                             self.last_gap_count is not None and f["gaps"]!=self.last_gap_count):
            if not s["gap"]:s["gap"]=True;st.save()
        if f:self.last_gap_count=f["gaps"]
        if s["pending"]:
            self.phase="reconciliation"
            size,orders=self.account()
            require(all(o.get("client_order_id")==s["pending"]["payload"]["client_order_id"] for o in orders),"foreign_open_order")
            result=proof(self.api,self.pid,s["pending"],size)
            if result is None:return "reconciling"
            if orders:return "reconciling"
            st.reconcile(result);return "reconciled"
        if s["active"]:
            self.phase="position_monitor"
            a=s["active"];why=close_reason(a,s["gap"],f,now)
            size,orders=self.account()
            require(size==a["side"] and not orders,"owned_position_mismatch")
            if why:
                self.phase="exit_"+why
                self.quote(False)
                self.submit(-size,True,why,time.time())
                return "exit_submitted"
            return "holding"
        sig=valid_signal(f,s["cursor"],now)
        if not sig:return "ready" if f and f["fresh"] else "warming" if f and f["book_fresh"] else "degraded"
        at,side=sig;self.phase="entry";s["cursor"]=at;st.save()
        if at<s["cool"]:return "cooldown"
        s["cool"]=at+COOL;s["gap"]=False;st.save()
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
    instrument_api(api,store)
    writer=Writer(api,pid,store,path)
    if not store.s["active"] and not store.s["pending"]:
        size,orders=writer.account();require(size==0 and not orders,"startup_foreign_exposure")
        if float(api.get_leverage(pid)["leverage"])!=1:api.set_leverage(pid,1)
    require(float(api.get_leverage(pid)["leverage"])==1,"leverage_not_verified")
    if store.s["active"] or store.s["pending"]:
        # A process restart breaks continuity; reconcile and exit on recovery.
        store.s["gap"]=True;store.save()
    stopped=False
    def stop(*_):
        nonlocal stopped
        stopped=True
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    last_identity=time.monotonic();last_report=0;last_status=None;last_reason=None;status_since=time.time();repeat_count=0
    while not stopped:
        now=time.time();error=None;reason=None
        try:
            if time.monotonic()-last_identity>=60:
                writer.phase="identity_check";verify_account(api,uid,str(owner["main_uid"]),uid2);last_identity=time.monotonic()
            status=writer.tick(now)
        except Exception as exc:
            # No raw API error bodies or account identifiers in telemetry.
            status="api_error" if isinstance(exc,DeltaError) else "blocked";error=type(exc).__name__;reason=error_reason(exc)
        f=writer.feed or {}
        if reason is None:
            reason=f.get("reason",writer.source_error or "source_unavailable") if status in ("warming","degraded","ready") else status
        changed=(status,reason)!=(last_status,last_reason)
        if changed:
            previous_duration=round(time.time()-status_since,3)
            store.diagnostic("status_transition",reason,status=status,previous_status=last_status,previous_reason=last_reason,
                previous_duration_s=previous_duration,phase=writer.phase,attempts=repeat_count,
                sample_count=f.get("samples"),required_samples=REQUIRED_SAMPLES,gaps=f.get("gaps"),
                heartbeat_age_s=f.get("heartbeat_age_s"),book_age_s=f.get("book_age_s"))
            status_since=time.time();repeat_count=0
        else:repeat_count+=1
        if changed or time.monotonic()-last_report>=2:
            pending=store.s["pending"];active=store.s["active"]
            report=dict(at=time.time(),mode="demo",account="Subaccount 1",symbol=SYMBOL,
                        profile=PROFILE,order_writing_enabled=True,leverage=1,contracts=1,
                        status=status,error=error,reason=reason,diagnostic_revision=DIAGNOSTIC_REVISION,phase=writer.phase,status_since=status_since,attempts=repeat_count,
                        feed_book_healthy=bool(f.get("book_fresh")),sample_count=f.get("samples"),required_samples=REQUIRED_SAMPLES,gaps=f.get("gaps"),last_gap=f.get("last_gap"),heartbeat_age_s=f.get("heartbeat_age_s"),book_age_s=f.get("book_age_s"),owned_size=active["side"] if active else 0,
                        pending=bool(pending),signal_ready=bool(writer.feed and writer.feed["fresh"]),
                        entry_at=active["at"] if active else None,
                        actual_fills_verified=bool(active or store.db.execute("SELECT 1 FROM trades LIMIT 1").fetchone()),
                        closed_trades=store.db.execute("SELECT count(*) FROM trades").fetchone()[0])
            tmp=state/"health.tmp";tmp.write_text(json.dumps(report));tmp.replace(state/"health.json")
            if status!=last_status:print("XAUT_R19_DEMO",status,error or "",flush=True)
            last_report=time.monotonic();last_status=status;last_reason=reason
        time.sleep(2 if store.s["active"] or store.s["pending"] or status in ("blocked","api_error","degraded") else .25)
    store.db.close();api.session.close()

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("XAUT_R19_START_BLOCKED",type(exc).__name__,flush=True)
        raise SystemExit(1)
