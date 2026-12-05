"""Demo-only streaming execution. Latest-value signals, bounded read caches,
one SQLite/order owner per instrument, and a shared conservative margin guard.
No paper fills are replayed and no production private API is reachable.
"""
import json,math,queue,threading,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import websocket
from paper_execution_ledger import Quote
from public_market import _timestamp
from lead_lag_demo_orders import SPECS,LOTS,LEVERAGE,CAPITAL_PER_LANE,decision,SafetyError
from preliq import estimate_liquidation,pre_liq_stop,stop_crossed
from lead_lag_demo_protection import demo_provisional_stop,bounded_entry
from lead_lag_failure_log import error_detail,scalar

SIGNAL_INTERVAL=.05
READ_INTERVAL=.75
MAX_READ_AGE=2.
BINANCE={a:"wss://fstream.binance.com/public/ws/"+a.lower()+"usdt@bookTicker" for a in SPECS}
DELTA=("ws://127.0.0.1:8771/ws","ws://127.0.0.1:8770/ws","wss://public-socket.india.delta.exchange")

class Trace:
    """Nonblocking, bounded decision diagnostics. No credentials/order IDs."""
    def __init__(self,path):
        self.path=Path(path);self.q=queue.Queue(maxsize=512);self.lock=threading.Lock()
        self.last={};self.status={};self.dropped=0
    def state(self,asset,status):
        with self.lock:self.status[asset]=status
    def record(self,asset,kind,action,reason,live=None,**data):
        key=(asset,kind);value=(action,reason)
        with self.lock:
            prev=self.last.get(key);self.last[key]=value
            if prev==value:return
            item=dict(at=time.time(),asset=asset,kind=kind,action=action,reason=reason,worker_status=self.status.get(asset),**data)
            if live:
                item.update({k:live[k] for k in ("signal_observed_at","long_spread","short_spread","skew_s","binance_bid","binance_ask","delta_bid","delta_ask") if k in live})
            try:self.q.put_nowait(item)
            except queue.Full:self.dropped+=1
    def run(self,stop):
        while not stop.is_set() or not self.q.empty():
            try:item=self.q.get(timeout=.25)
            except queue.Empty:continue
            try:
                if self.path.exists() and self.path.stat().st_size>=1048576:
                    self.path.replace(self.path.with_suffix(".jsonl.1"))
                with self.path.open("a") as f:f.write(json.dumps(item,allow_nan=False,separators=(",",":"))+"\n")
            except (OSError,ValueError):
                with self.lock:self.dropped+=1

