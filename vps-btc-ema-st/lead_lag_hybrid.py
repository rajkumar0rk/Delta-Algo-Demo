"""Hybrid Demo reader: REST remains authoritative, authenticated private WS
invalidates snapshots and wakes bounded reconciliation. No WS payload can
authorize an order. Preserve request-start freshness and per-lane ownership.
"""
import threading,time
from concurrent.futures import ThreadPoolExecutor
from lead_lag_demo_fast import ReadCache,READ_INTERVAL,MAX_READ_AGE
from lead_lag_demo_orders import SafetyError
from lead_lag_private_ws import AccountShadow,run_stream

class EventReadCache(ReadCache):
    def __init__(self,shared_wake=None):
        super().__init__();self.event_at=0.;self.event_count=0
        if shared_wake is not None:self.wake=shared_wake
    def event_refresh(self):
        with self.lock:
            self.event_at=max(self.event_at,time.time());self.event_count+=1
            self.value=None
        self.refresh()
    def publish(self,started,finished,value):
        with self.lock:
            if started<=self.event_at:return
            self.value=(started,finished,value);self.error=None
            self.successes+=1;self.last_latency_ms=round(max(0,finished-started)*1000,3)
            self.max_latency_ms=max(self.max_latency_ms,self.last_latency_ms)
    def metrics(self):
        d=super().metrics()
        with self.lock:d["private_event_invalidations"]=self.event_count
        return d

def complete_orders(api,products):
    """One bounded page across products; never treat a truncated page as flat.
    Dedicated account normally has <=2 open protective orders.
    """
    result=api.request("GET","/v2/orders",{"product_ids":",".join(str(p) for p in products),"states":"open,pending","page_size":50},auth=True,envelope=True)
    if not isinstance(result,dict) or result.get("success") is not True:raise SafetyError("shared_orders_envelope")
    rows=result.get("result");meta=result.get("meta")
    if not isinstance(rows,list) or not isinstance(meta,dict) or "after" not in meta or meta["after"] is not None or len(rows)>=50:
        raise SafetyError("shared_orders_pagination_unverified")
    grouped={p:[] for p in products};seen=set()
    for row in rows:
        if not isinstance(row,dict) or "product_id" not in row or "id" not in row:raise SafetyError("shared_order_schema")
        p=int(row["product_id"]);oid=str(row["id"])
        if p not in grouped or not oid or oid in seen or row.get("state") not in ("open","pending"):raise SafetyError("shared_order_invalid")
        seen.add(oid);grouped[p].append(row)
    return grouped

class SharedAccountPoller:
    def __init__(self,positions,orders,products,position_fn):
        self.positions=positions;self.orders=orders;self.products=products;self.position_fn=position_fn
        self.wake=threading.Event();self.caches={a:EventReadCache(self.wake) for a in products}
        self.pool=ThreadPoolExecutor(max_workers=3,thread_name_prefix="hybrid-private-rest")
        self.grouped=True;self.cycles=0;self.fallbacks=0;self.last_group_error=None
    def event_refresh(self):
        for c in self.caches.values():c.event_refresh()
    def run(self,stop):
        retry_at={a:0. for a in self.products};backoff={a:READ_INTERVAL for a in self.products}
        group_delay=READ_INTERVAL
        try:
            while not stop.is_set():
                self.wake.clear();started=time.time();began=time.monotonic()
                due={a:pid for a,pid in self.products.items() if retry_at[a]<=began}
                if not due:
                    stop.wait(min(.75,max(.05,min(retry_at.values())-began)));continue
                futures={a:self.pool.submit(self.position_fn,self.positions[a],pid) for a,pid in due.items()}
                of=self.pool.submit(complete_orders,self.orders,tuple(self.products.values()))
                group_error=None;rate_limited=False
                try:orders=of.result();self.last_group_error=None
                except Exception as exc:
                    orders=None;group_error=getattr(exc,"reason",type(exc).__name__)
                    self.last_group_error=group_error;rate_limited=group_error=="HTTP_429"
                    for c in self.caches.values():c.invalidate(group_error)
                for a,f in futures.items():
                    c=self.caches[a]
                    try:
                        p=f.result()
                        if orders is not None:c.publish(started,time.time(),(p,orders[self.products[a]]))
                        retry_at[a]=0.;backoff[a]=READ_INTERVAL
                    except Exception as exc:
                        reason=getattr(exc,"reason",type(exc).__name__)
                        c.invalidate(reason);rate_limited=rate_limited or reason=="HTTP_429"
                        backoff[a]=min(8.,max(1.5,backoff[a]*2));retry_at[a]=time.monotonic()+backoff[a]
                self.cycles+=1
                if rate_limited or group_error:
                    group_delay=min(60.,max(8. if rate_limited else 1.5,group_delay*2))
                    stop.wait(group_delay)
                else:
                    group_delay=READ_INTERVAL
                    delay=max(.05,READ_INTERVAL-(time.monotonic()-began))
                    if self.wake.wait(delay):stop.wait(.05)
        finally:
            self.pool.shutdown(wait=True)
            for client in (*self.positions.values(),self.orders):client.session.close()
    def view(self):
        return dict(grouped_orders=True,rest_authority=True,cycles=self.cycles,last_group_error=self.last_group_error,max_read_age_s=MAX_READ_AGE)

