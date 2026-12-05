"""Single dedicated Demo subaccount service for BTC/ETH Lead-Lag B.
Reads existing production signal services; obtains executable Demo BBO and mark
from a single public Demo WS. Only owner loop can write orders. Fail closed on
unknown intent, unexpected exposure or foreign order. Never touches live API.
"""
import argparse,fcntl,json,math,os,signal,threading,time,urllib.request,uuid
from pathlib import Path
import websocket
from lead_lag_demo_orders import *
from preliq import estimate_liquidation,pre_liq_stop,reported_liquidation,stop_crossed
from lead_lag_demo_protection import demo_provisional_stop,bounded_entry
from public_market import _timestamp
from lead_lag_demo_fast import ReadCache,WalletBudget,Trace,wallet_available,lane_worker,SIGNAL_INTERVAL,ConcurrentAccountReader,raw_action
from lead_lag_shared_signal import SharedSignals
from lead_lag_exit_recovery import actual_liquidation,flat_exit_evidence,save_exit
from lead_lag_failure_log import FailureLog,LoggedDemoSession,error_detail,position_fields,order_fields,scalar
from lead_lag_auto_recovery import (COOLDOWN_S,PROBE_INTERVAL_S,REQUIRED_PROBES,REPEAT_WINDOW_S,transient_lookup,transient_risk,reviewed_legacy_exit,reviewed_stop_defect,closed_pair_evidence,save_recovery)
from delta import DeltaReadUnavailable,DeltaOrderNotFound
from lead_lag_poll import PollDelta

WS="wss://socket-ind-pub.testnet.deltaex.org"

class Quotes:
    def __init__(self):
        self.lock=threading.Lock();self.quotes={};self.marks={};self.stop=threading.Event()
    def accept(self,msg,now):
        try:
            asset=msg["sy"].removeprefix("MARK:").removesuffix("USD")
            if asset not in SPECS:return
            at=_timestamp(msg["ts"])
            if not 0<=now-at<=2:return
            if msg["type"]=="ob_l1" and msg["sy"]==asset+"USD":
                bid,ask,bsz,asz=(float(msg[k]) for k in ("bp","ap","bs","as"))
                if not all(math.isfinite(x) and x>0 for x in (bid,ask,bsz,asz)) or bid>ask:return
                with self.lock:
                    if at>=self.quotes.get(asset,{}).get("timestamp",0):
                        self.quotes[asset]=dict(bid=bid,ask=ask,bid_size=bsz,ask_size=asz,timestamp=at)
            elif msg["type"]=="mark_price" and msg["sy"]=="MARK:"+asset+"USD":
                mark=float(msg["p"])
                if math.isfinite(mark) and mark>0:
                    with self.lock:
                        if at>=self.marks.get(asset,(0,0))[1]:self.marks[asset]=(mark,at)
        except (KeyError,ValueError,TypeError,AttributeError,RuntimeError):return
    def snapshot(self,asset):
        with self.lock:return self.quotes.get(asset),self.marks.get(asset)
    def run(self):
        delay=1
        while not self.stop.is_set():
            ws=None
            try:
                ws=websocket.create_connection(WS,timeout=6)
                ws.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"ob_l1","symbols":["BTCUSD","ETHUSD"]},{"name":"mark_price","symbols":["MARK:BTCUSD","MARK:ETHUSD"]}]}}))
                while not self.stop.is_set():
                    raw=ws.recv()
                    if not raw:break
                    self.accept(json.loads(raw),time.time());delay=1
            except Exception:pass
            finally:
                with self.lock:self.quotes.clear();self.marks.clear()
                if ws:
                    try:ws.close(timeout=1)
                    except Exception:pass
            self.stop.wait(delay);delay=min(30,delay*2)

def position(api,pid):
    p=api.position(pid)
    if isinstance(p,list):
        if not p:return {"size":0}
        if len(p)!=1:raise SafetyError("position_schema")
        p=p[0]
    if not isinstance(p,dict) or "size" not in p:raise SafetyError("position_schema")
    n=float(p["size"])
    if not math.isfinite(n) or n!=int(n) or abs(n)>LOTS:raise SafetyError("unexpected_position_size")
    if n and int(p.get("product_id",pid))!=pid:raise SafetyError("wrong_product_position")
    return dict(p,size=int(n))

