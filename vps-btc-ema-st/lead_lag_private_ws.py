"""Demo-only private account stream, shadow mode. Never supplies execution
admission or submits orders. No raw messages, secrets or identifiers logged.
Positions/margins lack documented continuous sequence guarantees; therefore
heartbeat alone must never promote this cache to an execution authority.
"""
import hashlib,hmac,json,math,threading,time,re
from collections import Counter
from decimal import Decimal
import websocket

URL="wss://socket-ind.testnet.deltaex.org"
SYMBOLS=("BTCUSD","ETHUSD")
class StreamFault(RuntimeError):pass
def auth_message(key,secret,now):
    t=int(now)
    return dict(type="key-auth",payload={"api-key":key,"timestamp":t,"signature":hmac.new(secret.encode(),f"GET{t}/live".encode(),hashlib.sha256).hexdigest()})
def subscription():
    return dict(type="subscribe",payload=dict(channels=[dict(name="positions",symbols=["all"]),dict(name="orders",symbols=list(SYMBOLS)),dict(name="margins"),dict(name="v2/user_trades",symbols=list(SYMBOLS))]))
def number(x):
    v=Decimal(str(x))
    if not v.is_finite():raise StreamFault("invalid_numeric")
    return v
def integer(x):
    v=number(x)
    if v!=int(v):raise StreamFault("invalid_integer")
    return int(v)
def symbol(row):
    return row.get("symbol",row.get("product_symbol"))
def order_key(row):
    return integer(row.get("order_id",row.get("id")))