class ProductionSignals:
    """Reuse production Delta local relays; public direct fallback only.
    Binance uses the same bookTicker endpoint/validation as the paper lanes.
    No queue of historical trade signals: only current verified BBO is actionable.
    """
    def __init__(self,stop,trace):
        self.stop=stop;self.trace=trace;self.lock=threading.Lock()
        self.book={a:None for a in SPECS};self.delta={a:None for a in SPECS}
        self.events={a:threading.Event() for a in SPECS}
        self.last_wake={a:0. for a in SPECS};self.delta_endpoint=None
    def accept(self,source,obj,now,asset=None):
        try:
            if source=="binance":
                if asset not in SPECS or obj["e"]!="bookTicker" or obj["s"]!=asset+"USDT":return False
                at=float(obj["T"])/1000
                vals=[float(obj[k]) for k in ("b","a","B","A")]
            else:
                if obj["type"]!="ob_l1" or obj["sy"] not in ("BTCUSD","ETHUSD"):return False
                asset=obj["sy"][:-3];at=_timestamp(obj["ts"])
                vals=[float(obj[k]) for k in ("bp","ap","bs","as")]
            if not all(math.isfinite(x) and x>0 for x in vals+[at]) or vals[0]>vals[1] or not 0<=now-at<=2:return False
            q=Quote(at,now,*vals)
            with self.lock:
                dest=self.book if source=="binance" else self.delta
                if dest[asset] is not None and q.at<dest[asset].at:return False
                dest[asset]=q
                wake=now-self.last_wake[asset]>=SIGNAL_INTERVAL
                if wake:self.last_wake[asset]=now
            if wake:
                self.events[asset].set()
                h=self.snapshot(asset,now);live=h.get("latest_live")
                raw=raw_action(asset,h,0)
                self.trace.record(asset,"production_signal",raw,"current_bbo" if live else "unsynchronized",live)
            return True
        except (KeyError,ValueError,TypeError,OverflowError,RuntimeError,AttributeError):return False
    def snapshot(self,asset,now):
        with self.lock:b,d=self.book[asset],self.delta[asset]
        live=SPECS[asset][0].live_signal(b,d,now)
        return dict(latest_live=live,connected=dict(binance_book=b is not None,delta=d is not None),loop_age_s=0.,
            binance_book_age_s=now-b.at if b else None,market=dict(quote_age_s=now-d.at if d else None))
    def clear(self,source,asset=None):
        with self.lock:
            if source=="binance":self.book[asset]=None
            else:
                self.delta={a:None for a in SPECS};self.delta_endpoint=None
        for a in ([asset] if source=="binance" else SPECS):
            self.events[a].set();self.trace.record(a,"production_signal","HOLD","feed_disconnected")
    def run(self,source,asset=None):
        endpoints=(BINANCE[asset],) if source=="binance" else DELTA
        n=0;delay=1.
        while not self.stop.is_set():
            ws=None
            try:
                ws=websocket.create_connection(endpoints[n],timeout=6)
                if source=="delta":
                    ws.send(json.dumps(dict(type="subscribe",payload=dict(channels=[dict(name="ob_l1",symbols=["BTCUSD","ETHUSD"])]))))
                    with self.lock:self.delta_endpoint=("local_relay" if n<2 else "production_public")
                last=time.monotonic()
                while not self.stop.is_set():
                    msg=ws.recv()
                    if not msg:break
                    try:obj=json.loads(msg)
                    except (ValueError,TypeError):continue
                    if self.accept(source,obj,time.time(),asset):
                        last=time.monotonic();delay=1.
                    if time.monotonic()-last>8:raise RuntimeError("no_valid_quote")
            except Exception as exc:
                for a in ([asset] if source=="binance" else SPECS):
                    self.trace.record(a,"feed","HOLD",source+"_"+type(exc).__name__)
                if getattr(exc,"status_code",None) in (403,429):delay=max(delay,30.)
            finally:
                self.clear(source,asset)
                if ws:
                    try:ws.close(timeout=1)
                    except Exception:pass
            n=(n+1)%len(endpoints);self.stop.wait(delay);delay=min(30.,delay*2)

def raw_action(asset,health,size):
    s=health.get("latest_live")
    if not s:return "HOLD"
    return SPECS[asset][0].action((size>0)-(size<0),s["long_spread"],s["short_spread"])

class ReadCache:
    """Fresh from request start, never completion. Wake after mutations without
    queueing polls or relaxing the two-second ownership gate."""
    def __init__(self):
        self.lock=threading.Lock();self.value=None;self.error=None;self.wake=threading.Event()
        self.successes=0;self.failures=0;self.last_latency_ms=None;self.max_latency_ms=0.;self.last_error=None
    def publish(self,started,finished,value):
        with self.lock:
            self.value=(started,finished,value);self.error=None
            self.successes+=1;self.last_latency_ms=round(max(0,finished-started)*1000,3)
            self.max_latency_ms=max(self.max_latency_ms,self.last_latency_ms)
    def invalidate(self,error):
        with self.lock:self.value=None;self.error=error;self.last_error=error;self.failures+=1
    def refresh(self):
        self.wake.set()
    def get(self,now,after=0.):
        with self.lock:r=self.value
        return r if r and r[0]>after and 0<=now-r[0]<=MAX_READ_AGE and r[0]<=r[1]<=now else None
    def metrics(self):
        with self.lock:return dict(successful_reads=self.successes,failed_reads=self.failures,last_read_ms=self.last_latency_ms,max_read_ms=self.max_latency_ms,last_read_error=self.last_error)
    def run(self,stop,read):
        delay=READ_INTERVAL
        while not stop.is_set():
            self.wake.clear()
            try:
                started=time.time();began=time.monotonic();value=read();self.publish(started,time.time(),value)
                delay=max(.05,READ_INTERVAL-(time.monotonic()-began))
                # A new order or reconciliation invalidates the prior read.
                # Keep a short floor even if multiple wakes coalesce.
                if self.wake.wait(delay):stop.wait(.05)
            except Exception as exc:
                reason=getattr(exc,"reason",type(exc).__name__)
                if reason not in ("HTTP_429","HTTP_500","HTTP_502","HTTP_503","HTTP_504","DEMO_READ_TIMEOUT_OR_NETWORK"):reason=type(exc).__name__
                self.invalidate(reason)
                delay=min(8.,max(1.5,delay*2))
                if reason=="HTTP_429":delay=max(8.,delay)
                # Wakeups must not bypass failure/rate-limit backoff.
                stop.wait(delay)

