"""Causal quote-fill evidence for the existing paper journal; not a venue fill.
Missing/stale/insufficient-depth data stays unknown; no estimated spread.
"""
import math,json,time,threading
from collections import deque
from public_market import _timestamp
from runtime_safety import executable_shadow

class QuoteEvidence:
    def __init__(self,symbol,max_age=2.0):
        self.symbol=symbol;self.max_age=max_age;self.rows=deque(maxlen=256)
        self.lock=threading.Lock();self.accepted=0;self.last_received=0.
    def accept(self,msg,now):
        try:
            if msg.get("type")!="ob_l1" or msg.get("sy")!=self.symbol:return False
            at=_timestamp(msg["ts"])
            bid,ask,bq,aq=(float(msg[k]) for k in ("bp","ap","bs","as"))
            if not all(math.isfinite(x) and x>0 for x in (bid,ask,bq,aq)) or bid>ask or not 0<=now-at<=self.max_age:return False
            with self.lock:
                self.rows.append(dict(at=at,observed_at=now,bid=bid,ask=ask,bid_size=bq,ask_size=aq))
                self.accepted+=1;self.last_received=now
            return True
        except (TypeError,ValueError,KeyError,RuntimeError):return False
    def at(self,stamp,now,side,contracts,entry):
        if side not in (-1,1) or not isinstance(contracts,(int,float)) or contracts<=0:return None
        with self.lock:
            eligible=[r for r in self.rows if 0<=stamp-r["at"]<=self.max_age and r["observed_at"]<=now]
        if not eligible:return None
        q=max(eligible,key=lambda x:x["at"])
        buying=(side==1)==entry
        if q["ask_size" if buying else "bid_size"]<contracts:return None
        return dict(q)
    def latest_exit_quote(self,side,contracts,now):
        if side not in (-1,1) or not isinstance(contracts,(int,float)) or not math.isfinite(contracts) or contracts<=0:return None
        with self.lock:
            eligible=[r for r in self.rows if 0<=now-r["at"]<=self.max_age and r["at"]<=r["observed_at"]<=now]
        if not eligible:return None
        row=max(eligible,key=lambda r:r["at"])
        if row["bid_size" if side==1 else "ask_size"]<contracts:return None
        return dict(row)

    def annotate(self,engine,now):
        if not getattr(engine,"paper",False):return
        account=engine.state.get("paper_account") or {};cfg=account.get("config") or {}
        qty=cfg.get("quantity_btc",cfg.get("quantity_eth"));contracts=cfg.get("contracts")
        for ev in engine.events:
            kind=ev.get("kind")
            if kind not in ("entry","trade_closed") or "quote_evidence" in ev:continue
            side=ev.get("side")
            if kind=="entry":
                quote=self.at(ev["entry_at"],now,side,contracts,True)
                engine.state["quote_shadow_entry"]=dict(entry_at=ev["entry_at"],quote=quote)
                ev["quote_evidence"]=dict(status="observed_l1" if quote else "unavailable",entry_quote=quote)
            else:
                prev=engine.state.pop("quote_shadow_entry",None) or {}
                start=prev.get("quote") if prev.get("entry_at")==ev.get("entry_at") else None
                end=self.at(ev["exit_at"],now,side,contracts,False)
                evidence=dict(status="unavailable",entry_quote=start,exit_quote=end)
                if start and end and qty:
                    evidence.update(executable_shadow(side,ev["entry"],ev["exit"],start["bid"],start["ask"],end["bid"],end["ask"],qty))
                    evidence["status"]="observed_l1_comparison"
                    evidence["actual_fill_verified"]=False
                ev["quote_evidence"]=evidence

    def status(self,now=None):
        now=time.time() if now is None else now
        with self.lock:
            return dict(quote_evidence_samples=self.accepted,quote_evidence_age_s=round(now-self.last_received,3) if self.last_received else None)

class QuoteEvidenceWorker:
    """Separate local-only quote subscriber. Never affects the trade stream."""
    def __init__(self,symbol,websocket):
        self.evidence=QuoteEvidence(symbol);self.websocket=websocket
        self.stop=threading.Event();self.thread=threading.Thread(target=self.run,daemon=True,name="paper-quote-evidence")
    def start(self):self.thread.start()
    def close(self):self.stop.set();self.thread.join(3)
    def run(self):
        urls=("ws://127.0.0.1:8771/ws","ws://127.0.0.1:8770/ws")
        import os
        if os.environ.get("DELTA_PAPER_GAP_QUOTE_STOP")=="1":urls+=("wss://public-socket.india.delta.exchange",)
        index=0
        while not self.stop.is_set():
            ws=None
            try:
                ws=self.websocket.create_connection(urls[index],timeout=3)
                ws.send(json.dumps({"type":"subscribe","payload":{"channels":[{"name":"ob_l1","symbols":[self.evidence.symbol]}]}}))
                ws.settimeout(1)
                last=time.monotonic()
                while not self.stop.is_set():
                    try:
                        raw=ws.recv()
                        if not raw:break
                        if self.evidence.accept(json.loads(raw),time.time()):last=time.monotonic()
                    except self.websocket.WebSocketTimeoutException:pass
                    if time.monotonic()-last>10:break
            except Exception:pass
            finally:
                with self.evidence.lock:self.evidence.rows.clear();self.evidence.last_received=0.
                if ws:
                    try:ws.close(timeout=1)
                    except Exception:pass
            index=(index+1)%len(urls)
            self.stop.wait(1)