def active_orders(api,pid):
    rows=api.open_orders(pid)
    if not isinstance(rows,list) or any(int(o["product_id"])!=pid for o in rows):raise SafetyError("order_product_mismatch")
    return rows

def owned_stop(o,active,pid):
    return (int(o["product_id"])==pid and o.get("reduce_only") is True and
        o.get("side")==("sell" if active["size"]>0 else "buy") and
        o.get("stop_order_type")=="stop_loss_order" and o.get("stop_trigger_method")=="mark_price" and
        int(o["size"])==abs(active["size"]) and
        int(o["id"])==int(active["stop_id"]))

def get_order(api,cid,pid,payload):
    o=api.order_by_client_id(cid)
    if not isinstance(o,dict) or str(o.get("client_order_id"))!=cid or int(o["product_id"])!=pid or o["side"]!=payload["side"] or int(o["size"])!=int(payload["size"]):
        raise SafetyError("order_identity_mismatch")
    if o.get("state") not in ("closed","cancelled"):return None
    unfilled=int(o["unfilled_size"])
    if not 0<=unfilled<=int(payload["size"]):raise SafetyError("order_fill_size_invalid")
    return o,int(payload["size"])-unfilled

class Lane:
    def __init__(self,api,uid,asset,root,product,failure_log=None):
        self.api=api;self.asset=asset;self.root=root;self.product=product;self.pid=int(product["id"]);self.tick=float(product["tick_size"])
        self.j=IntentJournal(root/(asset+".sqlite3"),uid,self.pid)
        self.j.db.execute("CREATE TABLE IF NOT EXISTS lane_state(k TEXT PRIMARY KEY,v TEXT)")
        self.j.db.commit()
        self.status="starting";self.error=None;self.last_check=0;self.next_check=0;self.mark_provider=None
        self.failure_log=failure_log;self.last_failure=self.get("last_failure");self.risk_context={};self.blocked=self.get("halted");self.risk_warning=None;self.risk_checked=0.;self.risk_liq=None;self.risk_entry_cid=None;self.recovery_checked=0.;self.recovery_reason=None;self.auto_probe_at=0.;self.auto_probe_count=0;self.last_verified_risk_at=0.;self.error=self.blocked
        if reviewed_legacy_exit(self.asset,self.j.db,self.blocked,self.last_failure) and not self.get("auto_recovery"):
            with self.j.db:self.put("auto_recovery",dict(reason="reviewed_legacy_emergency_exit",eligible_at=time.time()+COOLDOWN_S))
        if reviewed_stop_defect(self.asset,self.j.db,self.blocked,self.last_failure) and not self.get("auto_recovery"):
            with self.j.db:self.put("auto_recovery",dict(reason="reviewed_stop_estimator_defect_v9",eligible_at=time.time()+COOLDOWN_S))
            self.event("recovery_started","reviewed_stop_estimator_defect_v9",critical=True,cooldown_s=COOLDOWN_S)
    def get(self,k):
        r=self.j.db.execute("SELECT v FROM lane_state WHERE k=?",(k,)).fetchone()
        return json.loads(r[0]) if r else None
    def put(self,k,v):
        self.j.db.execute("INSERT OR REPLACE INTO lane_state VALUES(?,?)",(k,json.dumps(v,allow_nan=False)))
    def event(self,event,reason,critical=False,**fields):
        if self.failure_log:self.failure_log.record(self.asset,event,reason,critical=critical,**fields)
    def halt(self,reason,**fields):
        self.last_failure=dict(at=time.time(),reason=reason,**fields)
        self.event("safety_halt",reason,critical=True,**fields)
        self.blocked=reason
        with self.j.db:self.put("halted",reason);self.put("last_failure",self.last_failure)
        self.status="halted";self.error=reason
    def can_recover(self):
        return bool(self.blocked=="protective_stop_unverified" and self.get("auto_recovery") and not self.get("active") and not self.pending())
    def recover_emergency(self,p,orders,now):
        if not self.can_recover():return False
        plan=self.get("auto_recovery");self.recovery_reason=plan["reason"]
        self.status="recovering"
        if p["size"] or orders:
            self.halt("foreign_position_or_orders_during_recovery",exchange_position=position_fields(p),open_order_count=len(orders));return False
        if now<plan["eligible_at"] or now-self.auto_probe_at<PROBE_INTERVAL_S:return False
        self.auto_probe_at=now
        try:
            # Fresh margined endpoint and per-product reads must agree on flat.
            rows=self.api.account_positions()
            if any(int(r.get("product_id",-1))==self.pid and float(r["size"])!=0 for r in rows):
                self.auto_probe_count=0;return False
            if position(self.api,self.pid)["size"] or active_orders(self.api,self.pid):
                self.auto_probe_count=0;return False
            if float(self.api.get_leverage(self.pid)["leverage"])!=LEVERAGE:raise SafetyError("recovery_leverage_mismatch")
            proof=closed_pair_evidence(self.api,self.pid,self.j.db,self.asset,self.root/"audit-order-cache.json")
            if self.j.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='auto_recovery_events'").fetchone():
                if self.j.db.execute("SELECT 1 FROM auto_recovery_events WHERE close_cid=?",(proof["close_cid"],)).fetchone():raise SafetyError("recovery_already_consumed")
                if self.j.db.execute("SELECT 1 FROM auto_recovery_events WHERE at>? LIMIT 1",(now-REPEAT_WINDOW_S,)).fetchone():raise SafetyError("recovery_repeat_circuit_breaker")
            self.auto_probe_count+=1
            if self.auto_probe_count<REQUIRED_PROBES:
                self.event("recovery_probe","verified_flat",consecutive=self.auto_probe_count);return False
            if position(self.api,self.pid)["size"] or active_orders(self.api,self.pid):raise SafetyError("recovery_exposure_changed")
        except (DeltaReadUnavailable,DeltaOrderNotFound) as exc:
            self.auto_probe_count=0;self.event("recovery_probe","read_retry",**error_detail(exc));return False
        except SafetyError as exc:
            self.auto_probe_count=0
            self.halt("auto_recovery_integrity_failure",**error_detail(exc));return False
        except Exception as exc:
            self.auto_probe_count=0;self.event("recovery_probe","verification_failed",**error_detail(exc));return False
        with self.j.db:
            save_recovery(self.j.db,proof,plan["reason"],now)
            self.put("auto_recovery",None);self.put("halted",None)
        self.blocked=None;self.error=None;self.risk_warning=None;self.recovery_reason=None
        self.status="reconciled";self.auto_probe_count=0
        self.event("auto_recovery","resumed_after_verified_exit",critical=True,reason_detail=plan["reason"],contracts=proof["contracts"])
        # Always wait for a new account snapshot before the next entry.
        return False
    def pending(self):
        rows=self.j.db.execute("SELECT cid,action,payload,created FROM intents WHERE status!='reconciled'").fetchall()
        if len(rows)>1:raise SafetyError("multiple_unresolved_intents")
        return rows[0] if rows else None
    def submit(self,action,size,extra=None):
        started=time.monotonic()
        self.event("order_submit",action,critical=True,contracts=abs(size) if size else LOTS,reduce_only=action.startswith("CLOSE"),order_type=(extra or {}).get("order_type","market_order"),entry_limit=scalar((extra or {}).get("limit_price")),requested_stop=scalar((extra or {}).get("bracket_stop_loss_price")))
        try:
            cid,result=self._submit(action,size,extra)
            self.event("order_response",action,critical=True,latency_ms=round((time.monotonic()-started)*1000,3),response=order_fields(result))
            return cid,result
        except Exception as exc:
            self.event("order_failure",action,critical=True,latency_ms=round((time.monotonic()-started)*1000,3),**error_detail(exc));raise
    def _submit(self,action,size,extra=None):
        if self.pending():raise SafetyError("unresolved_intent")
        if self.api.conf.base_url!=DEMO:raise SafetyError("demo_only")
        if action.startswith("OPEN"):
            return self.j.submit(self.api,self.pid,action,size,extra)
        if not size or action not in ("CLOSE_LONG","CLOSE_SHORT") or (action=="CLOSE_LONG")!=(size>0):raise SafetyError("close_ownership")
        cid="llb-"+uuid.uuid4().hex[:24]
        payload=dict(product_id=self.pid,size=abs(size),side="sell" if size>0 else "buy",order_type="market_order",reduce_only=True,client_order_id=cid)
        with self.j.db:self.j.db.execute("INSERT INTO intents VALUES(?,?,?,?,?)",(cid,action,json.dumps(payload),"submitted_or_unknown",time.time()))
        return cid,self.api.place_order(payload)
    def finish(self,cid,active):
        with self.j.db:
            self.put("active",active)
            self.j.db.execute("UPDATE intents SET status='reconciled' WHERE cid=?",(cid,))
    def recover_flat(self,active,orders,now):
        if orders:
            if len(orders)==1 and active.get("stop_id") and owned_stop(orders[0],active,self.pid):
                if position(self.api,self.pid)["size"]==0:self.api.cancel_order(self.pid,int(orders[0]["id"]))
            else:self.halt("foreign_order_after_external_exit")
            return False
        if now-self.recovery_checked<5:return False
        self.recovery_checked=now
        try:
            proof=flat_exit_evidence(self.api,self.pid,active,self.j.db,self.asset,self.root/"audit-order-cache.json")
            if position(self.api,self.pid)["size"] or active_orders(self.api,self.pid):raise SafetyError("flat_exit_changed")
        except Exception as exc:
            self.risk_warning="exit_evidence_"+type(exc).__name__
            self.event("reconciliation_failure","flat_exit_evidence",**error_detail(exc),local_contracts=active["size"],entry_price=active["entry"],exchange_contracts=0)
            return False
        reason=proof["reason"]
        blocked=None if reason=="native_stop_verified" else reason
        with self.j.db:
            save_exit(self.j.db,proof)
            self.put("active",None);self.put("halted",blocked)
            self.put("last_exit_reason",reason)
        self.event("exit_reconciled",reason,critical=True,contracts=proof["closed_size"],fill_count=len(proof["fills"]))
        self.blocked=blocked;self.error=blocked;self.risk_warning=None
        self.status="halted" if blocked else "reconciled"
        return False
    def repair_owned_stop(self,active,size,old,desired):
        """One durable, tighten-only PUT per owned entry. A timeout is an
        unknown outcome; fresh reads may verify it, but never retry the write.
        No cancel/recreate gap. No order can be submitted through this path."""
        if self.api.conf.base_url!=DEMO or self.mark_provider is None:return False
        if self.get("stop_amend_attempt") and self.get("stop_amend_attempt").get("entry_cid")==active["entry_cid"]:return False
        side="buy" if size>0 else "sell"
        try:
            mark=self.mark_provider()
            if not mark or not 0<=time.time()-mark[1]<=2 or stop_crossed(side,mark[0],desired):return False
            fresh=position(self.api,self.pid);orders=active_orders(self.api,self.pid)
            if fresh["size"]!=size or float(fresh["entry_price"])!=float(active["entry"]) or len(orders)!=1 or not owned_stop(orders[0],active,self.pid):return False
            stop=orders[0]
            if stop.get("state")!="pending" or int(stop["unfilled_size"])!=abs(size):return False
            old=float(stop["stop_price"])
            if (size>0 and old>=desired) or (size<0 and old<=desired):return True
            mark=self.mark_provider()
            if not mark or not 0<=time.time()-mark[1]<=2 or stop_crossed(side,mark[0],desired):return False
            with self.j.db:self.put("stop_amend_attempt",dict(entry_cid=active["entry_cid"],stop_id=active["stop_id"],old=old,desired=desired,at=time.time()))
            self.event("stop_amend_requested","tighten_to_actual_liquidation",critical=True,old_stop=old,required_stop=desired,contracts=size)
            try:self.api.edit_stop(self.pid,int(active["stop_id"]),desired)
            except Exception as exc:self.event("stop_amend_unknown","verify_without_retry",critical=True,**error_detail(exc))
            # Verify exchange position and exact native order, independently
            # of the PUT response. If uncertain, caller closes reduce-only.
            confirmed=position(self.api,self.pid);current=active_orders(self.api,self.pid)
            if confirmed["size"]!=size or float(confirmed["entry_price"])!=float(active["entry"]) or len(current)!=1 or not owned_stop(current[0],active,self.pid):return False
            o=current[0];price=float(o["stop_price"])
            if o.get("state")!="pending" or int(o["unfilled_size"])!=abs(size) or not math.isfinite(price) or price<=0:return False
            if not ((size>0 and price>=desired) or (size<0 and price<=desired)):return False
            mark=self.mark_provider()
            if not mark or not 0<=time.time()-mark[1]<=2 or stop_crossed(side,mark[0],price):return False
            self.event("stop_amend_verified","tightened_native_stop",critical=True,exchange_stop=price,required_stop=desired,contracts=size)
            # Invalidate risk cache: the next tick must recheck the actual stop.
            self.risk_checked=0.;self.risk_liq=None
            return True
        except Exception as exc:
            self.event("stop_amend_failed","verification_failed",critical=True,**error_detail(exc));return False
    def reconcile(self,p,orders,now):
        active=self.get("active");row=self.pending()
        size=p["size"]
        if row:
            cid,action,raw,created=row;payload=json.loads(raw)
            try:result=get_order(self.api,cid,self.pid,payload)
            except Exception as exc:
                self.event("reconciliation_failure","order_lookup_failed",action=action,intent_age_s=round(now-created,3),**error_detail(exc))
                if transient_lookup(exc):
                    self.recovery_reason="awaiting_original_order_evidence";self.status="recovering"
                elif isinstance(exc,SafetyError) or now-created>30:self.halt("unresolved_exchange_order",action=action,**error_detail(exc))
                return False
            if result is None:
                self.recovery_reason="awaiting_terminal_order_state";self.status="recovering"
                return False
            self.recovery_reason=None
            o,filled=result
            if action.startswith("OPEN"):
                sign=1 if payload["side"]=="buy" else -1
                if size!=sign*filled:
                    if now-created>30:self.halt("entry_fill_position_mismatch",exchange_contracts=size,expected_contracts=sign*filled,filled=filled)
                    return False
                if not size:
                    if orders:self.halt("unexpected_order_after_unfilled_entry");return False
                    self.finish(cid,None);return False
                # Bracket belongs to the uniquely identified opening order.
                # No other position/order was present immediately before entry.
                if len(orders)!=1:
                    if now-created>12:
                        self.finish(cid,dict(size=size,entry=float(p["entry_price"]),stop_id=None,entry_cid=cid,emergency=True))
                    return False
                stop=orders[0]
                candidate=dict(size=size,entry=float(p["entry_price"]),stop_id=int(stop["id"]),entry_cid=cid,stop_price=float(payload["bracket_stop_loss_price"]))
                if not owned_stop(stop,candidate,self.pid):
                    # Opening fill and inventory are known, but stop ownership
                    # is not. Do not cancel foreign orders. Close only the
                    # reconciled owned position, retain a hard halt afterward.
                    self.finish(cid,dict(candidate,stop_id=None,emergency=True))
                    with self.j.db:self.put("halt_after_close","unverified_native_bracket")
                    self.event("risk_failure","unverified_native_bracket",critical=True,exchange_stop=order_fields(stop),exchange_position=position_fields(p))
                    self.submit("CLOSE_LONG" if size>0 else "CLOSE_SHORT",size);return False
                if abs(float(stop["stop_price"])-candidate["stop_price"])>self.tick/2:
                    self.event("bracket_price_changed","verify_actual_liquidation",critical=True,exchange_stop=order_fields(stop),requested_stop=candidate["stop_price"])
                if payload.get("time_in_force")=="ioc":
                    limit=float(payload["limit_price"]);entry=candidate["entry"]
                    if (sign>0 and entry>limit+1e-8) or (sign<0 and entry<limit-1e-8):
                        self.finish(cid,candidate)
                        with self.j.db:self.put("halt_after_close","entry_price_bound_violated")
                        self.event("risk_failure","entry_price_bound_violated",critical=True,entry_price=entry,entry_limit=limit)
                        self.submit("CLOSE_LONG" if size>0 else "CLOSE_SHORT",size);return False
                self.event("entry_reconciled",action,critical=True,filled=filled,entry_price=candidate["entry"],exchange_stop=order_fields(stop));self.finish(cid,candidate);return False
            if not active or payload["size"]!=abs(active["size"]):
                self.halt("close_journal_mismatch");return False
            expected=active["size"]-((1 if active["size"]>0 else -1)*filled)
            if size!=expected:
                if now-created>30:self.halt("exit_fill_position_mismatch",exchange_contracts=size,expected_contracts=expected,filled=filled)
                return False
            if size:
                self.halt("partial_or_unfilled_close",exchange_contracts=size,filled=filled,requested_contracts=payload["size"]);return False
            # Retain native stop until confirmed flat. Cancel only known owned stop.
            for o in orders:
                if active.get("stop_id") is None or not owned_stop(o,active,self.pid):
                    self.halt("foreign_order_after_close");return False
                self.api.cancel_order(self.pid,int(o["id"]))
                return False
            self.event("close_reconciled",action,critical=True,filled=filled,exchange_contracts=size,exchange_order=order_fields(o))
            halt_reason=self.get("halt_after_close")
            if halt_reason:
                with self.j.db:
                    self.put("active",None)
                    self.put("halt_after_close",None)
                    self.put("halted",halt_reason)
                    self.j.db.execute("UPDATE intents SET status='reconciled' WHERE cid=?",(cid,))
                if self.get("auto_recovery"):
                    with self.j.db:
                        plan=self.get("auto_recovery");plan["eligible_at"]=now+COOLDOWN_S;self.put("auto_recovery",plan)
                    self.recovery_reason=plan["reason"];self.status="recovering"
                    self.event("recovery_started",plan["reason"],critical=True,cooldown_s=COOLDOWN_S)
                else:
                    self.event("safety_halt",halt_reason,critical=True,context=self.last_failure);self.status="halted"
                self.blocked=halt_reason;self.error=halt_reason
            else:self.finish(cid,None)
            return False
        if active:
            if size==0:return self.recover_flat(active,orders,now)
            if size!=active["size"]:
                self.halt("owned_position_size_changed",expected_contracts=active["size"],exchange_contracts=size);return False
            if active.get("emergency") and not orders:
                self.submit("CLOSE_LONG" if size>0 else "CLOSE_SHORT",size)
                return False
            if len(orders)!=1 or not owned_stop(orders[0],active,self.pid):
                if not orders:
                    self.submit("CLOSE_LONG" if size>0 else "CLOSE_SHORT",size)
                else:self.halt("unowned_or_changed_stop")
                return False
            side="buy" if size>0 else "sell"
            if self.risk_entry_cid!=active["entry_cid"]:
                self.risk_entry_cid=active["entry_cid"];self.risk_checked=0.;self.risk_liq=None;self.risk_context={};self.last_verified_risk_at=0.
            if now-self.risk_checked>=5:
                self.risk_checked=now
                self.risk_context={}
                began=time.monotonic()
                try:
                    self.risk_liq=actual_liquidation(self.api,p,self.pid,active["entry"],side,self.risk_context)
                    self.risk_warning=None;self.last_verified_risk_at=now
                except Exception as exc:
                    self.risk_liq=None;self.risk_warning="liquidation_price_unverified"
                    self.risk_context.update(error_detail(exc))
                self.risk_context["latency_ms"]=round((time.monotonic()-began)*1000,3)
            desired=None;old=scalar(orders[0].get("stop_price"));failure_reason=None
            try:
                if self.risk_liq is None:raise ValueError("liquidation_price_unverified")
                desired=pre_liq_stop(side,self.risk_liq,1 if self.asset=="BTC" else .2,self.tick)
                old=float(orders[0]["stop_price"])
                safe=math.isfinite(old) and old>0 and ((size>0 and old>=desired) or (size<0 and old<=desired))
                if not safe:failure_reason="native_stop_outside_required_buffer" if math.isfinite(old) and old>0 else "native_stop_invalid"
            except (ValueError,TypeError,KeyError,OverflowError) as exc:
                safe=False;failure_reason="liquidation_evidence_unavailable" if self.risk_liq is None else "stop_calculation_failed"
                self.risk_context["calculation_error"]=error_detail(exc)
            if safe and now==self.risk_checked:
                self.event("protection_verified","actual_liquidation_buffer",critical=True,entry_price=active["entry"],actual_liquidation_price=self.risk_liq,required_stop=desired,exchange_stop=scalar(old),side=side,contracts=size)
            if not safe and failure_reason=="native_stop_outside_required_buffer" and desired is not None:
                if self.repair_owned_stop(active,size,old,desired):return False
            if not safe:
                recoverable=failure_reason=="liquidation_evidence_unavailable" and transient_risk(self.risk_context)
                context=dict(at=time.time(),recoverable=recoverable,reason=failure_reason,side=side,contracts=size,entry_price=active["entry"],actual_liquidation_price=self.risk_liq,required_stop=desired,exchange_stop=scalar(old),provisional_stop=scalar(active.get("stop_price")),buffer=1 if self.asset=="BTC" else .2,tick=self.tick,leverage=LEVERAGE,maintenance_margin_pct=scalar(self.product.get("maintenance_margin")),native_order=order_fields(orders[0]),liquidation_evidence=self.risk_context)
                self.last_failure=context
                self.event("risk_failure",failure_reason,critical=True,context=context)
                # A supplemental position endpoint can lag. Only the live
                # position confirms current size before reduce-only action.
                fresh=position(self.api,self.pid)
                if fresh["size"]!=size:return False
                with self.j.db:
                    self.put("last_failure",context);self.put("halt_after_close","protective_stop_unverified")
                    self.put("auto_recovery",dict(reason="temporary_liquidation_evidence_unavailable",eligible_at=now+COOLDOWN_S) if recoverable else None)
                self.submit("CLOSE_LONG" if size>0 else "CLOSE_SHORT",size)
                return False
        elif size or orders:
            self.halt("foreign_position_or_orders",exchange_position=position_fields(p),open_order_count=len(orders));return False
        self.recovery_reason=None
        return True
    def step(self,quotes,health,now):
        if self.blocked:return
        p=position(self.api,self.pid);orders=active_orders(self.api,self.pid)
        self.last_check=time.time()
        if not self.reconcile(p,orders,self.last_check):
            self.status="halted" if self.blocked else "reconciling";return
        q,mark=quotes.snapshot(self.asset)
        now=time.time()
        if not q or not mark or not 0<=now-mark[1]<=2 or not 0<=now-q["timestamp"]<=2:
            self.status="waiting_demo_quote";return
        size=p["size"];action=decision(self.asset,health,q,size,now)
        if action=="HOLD":self.status="monitoring";return
        if size:
            self.submit(action,size);self.status="reconciling";return
        # Shared $100 account; no compounding and fixed five lots. Actual
        # available USD margin plus fee reserve must cover this order.
        w=self.api.wallet()
        rows=[r for r in w.get("result",[]) if r.get("asset_symbol")=="USD"]
        if len(rows)!=1:self.status="waiting_wallet_schema";return
        avail=float(rows[0]["available_balance"]);price=q["ask"] if action=="OPEN_LONG" else q["bid"]
        notional=price*SPECS[self.asset][2]*LOTS
        if not math.isfinite(avail) or avail<notional/LEVERAGE+notional*.002:
            self.status="insufficient_available_margin";return
        side="buy" if action=="OPEN_LONG" else "sell"
        stop,protection=demo_provisional_stop(self.asset,price,mark[0],side,LEVERAGE,float(self.product["maintenance_margin"]),self.tick)
        self.event("provisional_protection","conservative_estimate",critical=True,**protection)
        q2,m2=quotes.snapshot(self.asset);now=time.time()
        if not q2 or not m2 or not 0<=now-m2[1]<=2 or decision(self.asset,health,q2,0,now)!=action:return
        if stop_crossed(side,m2[0],stop):return
        extra,_=bounded_entry(self.asset,q2,m2[0],side,LEVERAGE,float(self.product["maintenance_margin"]),self.tick)
        self.submit(action,0,extra)
        self.status="reconciling"

