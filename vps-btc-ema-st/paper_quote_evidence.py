"""Causal quote-fill evidence for the existing paper journal; not a venue fill.
Missing/stale/insufficient-depth data stays unknown; no estimated spread.
"""
import math
from collections import deque
from public_market import _timestamp
from runtime_safety import executable_shadow

class QuoteEvidence:
    def __init__(self,symbol,max_age=2.0):
        self.symbol=symbol;self.max_age=max_age;self.rows=deque(maxlen=4096)
    def accept(self,msg,now):
        try:
            if msg.get("type")!="ob_l1" or msg.get("sy")!=self.symbol:return False
            at=_timestamp(msg["ts"])
            bid,ask,bq,aq=(float(msg[k]) for k in ("bp","ap","bs","as"))
            if not all(math.isfinite(x) and x>0 for x in (bid,ask,bq,aq)) or bid>ask or not 0<=now-at<=self.max_age:return False
            self.rows.append(dict(at=at,observed_at=now,bid=bid,ask=ask,bid_size=bq,ask_size=aq))
            return True
        except (TypeError,ValueError,KeyError,RuntimeError):return False
    def at(self,stamp,now,side,contracts,entry):
        if side not in (-1,1) or not isinstance(contracts,(int,float)) or contracts<=0:return None
        eligible=[r for r in self.rows if 0<=stamp-r["at"]<=self.max_age and r["observed_at"]<=now]
        if not eligible:return None
        q=max(eligible,key=lambda x:x["at"])
        buying=(side==1)==entry
        if q["ask_size" if buying else "bid_size"]<contracts:return None
        return dict(q)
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
