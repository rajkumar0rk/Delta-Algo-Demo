"""Optional receive-time stop protection for paper lanes only.
The already active stop is eligible, not a speculative trailing update.
Never replay an entry, infer a missed fill, or modify real orders.
"""
import math

def immediate_stop(engine,runner,price,at,now):
    if not getattr(engine,"paper",False):raise ValueError("paper only")
    p=engine.state.get("position")
    if not p or not all(math.isfinite(v) for v in (price,at,now)) or price<=0:return False
    if not 0<=now-at<=5 or at<max(p["entry_at"],getattr(runner,"last_ts",0)):return False
    if p["side"]*(price-p["stop"])>0:return False
    reason="trailing_sl" if p["trail_active"] else "fee_protection" if p["fee_active"] else "initial_sl"
    # A receive-time fill is explicitly not the reordered historical model.
    engine.close(price,at,reason)
    engine.gap()
    runner.risk_hold_until=max(getattr(runner,"risk_hold_until",0),int(at//60)*60+60)
    runner.busy=True
    engine.event("receive_time_stop",at=at,observed_at=now,reason=reason,entry_hold_until=runner.risk_hold_until)
    if getattr(runner,'quote_evidence',None):runner.quote_evidence.annotate(engine,now)
    runner.journal.save(engine)
    return True