class ConcurrentAccountReader:
    """Position and open-order GETs use separate sessions in parallel.
    Old read freshness limits are unchanged; never combine cached old results."""
    def __init__(self,position_client,orders_client,position_fn,orders_fn,pid):
        self.position_client=position_client;self.orders_client=orders_client
        self.position_fn=position_fn;self.orders_fn=orders_fn;self.pid=pid
        self.pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix="demo-account-read")
        self.session=self
    def read(self):
        a=self.pool.submit(self.position_fn,self.position_client,self.pid)
        b=self.pool.submit(self.orders_fn,self.orders_client,self.pid)
        # Finish both reads even if one fails so sessions are never reused concurrently.
        try:return a.result(),b.result()
        finally:
            for f in (a,b):
                try:f.result()
                except Exception:pass
    def close(self):
        self.pool.shutdown(wait=True)
        self.position_client.session.close();self.orders_client.session.close()

def wallet_available(api):
    rows=[r for r in api.wallet().get("result",[]) if r.get("asset_symbol")=="USD"]
    if len(rows)!=1:raise SafetyError("wallet_schema")
    value=float(rows[0]["available_balance"])
    if not math.isfinite(value) or value<0:raise SafetyError("wallet_balance_invalid")
    return value

class WalletBudget:
    """Conservative reservations across independent writers, including unknown
    POST outcomes. Keep reservation until verified flat; actual exchange balance
    may also deduct active margin, intentionally erring on the safe side."""
    def __init__(self,cache):
        self.cache=cache;self.lock=threading.Lock();self.reserved={};self.after=0.
    def restore(self,asset):
        with self.lock:self.reserved[asset]=CAPITAL_PER_LANE
    def reserve(self,asset,need,now):
        with self.lock:
            r=self.cache.get(now,self.after)
            if not r:return "wallet_snapshot_stale"
            if asset in self.reserved:return "margin_already_reserved"
            if not math.isfinite(need) or need<=0 or need>CAPITAL_PER_LANE or r[2]-sum(self.reserved.values())<need:return "insufficient_available_margin"
            self.reserved[asset]=need
            return None
    def release(self,asset,now):
        with self.lock:
            if asset in self.reserved:
                self.reserved.pop(asset);self.after=max(self.after,now);self.cache.refresh()
    def ready(self,now):
        with self.lock:return self.cache.get(now,self.after) is not None