def signal_health(asset):
    try:
        with urllib.request.urlopen("http://127.0.0.1:"+str(SPECS[asset][1])+"/health",timeout=.8) as r:return json.load(r)
    except Exception:return {}

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--root",type=Path,required=True);ap.add_argument("--enable-demo-orders",action="store_true");args=ap.parse_args()
    if not args.enable_demo_orders:raise SafetyError("explicit_demo_enable_required")
    root=args.root.resolve();state=root/"shared/lead-lag-subaccount1";state.mkdir(mode=0o700,parents=True,exist_ok=True)
    os.umask(0o077)
    lock=open(state/"runner.lock","a");fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    creds=root/"shared/lane-env"
    failure_log=FailureLog(state)
    api,uid=private_credentials(creds/"multi_btc_a.env")
    api.session.close();api.session=LoggedDemoSession(failure_log,"SHARED")
    other,uid2=private_credentials(creds/"multi_btc_b.env")
    if str(other.account_identity()["user_id"])!=uid2:raise SafetyError("other_account_mismatch")
    other.session.close()
    manifest=json.loads((state/"ownership.json").read_text())
    verify_account(api,uid,str(manifest["main_uid"]),uid2)
    products={};locks=[]
    for asset in SPECS:
        p=product_spec(api,asset);products[asset]=p
        common=root/"shared/state/demo"/("account_"+uid+"_"+asset.lower()+"usd_runner.lock")
        common.parent.mkdir(parents=True,exist_ok=True)
        f=open(common,"a");fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);locks.append(f)
        lane=Lane(api,uid,asset,state,p)
        if not lane.get("active") and not lane.pending():
            if position(api,lane.pid)["size"] or active_orders(api,lane.pid):raise SafetyError("startup_foreign_exposure")
            lev=api.get_leverage(lane.pid)
            if float(lev["leverage"])!=LEVERAGE:api.set_leverage(lane.pid,LEVERAGE)
            if float(api.get_leverage(lane.pid)["leverage"])!=LEVERAGE:raise SafetyError("leverage_not_verified")
        lane.j.db.close()
    api.session.close()
    def client(asset="SHARED"):
        c,identity=private_credentials(creds/"multi_btc_a.env")
        c.session.close();c.session=LoggedDemoSession(failure_log,asset)
        try:
            if identity!=uid:raise SafetyError("credential_identity_changed")
            verify_account(c,uid,str(manifest["main_uid"]),uid2)
            return c
        except Exception:
            c.session.close();raise
    def lane_factory(asset):
        lane=Lane(client(asset),uid,asset,state,products[asset],failure_log)
        lane.mark_provider=lambda:quotes.snapshot(asset)[1]
        return lane
    def read_factory(asset,pid):
        c=client(asset)
        try:d=client(asset)
        except Exception:c.session.close();raise
        reader=ConcurrentAccountReader(PollDelta(c),PollDelta(d),position,active_orders,pid)
        return reader.read,reader
    stop=threading.Event()
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    signal.signal(signal.SIGINT,lambda *_:stop.set())
    failure_thread=threading.Thread(target=failure_log.run,args=(stop,),daemon=True);failure_thread.start()
    failure_log.record("SHARED","startup","failure_logging_ready",critical=True,revision=12,rotation_bytes=524288,retained_files_per_lane=3)
    trace=Trace(state/"decision-audit.jsonl")
    trace_thread=threading.Thread(target=trace.run,args=(stop,),daemon=True);trace_thread.start()
    quotes=Quotes();threading.Thread(target=quotes.run,daemon=True).start()
    signals=SharedSignals(stop,trace);signals.open()
    def audit_packet(asset,live):
        trace.record(asset,"production_signal",raw_action(asset,{"latest_live":live},0),"shared_paper_bbo" if live else "unsynchronized",live)
    signal_thread=threading.Thread(target=signals.run,args=(audit_packet,),name="shared-production-signals",daemon=True);signal_thread.start()
    wallet_client=PollDelta(client());wallet_cache=ReadCache();budget=WalletBudget(wallet_cache)
    # Reserve all unknown startup exposure before either worker can enter.
    for a in SPECS:budget.restore(a)
    def wallet_reader():
        try:wallet_cache.run(stop,lambda:wallet_available(wallet_client))
        finally:wallet_client.session.close()
    threading.Thread(target=wallet_reader,daemon=True).start()
    reports={};workers={}
    for a in SPECS:
        t=threading.Thread(target=lane_worker,args=(lane_factory,read_factory,a,budget,signals,quotes,trace,stop,reports),name="demo-"+a)
        workers[a]=t;t.start()
    try:
        while not stop.is_set():
            report={"at":time.time(),"mode":"demo","order_writing_enabled":True,"account":"Subaccount 1",
                "signal_source":"binance_delta_production_l1","demo_quote_role":"execution_safety_only",
                "signal_revision":12,"streaming_execution":True,"shared_signal_stream":True,"signal_receiver_alive":signal_thread.is_alive(),"signal_interval_ms":50,
                "account_read_interval_ms":750,"decision_audit_dropped":trace.dropped,"failure_log_dropped":failure_log.dropped,"failure_log_suppressed":failure_log.suppressed,"failure_log_alive":failure_thread.is_alive(),
                "delta_signal_transport":signals.delta_endpoint,"lanes":{}}
            for a,t in workers.items():
                r=dict(reports.get(a,dict(status="starting",error=None,owned_size=None,pending=True,demo_quote_age=None,actual_fills_verified=False)))
                r["worker_alive"]=t.is_alive();report["lanes"][a]=r
            tmp=state/"health.tmp";tmp.write_text(json.dumps(report,allow_nan=False));tmp.replace(state/"health.json")
            stop.wait(.5)
    finally:
        stop.set();quotes.stop.set()
        for t in workers.values():t.join()
        signal_thread.join(timeout=2)
        trace_thread.join(timeout=2)
        failure_thread.join(timeout=2)

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("DEMO_LEAD_LAG_START_FAILED",type(exc).__name__,flush=True)
        raise SystemExit(1)
