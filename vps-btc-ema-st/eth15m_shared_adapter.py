"""Opt-in ETH paper variants on the already running original paper feed.
No new socket, REST client, candle fetch or process. Independent locked journals.
"""
import fcntl,math,time
from pathlib import Path
from eth15m_exit_variants import Lane,IDS

class SharedVariants:
    def __init__(self,bot):
        assert bot.cfg.asset=="ETH" and bot.cfg.mode=="demo" and not bot.cfg.trading and bot.cfg.futures_paper
        assert bot.strategy_profile=="legacy_15m" and bot.strategy_bar_seconds==900
        root=Path(bot.cfg.state_dir).resolve().parent
        assert root.name=="demo" and Path(bot.cfg.state_dir).name=="ETH_futures_paper15m"
        assert bot.product["symbol"]=="ETHUSD" and math.isclose(bot.tick,.05) and math.isclose(bot.value,.01)
        self.lock=(root/".eth15m-exit-variants.lock").open("a")
        fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.lanes=[Lane(root,id,bot.tick,bot.value) for id in IDS]
        self.errors={};self.disabled=set()
        # Never enter an already processed historical bar when adding lanes.
        bar=bot.db.get("processed_bar")
        for lane in self.lanes:
            if lane.bar is None and bar is not None:
                lane.bar=bar;lane.db.set("processed_bar",bar)
        print("ETH_SHARED_VARIANTS_INITIALIZED",flush=True)
    @staticmethod
    def quote(snapshot):
        if not snapshot:return None
        last,mark,q=snapshot;now=time.time()
        # Use only the original validated production quotes, never synthesize
        # an executable price. REST fallback has a single ticker timestamp.
        try:
            if not 0<=now-float(q["timestamp"])<=4:return None
            if q.get("transport")=="websocket":
                if not 0<=now-float(q["book_timestamp"])<=7:return None
                if not 0<=now-float(q["last_timestamp"])<=10:return None
            elif q.get("transport") not in ("rest","rest_fallback"):return None
            if not all(math.isfinite(float(q[k])) and q[k]>0 for k in ("bid","ask","bid_size","ask_size")) or q["bid"]>q["ask"]:return None
        except (KeyError,TypeError,ValueError):return None
        return last,mark,q
    def call(self,lane,fn,*args):
        try:
            fn(*args)
            self.errors.pop(lane.profile,None)
        except Exception as e:
            # Fail closed on new entries after a journal/logic fault. Continue
            # attempting protective exits after reloading durable state.
            self.disabled.add(lane.profile)
            self.errors[lane.profile]=type(e).__name__
            try:
                lane.p=lane.db.get("paper_position")
                lane.wallet=float(lane.db.get("paper_wallet"))
                lane.bar=lane.db.get("processed_bar")
                lane.db.event("ERROR","shared_variant_fault",category=type(e).__name__)
            except Exception:pass
    def observe(self,snapshot):
        q=self.quote(snapshot)
        if not q:return
        for lane in self.lanes:
            if lane.p:self.call(lane,lane.observe,*q,time.time())
    def on_bar(self,frame,f,last,mark,q):
        snap=self.quote((last,mark,q))
        if not snap:return
        bar=int(frame.index[-1].timestamp());x=f.iloc[-1];previous=int(f.iloc[-2]["dir"]);direction=int(x["dir"])
        s=None
        if all(math.isfinite(float(x[k])) for k in ("ema","atr14","atr_ratio","volume_ratio")) and x.atr_ratio>=1 and x.volume_ratio>=1.5:
            side="buy" if direction==previous==-1 and x.low<=x.ema and x.close>x.ema else "sell" if direction==previous==1 and x.high>=x.ema and x.close<x.ema else None
            if side:s=dict(bar_ts=bar,side=side,signal_close=float(x.close),atr14=float(x.atr14),atr_ratio=float(x.atr_ratio),volume_ratio=float(x.volume_ratio))
        for lane in self.lanes:
            # Faulted variants can still exit positions, but cannot re-enter.
            self.call(lane,lane.on_bar,bar,None if lane.profile in self.disabled else s,previous,direction,*snap,time.time())
    def heartbeat(self,snapshot,closed):
        snap=self.quote(snapshot)
        now=time.time()
        for lane in self.lanes:
            reason="VARIANT_FAULT_ENTRY_DISABLED" if lane.profile in self.disabled else "PAPER_QUOTE_UNAVAILABLE" if not snap else "PAPER_EXIT_DEPTH_INSUFFICIENT" if lane.p and lane.p.get("pending_exit") else "CANDLE_NOT_CURRENT" if lane.bar is None or lane.bar<closed else None
            self.call(lane,lane.heartbeat,snap,now,reason)

def attach(bot):
    """Only invoked by the explicitly opted-in original ETH paper unit."""
    if not hasattr(bot,"_eth_shared_variants"):bot._eth_shared_variants=SharedVariants(bot)
    return bot._eth_shared_variants