class FastLane:
    """One instrument owns all mutations to its journal and private API session.
    Background readers use a distinct, read-only call path/session. Existing
    reconciliation and native protection checks remain authoritative.
    """
    def __init__(self,lane,account,budget,signals,quotes,trace,stop):
        self.lane=lane;self.asset=lane.asset;self.account=account;self.budget=budget
        self.signals=signals;self.quotes=quotes;self.trace=trace;self.stop=stop
        self.after=0.;self.checked=None;self.ready=False;self.size=0;self.pending=False
        self.last_eval=0.;self.last_submit_ms=None;self.last_signal_ms=None
        self.sync()
        if self.size or self.pending:self.budget.restore(self.asset)
    def sync(self):
        self.size=(self.lane.get("active") or {}).get("size",0)
        self.pending=bool(self.lane.pending())
    def status(self,status,action="HOLD",live=None,**data):
        self.lane.status=status;self.trace.state(self.asset,status)
        self.trace.record(self.asset,"decision",action,status,live,**data)
    def tick(self):
        l=self.lane;a=self.asset;now=time.time();self.last_eval=now
        h=self.signals.snapshot(a,now);live=h.get("latest_live")
        raw=raw_action(a,h,self.size)
        auto=bool(getattr(l,"can_recover",lambda:False)())
        if l.blocked and not auto and not (l.blocked=="flat_without_reconciled_exit" and self.size and not self.pending):
            if not self.size and not self.pending and l.blocked in ("liquidation_verified","external_close_verified","exchange_forced_exit_verified","protective_stop_unverified"):
                self.budget.release(a,now)
            self.status("halted",raw,live);return
        if self.stop.is_set():return
        r=self.account.get(now,self.after)
        if r is None:
            self.ready=False;self.status("recovering" if auto or getattr(self.account,"error",None) else "account_snapshot_stale",raw,live,read_error=getattr(self.account,"error",None));return
        started,_,(p,orders)=r
        if self.checked!=started:
            self.ready=False;self.checked=started
            # Reconcile actual order and stop ownership only once per fresh read.
            self.trace.state(a,"reconciling_account")
            try:
                if l.blocked=="flat_without_reconciled_exit" and p["size"]!=0:
                    self.status("halted",raw,live);return
                if auto:
                    # Only attempt flat recovery with current public and wallet
                    # data; no entry decision is allowed on the recovery tick.
                    q,m=self.quotes.snapshot(a);current=time.time()
                    self.budget.release(a,current)
                    if live and q and m and 0<=current-q["timestamp"]<=2 and 0<=current-m[1]<=2 and self.budget.ready(current):
                        l.recover_emergency(p,orders,current)
                    else:l.recovery_reason="waiting_fresh_recovery_inputs"
                    self.ready=False
                else:self.ready=l.reconcile(p,orders,time.time())
            finally:
                self.sync()
                if not self.ready:
                    self.after=time.time()
                    # After a terminal transition, refresh immediately; avoid
                    # waking continuously while a slow reconciliation is pending.
                    if not self.pending:self.account.refresh()
            if not self.pending and not self.size and not p["size"] and not orders:
                self.budget.release(a,time.time())
            if not self.ready:
                self.status("recovering" if getattr(l,"can_recover",lambda:False)() or (not l.blocked and getattr(l,"recovery_reason",None)) else "halted" if l.blocked else "pending_reconciliation",raw,live);return
        if not self.ready or self.pending or l.blocked or p["size"]!=self.size:
            self.status("ownership_unverified",raw,live);return
        # A reconciliation GET or native stop action may have taken time.
        now=time.time();h=self.signals.snapshot(a,now);live=h.get("latest_live");raw=raw_action(a,h,self.size)
        self.last_eval=now
        if not live:self.status("waiting_production_signal");return
        if raw=="HOLD":self.status("monitoring");return
        q,m=self.quotes.snapshot(a)
        if not q or not 0<=now-q["timestamp"]<=2:self.status("waiting_demo_quote",raw,live);return
        if not m or not 0<=now-m[1]<=2:self.status("waiting_demo_mark",raw,live);return
        depth=q["ask_size"] if raw in ("OPEN_LONG","CLOSE_SHORT") else q["bid_size"]
        if depth<(abs(self.size) if self.size else LOTS):self.status("insufficient_demo_depth",raw,live,required_contracts=abs(self.size) if self.size else LOTS,available_depth=depth);return
        if decision(a,h,q,self.size,now)!=raw:
            self.status("execution_safety_rejected",raw,live);return
        # Re-read CURRENT data. Never consume a cached historical paper entry.
        now=time.time();h=self.signals.snapshot(a,now);live=h.get("latest_live")
        q,m=self.quotes.snapshot(a)
        r2=self.account.get(now,self.after)
        if r2 is None or (r2[0]!=started and not (self.size==0 and not self.pending and self.ready and p["size"]==0 and not orders and r2[2][0]["size"]==0 and not r2[2][1])):
            self.status("account_snapshot_changed",raw,live);return
        if self.stop.is_set() or not q or not m or not 0<=now-m[1]<=2 or decision(a,h,q,self.size,now)!=raw:
            self.status("signal_or_quote_changed",raw,live);return
        extra=None
        if not self.size:
            price=q["ask"] if raw=="OPEN_LONG" else q["bid"]
            notional=price*SPECS[a][2]*LOTS
            side="buy" if raw=="OPEN_LONG" else "sell"
            try:extra,protection=bounded_entry(a,q,m[0],side,LEVERAGE,float(l.product["maintenance_margin"]),l.tick)
            except ValueError:
                self.status("bounded_entry_unavailable",raw,live);return
            # Reserve using the adverse limit for buy orders, and never less
            # than observed ask for sells (margin can increase on better fills).
            notional=max(q["ask"],float(extra["limit_price"]))*SPECS[a][2]*LOTS
            if hasattr(l,"event"):l.event("provisional_protection","bounded_ioc_entry",critical=True,**protection)
            reason=self.budget.reserve(a,notional/LEVERAGE+notional*.002,now)
            if reason:self.status(reason,raw,live,required_margin=notional/LEVERAGE+notional*.002);return
        # No blocking REST reads in the entry/exit path. Persist the original
        # intent before the single POST, and reconcile before any new order.
        self.ready=False
        self.last_signal_ms=round((time.time()-live["signal_observed_at"])*1000,3)
        self.status("submitting",raw,live,signal_age_ms=self.last_signal_ms,demo_bid=q["bid"],demo_ask=q["ask"],demo_mark=m[0],contracts=abs(self.size) if self.size else LOTS,provisional_stop=scalar((extra or {}).get("bracket_stop_loss_price")),entry_limit=scalar((extra or {}).get("limit_price")))
        start=time.monotonic()
        try:
            l.submit(raw,self.size,extra)
            self.status("submitted",raw,live)
        except Exception as exc:
            self.status("submit_outcome_uncertain",raw,live,error=type(exc).__name__)
            raise
        finally:
            self.last_submit_ms=round((time.monotonic()-start)*1000,3)
            self.after=time.time();self.sync();self.account.refresh();self.budget.cache.refresh()
            if not self.size and not self.pending and not l.blocked:self.budget.release(a,self.after)
    def report(self):
        now=time.time();q,m=self.quotes.snapshot(self.asset)
        h=self.signals.snapshot(self.asset,now);r=self.account.get(now,self.after)
        return dict(status=self.lane.status,error=self.lane.error,owned_size=self.size,pending=self.pending,
            demo_quote_age=round(now-q["timestamp"],3) if q else None,
            demo_mark_age=round(now-m[1],3) if m else None,actual_fills_verified=False,
            live_signal_ready=h.get("latest_live") is not None,
            account_snapshot_age_s=round(now-r[0],3) if r else None,
            wallet_ready=self.budget.ready(now),last_evaluation_at=self.last_eval,
            last_signal_age_ms=self.last_signal_ms,last_submit_ms=self.last_submit_ms,
            account_read_error=getattr(self.account,"error",None),wallet_read_error=self.budget.cache.error,
            account_read_metrics=self.account.metrics(),wallet_read_metrics=self.budget.cache.metrics(),risk_warning=getattr(self.lane,"risk_warning",None),last_failure=getattr(self.lane,"last_failure",None),recovery_reason=getattr(self.lane,"recovery_reason",None),
            **(self.signals.metrics(self.asset,now) if hasattr(self.signals,"metrics") else {}))

