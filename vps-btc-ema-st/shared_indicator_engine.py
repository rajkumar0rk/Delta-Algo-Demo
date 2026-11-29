"""Shared, causal candle/indicator pipeline for shadow comparison.
Separate normal/D warmup profiles preserve frozen EMA seed lengths.
No invented empty-minute bars or retroactive signals.
"""
from dataclasses import asdict
from rsi_version_c import Bar
from rsi_version_c_runner import Indicators as Normal,TradeReorder
from btc_rsi_d_runner import Indicators as Swing

class SharedIndicators:
    def __init__(self,asset,history15,history60,partial,cutoff=None):
        if asset not in ("BTC","ETH") or len(history60)<1024 or len(history15)<256:raise ValueError("insufficient verified history")
        self.normal=Normal(history15[-256:],history60[-256:],partial,asset,True)
        self.swing=Swing(history15[-256:],history60[-1024:],partial,asset,True)
        self.cutoff=cutoff;self.current=None;self.last=None;self.valid=True;self.reorder=TradeReorder()
        self.snapshot=None
    def invalidate(self):
        self.valid=False;self.current=None;self.snapshot=None
    def trade(self,price,at):
        if not self.valid:return None
        minute=int(at//60)*60
        if self.last is not None and at<self.last:
            self.invalidate();return None
        self.last=at
        b=self.current
        if b is None:
            if self.cutoff is not None and minute!=self.cutoff:
                self.invalidate();return None
            self.current=Bar(minute,price,price,price,price);return None
        if b.ts==minute:
            self.current=Bar(minute,b.o,max(b.h,price),min(b.l,price),price);return None
        if minute!=b.ts+60:
            self.invalidate();return None
        try:
            n=self.normal.close(b);s=self.swing.close(b)
        except ValueError:
            self.invalidate();return None
        def clean(v):return {k:asdict(x) if isinstance(x,Bar) else x for k,x in v.items()}
        self.snapshot=dict(end=minute,bar=asdict(b),normal=clean(n),swing=clean(s))
        self.current=Bar(minute,price,price,price,price)
        return self.snapshot
