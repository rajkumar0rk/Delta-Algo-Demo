/* Delta Command V3. Progressive enhancements to the existing read-only dashboard.
   Reuses its selectors/data binding; no trading APIs or state mutation. */
"use strict";

const v3State={
  applied:{start:"",end:"",side:"all",outcome:"all",sort:"newest",search:""},
  ledgerRequest:0,
  perfCache:new Map(),
  perfLoading:new Set(),
  compareAt:0,compareLoading:false,
  incidentsAt:0,incidentsLoading:false,incidents:[],
  calendarMonth:null,
  overviewAsset:"all",overviewMode:"all",
  exportBusy:false,
};
const V3_NS="http://www.w3.org/2000/svg";
const v3Get=id=>document.getElementById(id);
const v3Text=(id,value)=>{const el=v3Get(id);if(el)el.textContent=String(value??"—")};
const v3Tag=(el,tag,value,clazz)=>{
 const child=document.createElement(tag);
 if(value!==undefined&&value!==null)child.textContent=String(value);
 if(clazz)child.className=clazz;
 el.append(child);
 return child;
};
const v3SafeNumber=n=>n==null||!Number.isFinite(Number(n))?null:Number(n);
const v3Date=(date)=>{
 const p=new Intl.DateTimeFormat("en-GB",{timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(date);
 const part=k=>p.find(x=>x.type===k)?.value||"";
 return part("year")+"-"+part("month")+"-"+part("day");
};
const v3TodayMonth=()=>v3Date(new Date()).slice(0,7);
const v3ReadPref=(key,def)=>{
 try{return localStorage.getItem("delta-v3-"+key)||def}catch{return def}
};
const v3WritePref=(key,value)=>{
 try{localStorage.setItem("delta-v3-"+key,String(value))}catch{/* preferences are optional */}
};
function v3Theme(mode){
 const t=mode==="light"?"light":"dark";
 document.documentElement.dataset.theme=t;
 const btn=v3Get("v3-theme-toggle");
 btn.textContent=t==="light"?"☾ Dark theme":"☀ Light theme";
 btn.setAttribute("aria-pressed",String(t==="light"));
 v3WritePref("theme",t);
}
function v3AlertBanner(){
 const dst=v3Get("v3-overview-alert");dst.replaceChildren();
 const flagged=model.lanes.filter(s=>s.state!=="healthy"&&!(s.state==="paused"&&!s.position&&!s.pending&&!s.exit_pending&&!s.halted));
 const msg=v3Tag(dst,"div",null,"v3-inline-alert"+(flagged.length?"":" ok"));
 const summary=v3Tag(msg,"div");
 v3Tag(summary,"strong",flagged.length?flagged.length+" strategy alert(s) require review":"All strategy bots reporting healthy");
 v3Tag(summary,"div",flagged.length?
   flagged.map(s=>s.asset+" "+s.timeframe+" "+s.market+" — "+s.state).join(" · "):
   "Systemd state and journal heartbeats agree. This does not verify exchange order safety.","v3-subnote");
 const btn=v3Tag(msg,"button","View incident center","v3-btn");
 btn.type="button";btn.addEventListener("click",()=>setView("incidents"));
}
function v3PositionMonitor(){
 const dst=v3Get("v3-positions");dst.replaceChildren();
 const positions=model.lanes.filter(s=>s.position);
 if(!positions.length){
  v3Tag(dst,"div","No bot-journaled open positions. Exchange account positions are not independently queried by this dashboard.","v3-empty");
  return;
 }
 for(const s of positions){
  const p=s.position,card=v3Tag(dst,"div",null,"v3-pos-card");
  const top=v3Tag(card,"div",null,"v3-pos-top");
  v3Tag(top,"strong",s.label);
  const state=v3Tag(top,"span",String(p.side||"OPEN").toUpperCase(),"badge "+(s.state==="healthy"?"healthy":"stale"));
  const grid=v3Tag(card,"div",null,"v3-pos-main");
  const items=[
   ["Contracts",p.contracts??p.size??p.qty],
   ["Entry",money(p.entry??p.entry_price??p.entry_underlying)],
   ["Journal stop",p.stop==null?"—":money(p.stop)],
   ["Mark",money(s.ticker?.mark)],
   ["Gross unrealized",s.unrealized_gross_mark_estimate_usd==null?"—":money(s.unrealized_gross_mark_estimate_usd,4)],
   ["Heartbeat",ago(s.heartbeat_age_seconds)]
  ];
  for(const [label,val] of items){
   const part=v3Tag(grid,"div");v3Tag(part,"small",label);
   v3Tag(part,"strong",val,label==="Gross unrealized"&&s.unrealized_gross_mark_estimate_usd!=null?
         tone(s.unrealized_gross_mark_estimate_usd):"");
  }
  v3Tag(card,"p",
    s.paper?"Paper simulation only. Position and profit values are modeled.":
    "From local bot journal; mark-to-market is gross estimate only, excludes fees/funding. Stop is NOT exchange-verified.",
    "v3-subnote");
  card.style.cursor="pointer";card.tabIndex=0;card.setAttribute("role","button");
  card.setAttribute("aria-label","Inspect "+s.label+" strategy details");
  const open=()=>{selected=s.id;syncSelectors();setView("strategies")};
  card.addEventListener("click",open);
  card.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();open()}});
 }
}
function v3FilterOverview(){
 const mode=v3State.overviewMode,asset=v3State.overviewAsset;
 for(const rootId of ["overview-exchange","overview-paper"]){
  const root=v3Get(rootId);
  for(const card of root.children){
   const name=card.getAttribute("aria-label")||"";
   const isPaper=rootId==="overview-paper";
   card.hidden=(asset!=="all"&&!name.includes(asset))||
               (mode==="demo"&&isPaper)||(mode==="paper"&&!isPaper);
  }
  const group=root.closest(".lane-grid")?.previousElementSibling;
  if(group)group.hidden=(mode==="demo"&&rootId==="overview-paper")||
                          (mode==="paper"&&rootId==="overview-exchange");
 }
}
function v3LogicPanel(){
 const s=lane(selected),dst=v3Get("v3-logic-content");
 if(!s||!dst)return;
 dst.replaceChildren();
 const grid=v3Tag(dst,"div",null,"v3-logic-grid");
 const left=v3Tag(grid,"div"),right=v3Tag(grid,"div");
 v3Tag(left,"h4","Entry conditions / profile");
 v3Tag(right,"h4","Exit and current journal");
 if(s.profile==="BTC-FLOW-REVERSAL-R23-FROZEN"){
  v3Tag(left,"p","Frozen R19 reversal with a causal middle-third volatility filter. Mean RV of the preceding twelve 5m windows, scheduled 5m observations, trailing 24h rank, at least 144 prior observations.");
  v3Tag(right,"p","Independent $100 wallet, 1 lot, 1× isolated. Every eligible base signal consumes the 3615s cooldown, even if rejected. 60-minute hold, 250ms depth-based execution, no SL/TP. Gap recovery and missing funding explicitly tracked.");
 }else if(s.profile==="BTC-FLOW-REVERSAL-R19-FROZEN"){
  v3Tag(left,"p","261 verified 15s samples; 10–14 dominant signed-volume buckets out of 20; net flow aligned with price impact ≥ historical nearest-rank P80. Enter opposite flow, spread ≤0.02%.");
  v3Tag(right,"p","60-minute hold, 250ms modeled latency, 3615s accepted-signal cooldown. No SL/TP/trailing. Gaps cancel entries and trigger recovery exits. Funding unknown when evidence missing.");
 }else if(s.profile==="BTC-OI-EXPANSION-R6-FROZEN"){
  v3Tag(left,"p","OI expansion ≥0.5%, prior 5M range breakout ≥0.05%, two 5M windows with at least 17 samples each. Max spread 0.02%.");
  v3Tag(right,"p","SL 0.5%; TP 1.5%; timeout 4h; 5m cooldown; gap recovery exit; 250ms modeled order latency. One lot, 1×, modeled funding.");
 }else if(s.profile?.startsWith("BTC-LEAD-LAG-")){
  v3Tag(left,"p","Binance BTCUSDT versus Delta BTCUSD: enter at ±100 points, exit at ±25. "+(s.profile==="BTC-LEAD-LAG-1M"?"Matched completed 1M candles.":"Synchronized executable quotes; experimental."));
  v3Tag(right,"p","Five fixed lots, 10× isolated, independent $100 paper wallet. No fixed SL/TP. Observed L1 fills, modeled fees and funding, USD/USDT parity assumed.");
 }else if(s.profile==="eth_rsi14_swing_chandelier_d"){
  v3Tag(left,"p","RSI14 80/20: original 1M breakout retest OR confirmed 15M swing breakout. Swing only: 4H EMA50, directional 50% body and prior three-bar range ≤2 prior ATR. First valid wins; original wins ties.");
  v3Tag(right,"p","4 entry ATR SL; fee protection at 3 entry ATR; Chandelier at 12 entry ATR; 3 current completed ATR rounded up to tick. No continuation exit or fixed TP. 0.05 ETH, 10× isolated, paper only.");
 }else if(s.profile?.startsWith("eth_rsi14_")){
  v3Tag(left,"p","Completed 15M RSI14 crosses 80/20; first opposite candle with depth ≥25%. Completed 1M breakout and first reclaim retest, both on correct side of completed 1H EMA50. RSI remains on favorable side of 50; next 1M open.");
  v3Tag(right,"p","4 entry ATR SL; fee protection at 3 entry ATR; trailing activation at 12 entry ATR. "+(s.profile==="eth_rsi14_chandelier"?"3 current ATR distance, never loosens.":"4 entry ATR distance.")+(s.profile==="eth_rsi14_continuation"?" Continuation failure exit after trailing activation.":"")+" Fixed five lots, 10× isolated, paper only.");
 }else if(s.profile==="btc_rsi14_swing_chandelier_d"){
  v3Tag(left,"p","RSI14 80/20: original 1M breakout retest OR confirmed 15M swing breakout. Swing only: 4H EMA50, directional 50% candle body and prior 3-bar range ≤2 prior ATR. First valid wins; original wins ties.");
  v3Tag(right,"p","1,000-point SL; fee protection at 750; Chandelier activates at 3,000; 3 × completed 15M ATR rounded up to tick. No continuation exit, no fixed TP. Five lots, 10× isolated, paper only.");
 }else if(s.profile==="rsi14_momentum_retest_c"||s.profile?.startsWith("btc_rsi14_")){
  v3Tag(left,"p","Completed 15M RSI14 crosses 80/20; first opposite candle with depth ≥25%. Completed 1M breakout and first reclaim retest, both on correct side of completed 1H EMA50. RSI remains on favorable side of 50; next 1M open.");
  v3Tag(right,"p","1,000-point SL; fee protection at 750; trailing activation at 3,000; "+(s.profile==="btc_rsi14_chandelier"?"3 × current completed 15M Wilder ATR distance, never loosens.":"1,000-point distance.")+(s.profile==="rsi14_momentum_retest_c"?" After activation, continuation exit on completed 15M close beyond prior candle extreme.":" No continuation exit.")+" Fixed five lots, 10× isolated, paper only.");
 }else if(s.mode==="futures_order"||s.execution==="futures_order"){
  v3Tag(left,"p","1H EMA20 pullback in the direction of Supertrend (ATR 10, multiplier 3).");
  v3Tag(left,"p","Long: bullish Supertrend (current and prior candle); EMA20 touched; candle closes above EMA20.");
  v3Tag(left,"p","Short: bearish Supertrend (current and prior candle); EMA20 touched; candle closes below EMA20.");
  v3Tag(right,"p","Entry is evaluated on completed 1H candles; no market order on intrabar EMA touches.");
  v3Tag(right,"p","Initial stop: 2 × ATR14 (may tighten for portfolio risk). Trailing: BTC 100 activation / 50 distance; ETH scaled. Opposite Supertrend flip closes positions.");
 }else{
  v3Tag(left,"p","Forward "+s.timeframe+" "+s.market+" paper strategy. Inspect its runtime configuration and recorded signal for exact settings.");
  v3Tag(left,"p","This view does not infer missing strategy filters from price action.");
  v3Tag(right,"p","Paper exits and fees are simulation results; no order is sent to Delta Demo.");
 }
 v3Tag(right,"p","Latest signal: "+(s.latest_signal?.side||"none")+" · "+(s.latest_signal?.bar_ts?timefmt(new Date(s.latest_signal.bar_ts*1000).toISOString()):"no completed candle"));
 const note=v3Tag(dst,"p","Runtime journal/profile reference only. This panel is not a TradingView backtest or independent order verification.","v3-subnote");
}
function v3CurrentFilters(){
 const lookup={start:"v3-date-start",end:"v3-date-end",side:"v3-side",outcome:"v3-outcome",sort:"v3-sort",search:"v3-search"};
 const val={};
 for(const [k,id] of Object.entries(lookup))val[k]=v3Get(id).value;
 return val;
}
function v3ApplyFilters(){
 const filters=v3CurrentFilters();
 if(filters.start&&filters.end&&filters.start>filters.end){
  v3Text("v3-ledger-source","Start date must be on or before end date.");return;
 }
 v3State.applied=filters;
 historyOffset=0;
 loadHistory();
}
function v3ToggleLedgerTools(){
 const enhanced=historyKind==="round_trips"||historyKind==="trades";
 v3Get("v3-ledger-tools").hidden=!enhanced;
 v3Get("v3-export-csv").disabled=v3State.exportBusy;
}
function v3LedgerParams(offset,limit){
 const p=new URLSearchParams({lane:selected,kind:historyKind,offset:String(offset),limit:String(limit)});
 for(const [key,value] of Object.entries(v3State.applied)){
  if(value)p.set(key,value);
 }
 return p;
}
function v3TradeRow(record,mode){
 if(mode==="round_trips"){
  return [
   timefmt(record.entry_time_utc),timefmt(record.closed_at_utc),selected.startsWith("BTC")?"BTCUSD":"ETHUSD",
   record.side==="buy"?"LONG":"SHORT",number(record.contracts),
   money(record.entry_price),money(record.exit_price),
   {text:money(record.gross_pnl_usd,4),numeric:record.gross_pnl_usd},
   money(record.commissions_usd,4),money(record.gst_usd,4),money(record.liquidation_charges_usd,4),
   {text:money(record.net_pnl_usd,4),numeric:record.net_pnl_usd}
  ];
 }
 return [timefmt(record.closed_at_utc),record.symbol,record.side?.toUpperCase(),number(record.contracts),
  money(record.entry_price),money(record.exit_price),
  {text:money(record.net_pnl_usd,4),numeric:record.net_pnl_usd},
  money(record.commissions_usd,4),money(record.gst_usd,4),record.reason];
}
function v3ShowTradeDetail(record,source,fromLane){
 const dlg=v3Get("v3-trade-dialog"),grid=v3Get("v3-trade-detail");
 grid.replaceChildren();
 v3Text("v3-trade-dialog-title",(fromLane||selected).replaceAll("_"," ")+" · "+
        (record.side==="buy"?"LONG":record.side==="sell"?"SHORT":String(record.side||"Closed trade")));
 const values=[
  ["Entry",timefmt(record.entry_time_utc)],["Closed",timefmt(record.closed_at_utc)],
  ["Contracts",number(record.contracts)],["Entry price",money(record.entry_price)],
  ["Exit price",money(record.exit_price)],
  ["Gross P&L",money(record.gross_pnl_usd,4)],
  ["Commission",money(record.commissions_usd,4)],["GST",money(record.gst_usd,4)],
  ["Liquidation charges",money(record.liquidation_charges_usd??0,4)],
  ["Estimated net P&L",money(record.net_pnl_usd,4)]
 ];
 if(record.reason)values.push(["Exit reason",record.reason]);
 if(record.market_data_source)values.push(["Market-data provenance",
   record.market_data_source==="mixed_legacy_demo_entry_production_exit"?
   "MIXED: legacy Demo entry + production public exit":record.market_data_source]);
 if(record.fill_count)values.push(["Exchange fills grouped",record.fill_count]);
 for(const [label,value] of values){
  const row=v3Tag(grid,"div",null,"row");v3Tag(row,"span",label);v3Tag(row,"b",value,
     label==="Estimated net P&L"?tone(record.net_pnl_usd):"");
 }
 v3Text("v3-trade-disclosure",source==="exchange_instrument_estimate"?
  "INSTRUMENT ESTIMATE · This trade is reconstructed from authenticated exchange fills and could include manual activity on the same symbol. Fees and liquidation charges are reported; GST is estimated. Funding and account adjustments are excluded. Journal event chronology is not proof of individual trade ownership.":
  "PAPER SIMULATION · Entry/exit and P&L were recorded by the forward paper engine. This was not an exchange order.");
 if(typeof dlg.showModal==="function")dlg.showModal();
 else dlg.setAttribute("open","");
}
async function v3LoadLedger(){
 if(view!=="ledger")return;
 const token=++v3State.ledgerRequest,mode=historyKind,fromLane=selected;
 v3ToggleLedgerTools();
 const source=v3Get("v3-ledger-source");
 source.textContent="Loading filtered completed trades…";
 try{
  const res=await fetch("/api/dashboard/v3/trades?"+v3LedgerParams(historyOffset,PAGE_SIZE),{cache:"no-store"});
  if(!res.ok)throw new Error("Unable to reconstruct completed trades (HTTP "+res.status+")");
  const data=await res.json();
  if(token!==v3State.ledgerRequest||view!=="ledger"||mode!==historyKind||fromLane!==selected)return;
  historyMore=data.more;historyCount=data.total;
  const columns=mode==="round_trips"?
   ["Entry (IST)","Exit (IST)","Instrument","Side","Lots","Avg entry","Avg exit","Gross P&L","Fees","Est. GST","Liq. charge","Est. net P&L"]:
   ["Closed (IST)","Contract","Side","Lots","Entry / ask","Exit / bid","Net P&L","Fees","GST","Exit reason"];
  renderTable(columns,data.rows.map(r=>v3TradeRow(r,mode)));
  const elements=[...v3Get("ledger-body").querySelectorAll("tr")];
  data.rows.forEach((rec,i)=>{
   const row=elements[i];if(!row)return;
   row.tabIndex=0;row.setAttribute("role","button");row.dataset.tradeRow="true";
   row.setAttribute("aria-label","Inspect completed trade "+(i+1));
   const open=()=>v3ShowTradeDetail(rec,data.source,fromLane);
   row.addEventListener("click",open);
   row.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();open()}});
  });
  v3Text("ledger-count",number(data.total)+" completed trades");
  v3Get("ledger-prev").disabled=historyOffset===0;
  v3Get("ledger-next").disabled=!historyMore;
  v3Text("ledger-page",(data.total?number(historyOffset+1):"0")+"–"+number(Math.min(historyOffset+PAGE_SIZE,data.total))+" / "+number(data.total));
  v3Text("ledger-note",data.source==="exchange_instrument_estimate"?
   "EXCHANGE-FILL ESTIMATE: complete position cycles from authenticated fills. Same-symbol manual trades may be included. Commission and liquidation fees are reported; GST is estimated at 18%. Funding/credits/transfers excluded; an incomplete fill history may omit earlier positions.":
   "PAPER SIMULATION: these entries came from the completed paper-trade ledger, not exchange orders.");
  source.textContent="Select any completed trade for its P&L breakdown. Filters apply to all matching historical trades before pagination. All times displayed in IST.";
 }catch(err){
  if(token!==v3State.ledgerRequest)return;
  renderTable(["History unavailable"],[[err.message]]);
  v3Text("ledger-count","—");
  source.textContent="No trade profit was inferred when ledger data could not be validated.";
 }
}
function v3CsvEscape(value){
 if(value==null)return "";
 let v=String(value);
 // Escape spreadsheet formulas embedded in text values, but preserve finite numeric fields.
 if(!Number.isFinite(Number(v))&&/^[\s]*[=+\-@\t\r]/.test(v))v="'"+v;
 return '"'+v.replaceAll('"','""')+'"';
}
async function v3Export(){
 if(v3State.exportBusy||view!=="ledger")return;
 v3State.exportBusy=true;v3ToggleLedgerTools();
 const kind=historyKind,fromLane=selected;
 const max=10000;
 try{
  let all=[],offset=0,more=true;
  while(more){
   if(all.length>=max)throw new Error("Export exceeds 10,000 records; refine filters first.");
   let url;
   if(kind==="round_trips"||kind==="trades"){
    const params=v3LedgerParams(offset,100);
    url="/api/dashboard/v3/trades?"+params;
   }else{
    const params=new URLSearchParams({lane:fromLane,kind,offset:String(offset),limit:"100"});
    url="/api/dashboard/history?"+params;
   }
   const res=await fetch(url,{cache:"no-store"});
   if(!res.ok)throw Error("CSV export API returned HTTP "+res.status);
   const j=await res.json();
   all=all.concat(j.rows);
   if(!j.rows.length)break;
   offset+=j.rows.length;more=Boolean(j.more);
  }
  if(!all.length)throw Error("There are no matching rows to export.");
  const fields=kind==="round_trips"?
   ["entry_time_utc","closed_at_utc","side","contracts","entry_price","exit_price","gross_pnl_usd","commissions_usd","gst_usd","liquidation_charges_usd","net_pnl_usd","attribution"]:
   kind==="trades"?
   ["entry_time_utc","closed_at_utc","symbol","side","contracts","entry_price","exit_price","gross_pnl_usd","commissions_usd","gst_usd","net_pnl_usd","reason"]:
   Object.keys(all[0]).filter(f=>f!=="details");
  const lines=[fields.map(v3CsvEscape).join(","),...all.map(r=>fields.map(f=>v3CsvEscape(r[f])).join(","))];
  const blob=new Blob(["\ufeff"+lines.join("\r\n")],{type:"text/csv;charset=utf-8"});
  const url=URL.createObjectURL(blob);
  const a=document.createElement("a");
  a.href=url;a.download="delta-demo-"+fromLane+"-"+kind+"-"+v3Date(new Date())+".csv";
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  v3Text("v3-ledger-source","Exported "+all.length+" rows. Exchange P&L estimates do not establish bot-only ownership.");
 }catch(e){
  v3Text("v3-ledger-source",e.message);
 }finally{
  v3State.exportBusy=false;v3ToggleLedgerTools();
 }
}
function v3Metric(root,label,value,hint,cls){
 const card=v3Tag(root,"div",null,"v3-metric");
 v3Tag(card,"div",label,"label");
 v3Tag(card,"div",value,"value "+(cls||""));
 v3Tag(card,"div",hint,"v3-subnote");
 return card;
}
function v3Svg(name,attrs={}){
 const e=document.createElementNS(V3_NS,name);
 for(const [k,v] of Object.entries(attrs))e.setAttribute(k,String(v));
 return e;
}
function v3Chart(series){
 const target=v3Get("v3-equity-chart");target.replaceChildren();
 const points=series.points||[];
 target.className="";
 if(!points.length){
  target.className="v3-empty";
  target.textContent="No completed trades yet. Cumulative P&L will appear after a recorded position closes.";
  return;
 }
 const w=850,h=245,left=54,right=18,top=17,bottom=34;
 const stride=Math.max(1,Math.ceil(points.length/350));
 const sample=points.filter((_,i)=>i%stride===0||i===points.length-1);
 const values=sample.map(x=>Number(x.cumulative_net));
 const mn=Math.min(0,...values),mx=Math.max(0,...values);
 const span=Math.max(1,mx-mn),min=mn-span*.15,max=mx+span*.15;
 const X=i=>left+i/(Math.max(1,sample.length-1))*(w-left-right);
 const Y=y=>top+(max-y)/(max-min)*(h-top-bottom);
 const svg=v3Svg("svg",{viewBox:"0 0 "+w+" "+h,role:"img","aria-label":"Cumulative completed-trade P&L chart","class":"v3-chart"});
 const title=v3Svg("title");title.textContent=series.basis+"; "+points.length+" completed trades";svg.append(title);
 for(let i=0;i<5;i++){
  const level=min+(max-min)*i/4;
  svg.append(v3Svg("line",{x1:left,x2:w-right,y1:Y(level),y2:Y(level),class:"v3-chart-grid"}));
  const tx=v3Svg("text",{x:4,y:Y(level)+3,class:"v3-chart-label"});tx.textContent=(level>=0?"+":"")+level.toFixed(2);
  svg.append(tx);
 }
 svg.append(v3Svg("line",{x1:left,x2:w-right,y1:Y(0),y2:Y(0),class:"v3-chart-zero"}));
 const path=sample.map((p,i)=>(i?"L":"M")+X(i).toFixed(2)+" "+Y(Number(p.cumulative_net)).toFixed(2)).join(" ");
 svg.append(v3Svg("path",{d:path,class:"v3-chart-line"}));
 svg.append(v3Svg("circle",{cx:X(sample.length-1),cy:Y(Number(sample.at(-1).cumulative_net)),r:4.5,fill:"var(--teal)"}));
 for(const [pos,idx,anchor] of [[left,0,"start"],[w-right,points.length-1,"end"]]){
  const tx=v3Svg("text",{x:pos,y:h-9,class:"v3-chart-label","text-anchor":anchor});
  tx.textContent=timefmt(points[idx].at).split(",")[0];svg.append(tx);
 }
 target.append(svg);
 v3Tag(target,"p",points.length>350?"Showing a sampled view of "+points.length+" completed trades (all included in calculations).":
  "Curve is based on completed trades, not intratrade mark-to-market equity.","v3-subnote");
}
function v3RenderCalendar(series){
 const root=v3Get("v3-profit-calendar");root.replaceChildren();
 const month=v3State.calendarMonth||v3TodayMonth();
 v3State.calendarMonth=month;
 const [y,m]=month.split("-").map(Number);
 const monthDate=new Date(Date.UTC(y,m-1,1));
 v3Text("v3-month-label",monthDate.toLocaleString("en-IN",{month:"long",year:"numeric",timeZone:"UTC"}));
 v3Get("v3-month-next").disabled=month>=v3TodayMonth();
 const byDay=new Map((series.daily||[]).map(x=>[x.date_ist,x]));
 for(const w of ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"])v3Tag(root,"div",w,"v3-weekday");
 const first=(monthDate.getUTCDay()+6)%7;
 for(let i=0;i<first;i++)v3Tag(root,"div",null,"v3-cal-blank");
 const days=new Date(Date.UTC(y,m,0)).getUTCDate();
 for(let d=1;d<=days;d++){
  const day=month+"-"+String(d).padStart(2,"0"),entry=byDay.get(day);
  const css=entry?entry.net_pnl_usd>0?"v3-day-win":entry.net_pnl_usd<0?"v3-day-loss":"v3-day-zero":"";
  const btn=v3Tag(root,"button",null,css);
  btn.type="button";btn.title=entry?day+" · "+money(entry.net_pnl_usd,2)+" · "+entry.trades+" completed":"No completed trades on "+day;
  btn.setAttribute("aria-label",btn.title);
  v3Tag(btn,"span",d,"v3-cal-number");
  if(entry)v3Tag(btn,"span",money(entry.net_pnl_usd,2),"v3-cal-pnl");
  btn.addEventListener("click",()=>{
   setView("ledger");
   v3Get("v3-date-start").value=day;v3Get("v3-date-end").value=day;
   v3Get("v3-side").value="all";v3Get("v3-outcome").value="all";v3Get("v3-search").value="";
   v3ApplyFilters();
  });
 }
}
async function v3LoadPerformance(force=false){
 if(view!=="performance"||!model)return;
 const id=selected,now=Date.now(),cached=v3State.perfCache.get(id);
 if(!force&&cached&&now-cached.time<20000){v3DrawPerformance(cached.data);return}
 if(v3State.perfLoading.has(id))return;
 v3State.perfLoading.add(id);
 try{
  const res=await fetch("/api/dashboard/v3/performance?lane="+encodeURIComponent(id),{cache:"no-store"});
  if(!res.ok)throw Error("Performance data unavailable (HTTP "+res.status+")");
  const data=await res.json();
  v3State.perfCache.set(id,{data,time:Date.now()});
  if(id===selected&&view==="performance")v3DrawPerformance(data);
 }catch(e){
  if(id===selected&&view==="performance"){
   v3Get("v3-perf-metrics").replaceChildren();
   const box=v3Get("v3-equity-chart");box.replaceChildren();box.className="v3-empty";box.textContent=e.message;
   v3Text("v3-perf-source","Incomplete journal data; results not fabricated.");
  }
 }finally{v3State.perfLoading.delete(id)}
}
function v3DrawPerformance(data){
 const src=lane(selected);
 const m=v3Get("v3-perf-metrics");m.replaceChildren();
 const s=data.summary;
 v3Metric(m,"Completed trades",number(s.trades),data.source==="paper_closed"?"Paper simulation":"Exchange instrument estimate");
 v3Metric(m,"Cumulative closed net",money(s.net_pnl_usd,4),data.funding_included?"Includes modeled funding":"Excludes funding",tone(s.net_pnl_usd));
 v3Metric(m,"Win rate",percent(s.win_rate_pct),"Completed trades only");
 v3Metric(m,"Max closed-trade drawdown",money(s.max_closed_drawdown_usd,4),"From cumulative closed P&L");
 v3Metric(m,"Average winning trade",money(s.avg_win_usd,4),"Profitable exits only","green");
 v3Metric(m,"Average losing trade",money(s.avg_loss_usd,4),"Loss exits only","red");
 v3Metric(m,"Profit factor",s.profit_factor==null?"—":number(s.profit_factor,3),
          s.profit_factor==null?"No realized losses to divide by":"Gross winning net ÷ absolute losing net");
 v3Metric(m,"Drawdown %",s.max_closed_drawdown_pct==null?"—":percent(s.max_closed_drawdown_pct),
          s.max_closed_drawdown_pct==null?"Not inferable from shared exchange equity":"Relative to initial paper wallet");
 v3Text("v3-perf-source",data.source==="exchange_instrument_estimate"?
  "Exchange instrument-level completed round trips · may contain manual same-symbol trades · not bot-only or account equity":
  "Recorded closed paper trades · synthetic results from an independent paper wallet");
 v3Get("v3-legacy-performance-details").hidden=true;
 v3Get("v3-legacy-monthly-table").hidden=true;
 v3Chart(data);v3RenderCalendar(data);
}
async function v3LoadCompare(force=false){
 if(view!=="compare"||!model||v3State.compareLoading)return;
 if(!force&&Date.now()-v3State.compareAt<45000)return;
 v3State.compareLoading=true;
 const dst=v3Get("v3-compare-body");dst.replaceChildren();
 const loading=v3Tag(dst,"tr");const cell=v3Tag(loading,"td","Loading strategy journals…");cell.colSpan=8;
 try{
  const result=await Promise.all(model.lanes.map(async s=>{
   if(s.configuration_error)return {lane:s,data:null};
   try{
    const r=await fetch("/api/dashboard/v3/performance?lane="+encodeURIComponent(s.id),{cache:"no-store"});
    if(!r.ok)throw Error("not available");
    return {lane:s,data:await r.json()};
   }catch{return {lane:s,data:null}}
  }));
  if(view!=="compare")return;
  dst.replaceChildren();
  for(const item of result){
   const s=item.lane,d=item.data?.summary, row=v3Tag(dst,"tr");
   row.tabIndex=0;row.setAttribute("role","button");row.setAttribute("aria-label","Open "+s.label);
   const cells=[
    s.label,s.paper?"Paper":"Demo estimate",s.state,
    d?number(d.trades):"—",
    d?money(d.net_pnl_usd,4):"—",
    d?percent(d.win_rate_pct):"—",
    d?.profit_factor!=null?number(d.profit_factor,3):"—",
    d?money(d.max_closed_drawdown_usd,4):"—",
   ];
   cells.forEach((v,i)=>v3Tag(row,"td",v,i===4&&d?tone(d.net_pnl_usd):""));
   const open=()=>{selected=s.id;syncSelectors();setView("performance")};
   row.addEventListener("click",open);
   row.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();open()}});
  }
  v3State.compareAt=Date.now();
 }finally{v3State.compareLoading=false}
}
function v3IncidentsRender(){
 const root=v3Get("v3-incidents-list");root.replaceChildren();
 const severity=v3Get("v3-incident-severity").value;
 const laneFilter=v3Get("v3-incident-lane").value;
 const rows=v3State.incidents.filter(x=>(severity==="all"||x.severity===severity)&&
                                           (laneFilter==="all"||x.lane===laneFilter));
 if(!rows.length){v3Tag(root,"div","No matching warning/error events in the available journal window.","v3-empty");return}
 for(const incident of rows.slice(0,80)){
  const card=v3Tag(root,"div",null,"v3-incident "+(incident.severity==="ERROR"?"error":"warn"));
  v3Tag(card,"div",timefmt(incident.time_utc),"v3-date");
  const mid=v3Tag(card,"div");
  v3Tag(mid,"strong",incident.label+" · "+incident.kind);
  const details=Object.entries(incident.details||{}).map(([k,v])=>k+": "+String(v)).join(" · ");
  v3Tag(mid,"p",details||"No additional safe details were recorded.");
  const right=v3Tag(card,"div",null,"v3-incident-state");
  v3Tag(right,"span",incident.severity==="ERROR"?"Error event":"Warning event");
  v3Tag(right,"div","Current: "+String(incident.lane_state||"unknown"));
 }
}
async function v3LoadIncidents(force=false){
 if(view!=="incidents"||!model||v3State.incidentsLoading)return;
 if(!force&&Date.now()-v3State.incidentsAt<20000){v3IncidentsRender();return}
 v3State.incidentsLoading=true;
 try{
  const res=await fetch("/api/dashboard/v3/incidents",{cache:"no-store"});
  if(!res.ok)throw Error("Incident journal unavailable: HTTP "+res.status);
  const j=await res.json();
  v3State.incidents=j.incidents||[];
  v3State.incidentsAt=Date.now();
  const root=v3Get("v3-incident-status");root.replaceChildren();
  const b=v3Tag(root,"div",null,"v3-inline-alert "+(j.current_alerts?"":"ok"));
  v3Tag(b,"strong",j.current_alerts?j.current_alerts+" current strategy health alerts":"No current service-health alerts");
  v3Tag(b,"span",v3State.incidents.length+" recent historical warning/error events","muted");
  v3IncidentsRender();
 }catch(e){
  const root=v3Get("v3-incidents-list");root.replaceChildren();v3Tag(root,"div",e.message,"v3-empty");
 }finally{v3State.incidentsLoading=false}
}
function v3UpdateStatus(){
 if(!model)return;
 const active=model.lanes.filter(s=>s.state==="healthy").length;
 const el=v3Get("v3-data-age");el.replaceChildren();
 v3Tag(el,"span",null,"v3-status-dot"+(active!==model.lanes.length?" warning":""));
 v3Tag(el,"span",active+"/"+model.lanes.length+" bots healthy · "+(paused?"updates paused":"live journal monitoring"));
}
function v3AfterRender(){
 if(!model)return;
 const select=v3Get("v3-incident-lane");
 if(select){
  for(const option of [...select.options])if(option.value!=="all"&&option.value!==""&&!model.lanes.some(l=>l.id===option.value))option.remove();
  for(const l of model.lanes)if(![...select.options].some(o=>o.value===l.id)){
   const o=document.createElement("option");o.value=l.id;o.textContent=l.label;select.append(o);
  }
 }
 v3UpdateStatus();
 if(view==="overview"){v3AlertBanner();v3PositionMonitor();v3FilterOverview()}
 if(view==="strategies")v3LogicPanel();
 if(view==="performance")v3LoadPerformance();
 if(view==="compare")v3LoadCompare();
 if(view==="incidents")v3LoadIncidents();
}
const v3OriginalRender=render;
render=function(){v3OriginalRender();v3AfterRender()};
const v3OriginalHistory=loadHistory;
loadHistory=async function(){
 if(view!=="ledger")return;
 v3ToggleLedgerTools();
 if(historyKind==="round_trips"||historyKind==="trades")return v3LoadLedger();
 ++v3State.ledgerRequest;
 return v3OriginalHistory();
};
v3Theme(v3ReadPref("theme","dark"));
v3Get("v3-theme-toggle").addEventListener("click",()=>{
 v3Theme(document.documentElement.dataset.theme==="dark"?"light":"dark");
});
v3State.overviewAsset=v3ReadPref("asset","all");
v3State.overviewMode=v3ReadPref("mode","all");
for(const [id,value,field,key] of [
 ["v3-asset-filter",v3State.overviewAsset,"overviewAsset","asset"],
 ["v3-mode-filter",v3State.overviewMode,"overviewMode","mode"]]){
 const select=v3Get(id);
 if([...select.options].some(o=>o.value===value))select.value=value;
 select.addEventListener("change",()=>{
  v3State[field]=select.value;
  v3WritePref(key,select.value);
  if(view==="overview")v3FilterOverview();
 });
}
v3Get("v3-apply-filters").addEventListener("click",v3ApplyFilters);
v3Get("v3-reset-filters").addEventListener("click",()=>{
 for(const id of ["v3-date-start","v3-date-end","v3-search"])v3Get(id).value="";
 for(const id of ["v3-side","v3-outcome"])v3Get(id).value="all";
 v3Get("v3-sort").value="newest";v3ApplyFilters();
});
v3Get("v3-search").addEventListener("keydown",e=>{if(e.key==="Enter")v3ApplyFilters()});
v3Get("v3-export-csv").addEventListener("click",v3Export);
v3Get("v3-trade-close").addEventListener("click",()=>v3Get("v3-trade-dialog").close());
v3Get("v3-trade-dialog").addEventListener("click",e=>{
 if(e.target===v3Get("v3-trade-dialog"))v3Get("v3-trade-dialog").close();
});
v3Get("v3-month-prev").addEventListener("click",()=>{
 const [y,m]=(v3State.calendarMonth||v3TodayMonth()).split("-").map(Number);
 v3State.calendarMonth=new Date(Date.UTC(y,m-2,1)).toISOString().slice(0,7);
 const data=v3State.perfCache.get(selected)?.data;if(data)v3RenderCalendar(data);
});
v3Get("v3-month-next").addEventListener("click",()=>{
 const [y,m]=(v3State.calendarMonth||v3TodayMonth()).split("-").map(Number);
 const next=new Date(Date.UTC(y,m,1)).toISOString().slice(0,7);
 if(next<=v3TodayMonth())v3State.calendarMonth=next;
 const data=v3State.perfCache.get(selected)?.data;if(data)v3RenderCalendar(data);
});
v3Get("v3-compare-refresh").addEventListener("click",()=>v3LoadCompare(true));
v3Get("v3-incidents-refresh").addEventListener("click",()=>v3LoadIncidents(true));
v3Get("v3-incident-lane").addEventListener("change",v3IncidentsRender);
v3Get("v3-incident-severity").addEventListener("change",v3IncidentsRender);
for(const el of model?.lanes||[]){/* model may not yet be loaded; selector populated on refresh below */}
for(const s of [
 ["BTC_futures","BTC · Futures 1H"],["ETH_futures","ETH · Futures 1H"],
 ["BTC_futures_paper15m","BTC · Futures 15M"],["ETH_futures_paper15m","ETH · Futures 15M"],
 ["BTC_options","BTC · Options 15M"],["ETH_options","ETH · Options 15M"],
 ["BTC_options_1h","BTC · Options 1H"],["ETH_options_1h","ETH · Options 1H"]]){
 const option=document.createElement("option");option.value=s[0];option.textContent=s[1];
 v3Get("v3-incident-lane").append(option);
}
v3State.calendarMonth=v3TodayMonth();
document.documentElement.dataset.dashboardV3="ready";
if(model)render();