def lane_worker(lane_factory,read_factory,asset,budget,signals,quotes,trace,stop,reports):
    """All DB access stays inside the owner thread; no shared write session."""
    l=None;reader=None;read_thread=None
    try:
        l=lane_factory(asset);read,reader=read_factory(asset,l.pid)
        cache=ReadCache();read_thread=threading.Thread(target=cache.run,args=(stop,read),daemon=True);read_thread.start()
        worker=FastLane(l,cache,budget,signals,quotes,trace,stop)
        event=signals.events[asset]
        while not stop.is_set():
            # Clear before evaluating so arrivals during tick remain signaled.
            event.clear()
            try:
                worker.tick()
                if not l.blocked:l.error=None
            except Exception as exc:
                if hasattr(l,"event"):l.event("worker_failure","tick_exception",**error_detail(exc))
                l.error=type(exc).__name__;worker.ready=False;worker.after=time.time();worker.sync()
                h=signals.snapshot(asset,time.time())
                worker.status("pending_reconciliation" if worker.pending else "degraded",raw_action(asset,h,worker.size),h.get("latest_live"),error=l.error)
            reports[asset]=worker.report()
            event.wait(SIGNAL_INTERVAL)
    except Exception as exc:
        reports[asset]=dict(status="worker_failed",error=type(exc).__name__,owned_size=None,pending=True,
            demo_quote_age=None,actual_fills_verified=False,live_signal_ready=False,account_snapshot_age_s=None,wallet_ready=False,last_evaluation_at=time.time())
        # Unknown local exposure must block other new entries.
        budget.restore(asset);trace.record(asset,"worker","ERROR","worker_failed",error=type(exc).__name__)
    finally:
        if l:
            l.j.db.close();l.api.session.close()
        if reader and (read_thread is None or not read_thread.is_alive()):reader.session.close()