class AccountShadow:
    def __init__(self,uid,products):
        self.uid=str(uid);self.products=products;self.lock=threading.RLock()
        self.counts=Counter();self.schemas={};self.generation=0;self.reset()
    def reset(self):
        with self.lock:
            self.generation+=1;self.authenticated=False;self.connected=False
            self.positions={};self.position_snapshot=False;self.orders={s:{} for s in SYMBOLS};self.order_seq={};self.legacy_candidate=None
            self.fill_seq={};self.fill_position={};self.usd=None;self.last_heartbeat=0.;self.version=0
    def validate(self,row,s=None):
        if "user_id" in row and str(row["user_id"])!=self.uid:raise StreamFault("wrong_account")
        if "u" in row and str(row["u"])!=self.uid:raise StreamFault("wrong_account")
        if s and s in self.products and "product_id" in row and integer(row["product_id"])!=self.products[s]:raise StreamFault("wrong_product")
    def schema(self,m):
        # Record schema, not private payload values or identifiers.
        def fields(x):
            return sorted(k for k in x if isinstance(k,str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,40}",k))[:60] if isinstance(x,dict) else []
        def scope(x):
            return x if isinstance(x,str) and x in (*SYMBOLS,"all") else "missing" if x is None else "other"
        rows=m.get("result")
        meta=m.get("meta")
        row=rows[0] if isinstance(rows,list) and rows and isinstance(rows[0],dict) else {}
        return dict(keys=fields(m),action=m.get("action") if m.get("action") in ("snapshot","create","update","delete","error") else "other",symbol=scope(m.get("symbol")),sy=scope(m.get("sy")),product_symbol=scope(m.get("product_symbol")),meta_keys=fields(meta),meta_symbol=scope(meta.get("symbol")) if isinstance(meta,dict) else "missing",result_type=type(rows).__name__,result_count=len(rows) if isinstance(rows,list) else None,row_keys=fields(row),row_symbol=scope(symbol(row)),row_product_matches=any(str(row.get("product_id"))==str(pid) for pid in self.products.values()))
    def order(self,m):
        s=m.get("symbol",m.get("product_symbol",m.get("sy")))
        if s is None and isinstance(m.get("meta"),dict):s=m["meta"].get("symbol")
        if s not in SYMBOLS:
            # An empty, unscoped snapshot cannot prove either symbol flat.
            # Keep the stream connected in shadow mode and collect evidence.
            if m.get("action")=="snapshot":
                self.schemas["unscoped_orders_snapshot"]=self.schema(m)
                self.counts["unscoped_orders_snapshot"]+=1
                # Actual Demo returns {"type":"orders","action":"snapshot","result":[]}.
                # Treat this as an observation, not a complete/sequence-verified
                # account snapshot. Compare against REST, including empty states.
                rows=m.get("result");candidate={s:{} for s in SYMBOLS}
                if not isinstance(rows,list):raise StreamFault("legacy_snapshot_schema")
                for row in rows:
                    if not isinstance(row,dict):raise StreamFault("legacy_snapshot_schema")
                    self.validate(row)
                    rs=symbol(row)
                    if rs is None:
                        rs=next((sym for sym,pid in self.products.items() if str(pid)==str(row.get("product_id"))),None)
                    if rs not in SYMBOLS:raise StreamFault("legacy_order_scope_unknown")
                    self.validate(row,rs);k=order_key(row)
                    if row.get("state") not in ("open","pending") or k in candidate[rs]:raise StreamFault("legacy_order_invalid")
                    candidate[rs][k]=row
                self.legacy_candidate=candidate
                return
            raise StreamFault("unknown_order_symbol")
        action=m.get("action")
        if action!="snapshot" and self.legacy_candidate is not None:
            self.legacy_candidate=None
            raise StreamFault("legacy_update_continuity_unverified")
        if action=="snapshot":
            if m.get("success") is not True or not isinstance(m.get("result"),list):raise StreamFault("invalid_order_snapshot")
            seq=integer(m["meta"]["seq_no"]);rows={}
            for r in m["result"]:
                self.validate(r,s)
                if r.get("state") not in ("open","pending"):raise StreamFault("invalid_order_state")
                k=order_key(r)
                if k in rows:raise StreamFault("duplicate_order")
                rows[k]=dict(r,id=k)
            self.orders[s]=rows;self.order_seq[s]=seq
            return
        seq=integer(m["seq_no"])
        if s not in self.order_seq or seq!=self.order_seq[s]+1:raise StreamFault("order_sequence_gap")
        self.validate(m,s);k=order_key(m);state=m.get("state")
        if action not in ("create","update","delete"):raise StreamFault("unknown_order_action")
        if action=="delete" or state in ("closed","cancelled"):
            self.orders[s].pop(k,None)
        elif state in ("open","pending"):
            # Unknown newly updated order cannot be assumed complete.
            if action=="update" and k not in self.orders[s]:raise StreamFault("unknown_order_update")
            self.orders[s][k]=dict(self.orders[s].get(k,{}),**m,id=k)
        else:raise StreamFault("invalid_order_state")
        self.order_seq[s]=seq
    def position(self,m):
        action=m.get("action")
        if action=="snapshot":
            if m.get("success") is not True or not isinstance(m.get("result"),list):raise StreamFault("invalid_position_snapshot")
            p={}
            for r in m["result"]:
                s=symbol(r);self.validate(r,s)
                if not s or s in p:raise StreamFault("position_snapshot_schema")
                if integer(r["size"]):p[s]=dict(r)
            self.positions=p;self.position_snapshot=True
            return
        if not self.position_snapshot:raise StreamFault("position_before_snapshot")
        s=symbol(m);self.validate(m,s)
        if not s or action not in ("create","update","delete"):raise StreamFault("position_update_schema")
        size=integer(m["size"])
        if action=="delete" or size==0:self.positions.pop(s,None)
        else:self.positions[s]=dict(self.positions.get(s,{}),**m)
    def accept(self,m,now):
        with self.lock:
            t=m.get("type")
            if t=="key-auth":
                if m.get("success") is not True:raise StreamFault("authentication_failed")
                self.authenticated=True
            elif t=="heartbeat":self.last_heartbeat=now
            elif t=="subscriptions":
                self.schemas["subscriptions"]=self.schema(m)
            elif t in ("positions","orders","margins","v2/user_trades"):
                if not self.authenticated:raise StreamFault("private_before_auth")
                self.counts[t]+=1;self.version+=1
                self.schemas[t]=self.schema(m)
                if t=="positions":self.position(m)
                elif t=="orders":self.order(m)
                elif t=="margins":
                    self.validate(m)
                    if m.get("asset_symbol")=="USD":
                        v=number(m["available_balance"])
                        if v<0:raise StreamFault("invalid_margin")
                        self.usd=v
                else:
                    self.validate(m);s=m["sy"]
                    if s not in SYMBOLS:raise StreamFault("unknown_fill_symbol")
                    n=integer(m["se"])
                    if s in self.fill_seq and n!=self.fill_seq[s]+1:raise StreamFault("fill_sequence_gap")
                    self.fill_seq[s]=n;self.fill_position[s]=integer(m["po"])
            elif t=="error" or m.get("success") is False:raise StreamFault("subscription_error")
    def view(self):
        with self.lock:
            return dict(generation=self.generation,version=self.version,authenticated=self.authenticated,connected=self.connected,position_snapshot=self.position_snapshot,order_snapshots=sorted(self.order_seq),legacy_candidate_received=self.legacy_candidate is not None,sequence_verified=set(self.order_seq)==set(SYMBOLS),wallet_received=self.usd is not None,heartbeat_received=self.last_heartbeat>0,position_sizes={s:integer(self.positions.get(s,{}).get("size",0)) for s in SYMBOLS},order_counts={s:len(self.orders[s]) for s in SYMBOLS},fill_channels=sorted(self.fill_seq),messages=dict(self.counts),schemas=dict(self.schemas),execution_authority=False)
    def compare(self,positions,orders,wallet,token):
        """Only compare stable generations/versions across REST request. A
        matching sample is evidence, never a license to trade from the cache."""
        with self.lock:
            if token!=(self.generation,self.version) or not self.connected or not self.authenticated:return dict(comparable=False,reason="state_changed_during_read")
            if not self.position_snapshot or (set(self.order_seq)!=set(SYMBOLS) and self.legacy_candidate is None):return dict(comparable=False,reason="snapshots_missing")
            source=self.orders if set(self.order_seq)==set(SYMBOLS) else self.legacy_candidate
            p=all(integer(self.positions.get(s,{}).get("size",0))==integer(positions[s]["size"]) for s in SYMBOLS)
            o=all(set(source[s])=={order_key(r) for r in orders[s]} for s in SYMBOLS)
            w=self.usd is not None and abs(self.usd-number(wallet))<=Decimal("0.000001")
            return dict(comparable=True,positions_match=p,orders_match=o,wallet_match=w,wallet_observed=self.usd is not None,order_continuity_verified=set(self.order_seq)==set(SYMBOLS))
def run_stream(cache,key,secret,stop,connect=None):
    connect=connect or websocket.create_connection
    delay=5
    while not stop.is_set():
        cache.reset();ws=None;fault=None
        try:
            ws=connect(URL,timeout=5)
            with cache.lock:cache.connected=True
            ws.send(json.dumps(auth_message(key,secret,time.time())))
            deadline=time.monotonic()+10;last_heartbeat=time.monotonic();subscribed=False
            ws.settimeout(1)
            while not stop.is_set():
                if not subscribed and time.monotonic()>deadline:raise StreamFault("authentication_timeout")
                if subscribed and time.monotonic()-last_heartbeat>35:raise StreamFault("heartbeat_timeout")
                try:raw=ws.recv()
                except websocket.WebSocketTimeoutException:continue
                if not raw:raise StreamFault("socket_closed")
                m=json.loads(raw);cache.accept(m,time.time())
                if m.get("type")=="key-auth" and cache.authenticated and not subscribed:
                    ws.send(json.dumps(subscription()));ws.send(json.dumps(dict(type="enable_heartbeat")))
                    subscribed=True;last_heartbeat=time.monotonic()
                if m.get("type")=="heartbeat":last_heartbeat=time.monotonic();delay=5
        except Exception as exc:
            fault=str(exc) if isinstance(exc,StreamFault) else type(exc).__name__
            with cache.lock:cache.counts["fault:"+fault]+=1
            if getattr(exc,"status_code",None)==429:delay=600
            elif fault=="authentication_failed":delay=60
        finally:
            cache.reset()
            if ws:
                try:ws.close(timeout=1)
                except Exception:pass
        stop.wait(delay);delay=min(600,max(5,delay*2))
