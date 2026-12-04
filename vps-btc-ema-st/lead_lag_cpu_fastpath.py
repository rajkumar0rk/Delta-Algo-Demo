"""Memoize only position presence in the single-writer Lead-Lag journal.

No position contents are cached. SQLite total_changes invalidates the memo on
every local write, including entries, exits, funding and cursor changes.
Never consult the memo inside a transaction. The service holds writer.lock;
dashboard and audit connections are strictly read-only.
"""
class PositionPresence:
    def __init__(self,ledger):
        self.ledger=ledger
        self.generation=None
        self.values={}
    def has_position(self,lane):
        db=self.ledger.db
        if db.in_transaction:
            return self.ledger.lane(lane)["state"]["position"] is not None
        generation=db.total_changes
        if generation!=self.generation:
            self.values.clear()
            self.generation=generation
        if lane not in self.values:
            self.values[lane]=self.ledger.lane(lane)["state"]["position"] is not None
        return self.values[lane]

def patch_runner(source):
    """Strict, idempotent patch of the actual pinned BTC/ETH source."""
    if "self.position_presence=PositionPresence(self.ledger)" in source:return source
    replacements=[
        ("from rsi_version_c_runner import TradeReorder","from rsi_version_c_runner import TradeReorder\nfrom lead_lag_cpu_fastpath import PositionPresence"),
        ("LeadLagLedger(path/\"lead_lag.sqlite3\",time.time())","LeadLagLedger(path/\"lead_lag.sqlite3\",time.time())\n        self.position_presence=PositionPresence(self.ledger)"),
        ("from lead_lag import CANDLE,LIVE,LANES,CONFIG,Close,DeltaMinutes,LeadLagLedger,close_signal,live_signal","from lead_lag import CANDLE,LIVE,LANES,CONFIG,Close,DeltaMinutes,LeadLagLedger,close_signal,live_signal,action"),
        ("from eth_lead_lag import CANDLE,LIVE,LANES,CONFIG,Close,DeltaMinutes,LeadLagLedger,close_signal,live_signal","from eth_lead_lag import CANDLE,LIVE,LANES,CONFIG,Close,DeltaMinutes,LeadLagLedger,close_signal,live_signal,action"),
        ("            for id in LANES:\n                # The second advance","            for id in LANES:\n                if not self.position_presence.has_position(id):continue\n                # The second advance"),
        ('p=self.ledger.lane(LIVE)["state"]["position"]\n                if p or now-self.last_live_reject>=1:', 'p=self.position_presence.has_position(LIVE)\n                if p or (now-self.last_live_reject>=1 and action(0,live["long_spread"],live["short_spread"])!="HOLD"):'),
    ]
    if sum(source.count(a) for a,b in replacements[2:4])!=1:raise ValueError("unknown Lead-Lag import")
    for i,(a,b) in enumerate(replacements):
        n=source.count(a)
        if i in (2,3) and n==0:continue
        if n!=1:raise ValueError("pinned source mismatch "+str(i))
        source=source.replace(a,b,1)
    compile(source,"lead_lag_service.py","exec")
    return source

def patch_dashboard(js,compare):
    """Bound only read-only UI work; no feed/strategy polling changes."""
    # Live status is still fetched immediately on manual refresh or visibility.
    old='setInterval(()=>{if(!document.hidden)refresh()},15000);'
    new='setInterval(()=>{if(!document.hidden)refresh()},30000);'
    if js.count(old)==1:js=js.replace(old,new)
    elif js.count(new)!=1:raise ValueError("unknown dashboard refresh")
    # Two requests in flight instead of a burst of all 31 journal reads.
    a='const result=await Promise.all(model.lanes.map(async s=>{'
    b='''const lanes=model.lanes.slice(),result=new Array(lanes.length);let cursor=0;
  const worker=async()=>{while(cursor<lanes.length){
   const i=cursor++,s=lanes[i];
   if(view!=="compare")return;
   result[i]=await (async()=>{'''
    c='''  }));
  if(view!=="compare")return;'''
    d='''   })();
  }};
  await Promise.all([worker(),worker()]);
  if(view!=="compare"||result.some(x=>!x)||result.filter(Boolean).length!==lanes.length)return;'''
    if compare.count(a)==1 and compare.count(c)==1:
        compare=compare.replace(a,b).replace(c,d)
    elif "await Promise.all([worker(),worker()]);" not in compare:raise ValueError("unknown compare renderer")
    return js,compare