class EventShadow(AccountShadow):
    """Legacy Demo stream is a wake-up hint only, not a state source.
    Unknown private payloads still trigger REST; heartbeat never extends cache.
    Reconnect invalidates observations but leaves ordinary REST running."""
    def __init__(self,uid,products,callback):
        self.callback=None
        super().__init__(uid,products)
        self.callback=callback
    def reset(self):
        super().reset()
        if self.callback:self.callback()
    def accept(self,m,now):
        if m.get("type") in ("positions","orders","margins","v2/user_trades"):
            if not self.authenticated:raise SafetyError("private_event_before_auth")
            # No inference from partial or unsequenced messages. An event
            # can only revoke an existing REST snapshot, never publish one.
            with self.lock:
                self.counts[m["type"]]+=1;self.version+=1
            self.callback()
            return
        super().accept(m,now)
    def status(self):
        with self.lock:
            return dict(connected=self.connected,authenticated=self.authenticated,heartbeat_age_s=round(time.time()-self.last_heartbeat,3) if self.last_heartbeat else None,events={k:v for k,v in self.counts.items()},execution_authority=False)

def patch_fast(src):
    a='        cache=ReadCache();read_thread=threading.Thread(target=cache.run,args=(stop,read),daemon=True);read_thread.start()'
    b='''        if read is None:
            cache=reader;reader=None # coordinator owns read sessions and cache
        else:
            cache=ReadCache();read_thread=threading.Thread(target=cache.run,args=(stop,read),daemon=True);read_thread.start()'''
    if src.count(a)!=1:raise ValueError("fast_runtime_anchor_mismatch")
    return src.replace(a,b)

def patch_service(src):
    def replace(a,b):
        nonlocal src
        if src.count(a)!=1:raise ValueError("service_runtime_anchor_mismatch")
        src=src.replace(a,b)
    replace('def main():','from lead_lag_hybrid import EventReadCache,EventShadow,SharedAccountPoller,run_stream\n\ndef main():')
    replace('''    def read_factory(asset,pid):
        c=client(asset)
        try:d=client(asset)
        except Exception:c.session.close();raise
        reader=ConcurrentAccountReader(PollDelta(c),PollDelta(d),position,active_orders,pid)
        return reader.read,reader''','''    def read_factory(asset,pid):
        if int(products[asset]["id"])!=pid:raise SafetyError("hybrid_product_mismatch")
        return None,account_poller.caches[asset]''')
    replace('    wallet_client=PollDelta(client());wallet_cache=ReadCache();budget=WalletBudget(wallet_cache)','''    wallet_client=PollDelta(client());wallet_cache=EventReadCache();budget=WalletBudget(wallet_cache)
    # Use verified, dedicated REST sessions; two immediate position GETs and
    # one shared active-order GET. No slow /positions/margined polling.
    account_poller=SharedAccountPoller({a:PollDelta(client(a)) for a in SPECS},PollDelta(client()),{a:int(products[a]["id"]) for a in SPECS},position)
    def private_event():
        account_poller.event_refresh();wallet_cache.event_refresh()
    private_shadow=EventShadow(uid,{a+"USD":int(products[a]["id"]) for a in SPECS},private_event)
    private_thread=threading.Thread(target=run_stream,args=(private_shadow,wallet_client.conf.key,wallet_client.conf.secret,stop),name="private-account-events",daemon=True)
    private_thread.start()
    account_thread=threading.Thread(target=account_poller.run,args=(stop,),name="shared-account-rest",daemon=True)
    account_thread.start()''')
    replace('"account_read_interval_ms":750,','"account_read_interval_ms":750,"hybrid_account_reader":account_poller.view(),"private_account_ws":private_shadow.status(),')
    replace('        signal_thread.join(timeout=2)','        account_thread.join(timeout=10)\n        private_thread.join(timeout=8)\n        signal_thread.join(timeout=2)')
    return src
