"""Retirement runtime profile. Frozen strategy modules and journals are unchanged."""
import re
RETIRED=frozenset(["BTC-OI-EXPANSION-R6-FROZEN","BTC-LEAD-LAG-1M","BTC-FLOW-REVERSAL-R19-FROZEN","BTC-FLOW-REVERSAL-R23-FROZEN","ETH-OI-EXPANSION-R6-FROZEN","ETH-LEAD-LAG-1M","ETH-FLOW-REVERSAL-R19-FROZEN","ETH-FLOW-REVERSAL-R23-FROZEN","ETH-OI-RETEST-R8-FROZEN","XAUT-OI-RETEST-R8-FROZEN","XAUT-FLOW-REVERSAL-R23-FROZEN","BTC-OI-EXPANSION-R6-RSI","BTC_futures_paper15m","BTC_futures","ETH_futures"])

def patch_lead_b_only(source,asset):
    """Patch the pinned, already shared-signal-enabled paper runner. Preserve
    the L1 strategy formula and paper fills; retire the candle-only sidecar.
    Publish threshold transitions in the BBO receive path before ledger I/O."""
    if asset not in ("BTC","ETH"):raise ValueError("asset")
    if "retired_a_profile_v12" in source:return source
    def replace(a,b):
        nonlocal source
        if source.count(a)!=1:raise ValueError("lead_patch_anchor:"+a[:60])
        source=source.replace(a,b,1)
    if "self.signal_publisher=LeadLagSignalPublisher(" not in source:raise ValueError("missing_shared_publisher")
    replace("    async def stream(self,name,urls,channels=None):",'''    # retired_a_profile_v12
    def publish_current_bbo(self):
        now=time.time();quote=self.market.quote
        live=live_signal(self.bquote,quote,now) if self.connected["binance_book"] and self.connected["delta"] else None
        if live:
            long,short=live["long_spread"],live["short_spread"]
            from '''+("lead_lag" if asset=="BTC" else "eth_lead_lag")+''' import action
            signature=tuple(action(side,long,short) for side in (-1,0,1))
        else:signature=None
        previous=getattr(self,"_published_signature",None)
        if signature!=previous or now-getattr(self,"_published_at",0.)>=.05:
            self._published_signature=signature;self._published_at=now
            self.signal_publisher.publish(live,self.bquote,quote,self.connected,now)
        return live

    async def stream(self,name,urls,channels=None):''')
    replace("                            if q:self.bquote=q","                            if q:\n                                self.bquote=q\n                                self.publish_current_bbo()")
    replace("                            else:self.market.accept(obj,now)","                            else:\n                                self.market.accept(obj,now)\n                                if obj.get('type')=='ob_l1':self.publish_current_bbo()")
    replace('                elif name=="delta":self.reset_delta()','                elif name=="delta":self.reset_delta()\n                if name in ("binance_book","delta"):self.publish_current_bbo()')
    # Keep only B in the paper decision/protection loop. Old A journal is
    # immutable history, including any open hypothetical position.
    replace("            for id in LANES:","            for id in (LIVE,):")
    start=source.index("            pair=close_signal(")
    end=source.index("            self.last_live=live",start)
    source=source[:start]+"            live=self.publish_current_bbo()\n"+source[end:]
    replace("            self.signal_publisher.publish(live,self.bquote,quote,self.connected,now)\n            # Evaluate","            # Evaluate")
    # Remove candle stream and trade subscription, not the shared public hub.
    replace('asyncio.create_task(s.stream("binance_kline",(BINANCE_KLINE,))),','')
    replace('dict(name="trades",symbols=["'+asset+'USD"]),','')
    # Stop presenting retired paper A in health while retaining its DB rows.
    replace("        now=time.time();d=self.ledger.report()","        now=time.time();d=self.ledger.report()\n        d['lanes']=[l for l in d['lanes'] if l['id']==LIVE]\n        d['positions']=sum(bool(l.get('position')) for l in d['lanes'])")
    replace("        if lane not in LANES:raise web.HTTPBadRequest()","        if lane!=LIVE:raise web.HTTPBadRequest()")
    compile(source,"retired_lead_publisher.py","exec")
    return source

def patch_single_group(source):
    old="len(LANES)<2"
    if source.count(old)!=1:raise ValueError("group_minimum_anchor")
    result=source.replace(old,"len(LANES)<1",1);compile(result,"grouped_l2_runner.py","exec");return result

def patch_xaut(source):
    old='p.add_argument("--state-dir",type=Path,required=True);a=p.parse_args()'
    if source.count(old)!=1:raise ValueError("xaut_arg_anchor")
    source=source.replace(old,'p.add_argument("--state-dir",type=Path,required=True);p.add_argument("--lanes",nargs="+",required=True);a=p.parse_args()\n    selected=tuple((i,e) for i,e in LANES if i in a.lanes)\n    if len(selected)!=len(set(a.lanes)) or not selected:raise ValueError("invalid XAUT lanes")',1)
    old="        for id,cls in LANES:"
    if source.count(old)!=1:raise ValueError("xaut_loop_anchor")
    source=source.replace(old,"        for id,cls in selected:",1);compile(source,"xaut_l2_runner.py","exec");return source
