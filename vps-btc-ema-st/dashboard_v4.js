/* Delta Command V4: evidence-first, read-only operations UI.
   No trading endpoints, no order controls, no external fetch destinations. */
"use strict";

const v4State={
 selected:"BTC_futures",lastAssuranceAt:0,assurance:null,
 loadingAssurance:false,loadingTimeline:false,
 lastTimelineLane:null,lastTimelineAt:0,
 prefs:null,columnPrefs:null,columnFingerprint:null,
};
const v4El=id=>document.getElementById(id);
const v4Val=(x,fallback="Not verified")=>
 x===null||x===undefined||x===""||Number.isNaN(x)?fallback:String(x);
const v4Bool=v=>v===true?"Yes":v===false?"No":"Not verified";
function v4Read(key,fallback){
 try{
  const item=localStorage.getItem("delta-ops-v4-"+key);
  return item===null?fallback:JSON.parse(item);
 }catch{return fallback}
}
function v4Save(key,data){
 try{localStorage.setItem("delta-ops-v4-"+key,JSON.stringify(data))}catch{/* optional preference */}
}
function v4DefaultPrefs(){
 return {alert:true,positions:true,fleet:true,notes:true};
}
function v4ToggleOverview(){
 const prefs=v4State.prefs||v4DefaultPrefs();
 const panels={
  alert:["alert"],positions:["positions"],
  fleet:["fleet-header","fleet-demo-header","fleet-paper-header",
         "fleet-demo","fleet-paper"],
  notes:["notes"],
 };
 for(const [name,targets] of Object.entries(panels)){
  for(const key of targets){
   const el=document.querySelector('[data-v4-panel="'+key+'"]');
   if(el)el.hidden=!prefs[name];
  }
 }
 if(prefs.fleet&&typeof v3FilterOverview==="function"&&view==="overview")
  v3FilterOverview();
}
function v4InitPrefs(){
 const saved=v4Read("overview",null);
 v4State.prefs={...v4DefaultPrefs(),...(saved&&typeof saved==="object"?saved:{})};
 for(const key of ["alert","positions","fleet","notes"]){
  const input=v4El("v4-show-"+key);
  input.checked=v4State.prefs[key]!==false;
  input.addEventListener("change",()=>{
   v4State.prefs[key]=input.checked;
   v4Save("overview",v4State.prefs);
   if(view==="overview")v4ToggleOverview();
  });
 }
}
function v4ColumnKey(){
 return "columns_"+historyKind;
}
function v4Columns(){
 const table=v4El("ledger-head");
 if(!table)return;
 const headings=[...table.querySelectorAll("th")].map(x=>x.textContent.trim());
 if(!headings.length)return;
 const token=historyKind+"|"+headings.join("|");
 const stored=v4Read(v4ColumnKey(),{});
 const prefs=stored&&typeof stored==="object"?stored:{};
 const opts=v4El("v4-column-options");
 if(token!==v4State.columnFingerprint){
  opts.replaceChildren();
  headings.forEach((h,i)=>{
   const label=document.createElement("label"),checkbox=document.createElement("input");
   checkbox.type="checkbox";checkbox.checked=prefs[h]!==false;
   checkbox.setAttribute("aria-label","Show "+h+" column");
   checkbox.addEventListener("change",()=>{
    const all=[...opts.querySelectorAll('input[type="checkbox"]')];
    if(!all.some(x=>x.checked)){checkbox.checked=true;return}
    const next={};all.forEach((item,index)=>next[headings[index]]=item.checked);
    v4Save(v4ColumnKey(),next);
    v4ApplyColumns(headings,next);
   });
   label.append(checkbox,document.createTextNode(h));
   opts.append(label);
  });
  v4State.columnFingerprint=token;
 }
 v4ApplyColumns(headings,prefs);
}
function v4ApplyColumns(headings,prefs){
 const table=v4El("ledger-head")?.closest("table");
 if(!table)return;
 for(const row of table.querySelectorAll("tr")){
  const cells=[...row.children];
  if(cells.length!==headings.length)continue;
  cells.forEach((el,i)=>{
   el.classList.toggle("v4-hidden-col",prefs[headings[i]]===false);
  });
 }
}
function v4InitLane(){
 const sel=v4El("v4-assurance-lane");
 if(!model||sel.options.length)return;
 for(const lane of model.lanes){
  const opt=document.createElement("option");
  opt.value=lane.id;opt.textContent=lane.label+(lane.paper?" · Paper":" · Demo orders");
  sel.append(opt);
 }
 sel.value=v4State.selected;
}
function v4KpiList(id,items,note){
 const root=v4El(id);root.replaceChildren();
 for(const [key,value,cls] of items){
  const row=document.createElement("div");row.className="row";
  const label=document.createElement("span");label.textContent=key;
  const bold=document.createElement("b");bold.textContent=v4Val(value);
  if(cls)bold.className=cls;
  row.append(label,bold);root.append(row);
 }
 if(note){
  const p=document.createElement("p");p.className="v4-evidence-note";
  p.textContent=note;root.append(p);
 }
}
function v4FormatSeconds(n){
 return n===null||n===undefined||!Number.isFinite(Number(n))?
 "Not recorded":Number(n).toFixed(1)+"s old";
}
function v4ProofTone(s){
 return s==="verified_in_recent_bot_poll"?"green":
 s==="no_bot_position"||s==="paper_only"?"muted":"yellow";
}
function v4PopulateAssurance(report,readiness){
 const flags=v4El("v4-alerts");flags.replaceChildren();
 const alerts=report.alerts||[];
 if(!alerts.length){
  const success=document.createElement("span");
  success.className="v4-flag verified";success.textContent="No current journal evidence flags";
  flags.append(success);
 }else{
  for(const code of alerts){
   const item=document.createElement("span");item.className="v4-flag";
   item.textContent=code.replaceAll("_"," ");flags.append(item);
  }
 }
 const stop=report.position_protection||{},market=report.market_data||{},
       margin=report.portfolio_margin||{},cost=report.cost_reconciliation||{},
       links=report.exchange_trade_attribution||{},heart=report.heartbeat||{};
 const readinessRoot=v4El("v4-readiness");readinessRoot.replaceChildren();
 const headline=document.createElement("strong");
 headline.textContent=report.mode==="futures_order"?
   "DEMO order-writing · Independent live verification still required":
   "PAPER simulation · No exchange execution";
 readinessRoot.append(headline);
 const p=document.createElement("p");p.className="v3-subnote";
 p.textContent="Real-money readiness: "+readiness.real_money_readiness+
   " · "+(readiness.verification_gaps||[]).length+
   " unresolved exchange evidence requirements. This is not a permission to trade real money.";
 readinessRoot.append(p);
 v4El("v4-assurance-age").textContent="Journal snapshot: "+
       (report.observed_at_utc?timefmt(report.observed_at_utc):"Unavailable");
 v4KpiList("v4-protection",[
  ["Bot-journaled open position",v4Bool(stop.position_active_in_bot_journal)],
  ["Native stop evidence",String(stop.status||"not recorded").replaceAll("_"," "),v4ProofTone(stop.status)],
  ["Most recent proof age",v4FormatSeconds(stop.verified_age_seconds)],
  ["Proof provenance",stop.verified_via||"Not recently authenticated"],
 ],"A recent proof means the BOT read an authenticated Demo order at that time. It is not a new exchange query by this UI, a fill guarantee or a liquidation guarantee.");
 v4KpiList("v4-market-data",[
  ["Feed status",heart.state||"Unverified",heart.state==="healthy"?"green":"yellow"],
  ["Feed source",heart.source||"Unknown"],
  ["Public ticker age",v4FormatSeconds(market.production_public_ticker_age_seconds)],
  ["Demo execution mark age",report.mode==="futures_order"?v4FormatSeconds(market.demo_execution_mark_age_seconds):"Paper only"],
  ["Last closed candle",v4FormatSeconds(market.last_complete_candle_age_seconds)],
  ["Recent data issue",market.latest_error_category||"No active error reported"],
  ["Journal heartbeat",v4FormatSeconds(heart.age_seconds)],
 ],"An intermittent GET failure may not persist once retries succeed. The watchdog checks freshness and service health independently.");
 v4KpiList("v4-margin",[
  ["Shared collateral visibility",String(margin.status||"Unverified").replaceAll("_"," ")],
  ["External positions / orders",margin.other_positions==null||margin.other_orders==null?
    "Not verified":margin.other_positions+" / "+margin.other_orders],
  ["Exposure check age",v4FormatSeconds(margin.evidence_age_seconds)],
  ["Real margin requirements",margin.actual_margin_requirement_verified?"Verified":"Not verified"],
  ["Actual liquidation price",margin.liquidation_price_exchange_verified?"Reported for isolated position":"Not verified for shared Portfolio Margin"],
 ],margin.note);
 v4KpiList("v4-cost-proof",[
  ["Exchange fills observed",v4Val(links.fills_total,"Paper simulation")],
  ["Fills linked by exact order ID",v4Val(links.linked_to_bot_order_ack)],
  ["Fills with unverified attribution",v4Val(links.unlinked_fills)],
  ["Commission source",cost.fill_commissions||"Unknown"],
  ["GST source",cost.gst||"Unknown"],
  ["Funding reconciliation",cost.funding||"Unknown"],
  ["Wallet transactions observed",v4Val(cost.wallet_transactions_observed,"No exchange wallet data")],
  ["Last wallet sync",v4FormatSeconds(cost.wallet_data_age_seconds)],
  ["Funding entries without product",v4Val(cost.unallocated_account_funding_entries)],
  ["Funding by product / asset",(cost.funding_by_product_currency||[]).map(x=>
   x.currency+": "+Number(x.signed_amount).toFixed(4)+" ("+x.transactions+" events)").join(" · ")||"No product-linked funding entries"],
  ["Bot-only exact net P&L",cost.exact_bot_net_pnl_verified?"Verified":"Not proven"],
 ],"Matching an ACK by order ID does not prove all activity on a netted contract belongs to the bot. Funding, transfers and real GST must be reconciled against exchange wallet statements.");
}
async function v4Assurance(force=false){
 if(!model)return;
 v4InitLane();
 if(v4State.loadingAssurance)return;
 if(!force&&v4State.assurance&&Date.now()-v4State.lastAssuranceAt<20000){
  if(view==="assurance")v4RenderCurrent();
  return;
 }
 v4State.loadingAssurance=true;
 try{
  const response=await fetch("/api/dashboard/v4/assurance",{cache:"no-store"});
  if(!response.ok)throw Error("Assurance API HTTP "+response.status);
  const body=await response.json();
  if(!body.lanes||!body.readiness)throw Error("Incomplete assurance response");
  v4State.assurance=body;v4State.lastAssuranceAt=Date.now();
  if(view==="assurance")v4RenderCurrent();
 }catch(e){
  v4El("v4-readiness").textContent="Evidence unavailable: "+e.message+". The last green heartbeat is not safety evidence.";
  v4El("v4-alerts").replaceChildren();
 }finally{v4State.loadingAssurance=false}
}
function v4RenderCurrent(){
 const report=v4State.assurance?.lanes?.[v4State.selected];
 if(!report)return;
 if(report.error){
  v4El("v4-readiness").textContent="Real-money readiness: NO_GO · Assurance unavailable: "+report.error;
  v4El("v4-alerts").textContent="Journal / configuration evidence unavailable";
  v4KpiList("v4-protection",[
    ["Native stop evidence","Not verified"],
    ["Exchange account query","Not performed"],
    ["Journal status",report.error]],"No exchange stop protection is claimed.");
  v4KpiList("v4-market-data",[
    ["Feed evidence","Unavailable"],["Candle freshness","Not verified"]],
    "Missing journal data is not a healthy data-feed signal.");
  v4KpiList("v4-margin",[["Actual Portfolio Margin","Not verified"]],
    "Shared margin cannot be inferred from absent journal data.");
  v4KpiList("v4-cost-proof",[["Exact P&L","Not verified"]],
    "No commission, GST or funding data is invented.");
  return;
 }
 v4PopulateAssurance(report,v4State.assurance.readiness);
}
async function v4LoadTimeline(force=false){
 if(view!=="assurance"||!model||v4State.loadingTimeline)return;
 const lane=v4State.selected;
 if(!force&&v4State.lastTimelineLane===lane&&Date.now()-v4State.lastTimelineAt<12000)
  return;
 v4State.loadingTimeline=true;
 v4El("v4-timeline-status").textContent="Reading bounded redacted journal events…";
 try{
  const response=await fetch("/api/dashboard/v4/timeline?lane="+
    encodeURIComponent(lane)+"&limit=100",{cache:"no-store"});
  if(!response.ok)throw Error("Timeline API HTTP "+response.status);
  const body=await response.json();
  if(lane!==v4State.selected||view!=="assurance")return;
  const root=v4El("v4-timeline");root.replaceChildren();
  if(body.status==="unavailable"){
   v4El("v4-timeline-status").textContent="Timeline unavailable: "+(body.error||"No verified journal data");
   const intents=v4El("v4-intents");intents.replaceChildren();
   const row=document.createElement("tr"),td=document.createElement("td");
   td.colSpan=4;td.textContent="Cannot display unverified order intents";row.append(td);intents.append(row);
   const note=document.createElement("div");note.className="v3-empty";
   note.textContent="No lifecycle evidence is displayed because the journal is unavailable.";root.append(note);
   v4State.lastTimelineLane=lane;v4State.lastTimelineAt=Date.now();
   return;
  }
  for(const event of body.events||[]){
   const card=document.createElement("div");
   card.className="v4-event "+(event.level==="ERROR"?"error":event.level==="WARN"?"warn":"");
   const when=document.createElement("div");when.className="when";
   when.textContent=timefmt(event.at_utc);
   const kind=document.createElement("div");kind.className="kind";
   kind.textContent=String(event.kind||"Unknown event").replaceAll("_"," ");
   const details=document.createElement("div");details.className="details";
   details.textContent=Object.entries(event.details||{}).map(([k,v])=>k+": "+v).join(" · ")||"No public details";
   card.append(when,kind,details);root.append(card);
  }
  if(!body.events?.length){
   const p=document.createElement("p");p.className="v3-empty";p.textContent="No recorded lifecycle events in this window.";
   root.append(p);
  }
  const intents=v4El("v4-intents");intents.replaceChildren();
  for(const intent of body.intents||[]){
   const row=document.createElement("tr");
   for(const val of [timefmt(intent.created_at_utc),intent.action,intent.status,intent.client_ref]){
    const td=document.createElement("td");td.textContent=v4Val(val,"—");row.append(td);
   }
   intents.append(row);
  }
  if(!body.intents?.length){
   const row=document.createElement("tr"),td=document.createElement("td");
   td.colSpan=4;td.textContent="No order intent records";row.append(td);intents.append(row);
  }
  v4El("v4-timeline-status").textContent=
   "Recent journal events: "+(body.events?.length||0)+
   " · order intents: "+(body.intents?.length||0)+
   ". No raw order IDs, tokens or arbitrary exception bodies are exposed.";
  v4State.lastTimelineLane=lane;v4State.lastTimelineAt=Date.now();
 }catch(e){
  v4El("v4-timeline-status").textContent="Execution journal unavailable: "+e.message;
 }finally{v4State.loadingTimeline=false}
}
function v4Init(){
 v4InitPrefs();
 v4El("v4-assurance-lane").addEventListener("change",()=>{
  v4State.selected=v4El("v4-assurance-lane").value;
  v4RenderCurrent();v4LoadTimeline(true);
 });
 v4El("v4-assurance-refresh").addEventListener("click",()=>{
  v4Assurance(true);v4LoadTimeline(true);
 });
 v4El("v4-timeline-refresh").addEventListener("click",()=>v4LoadTimeline(true));
}
const v4OriginalRender=render;
render=function(){
 v4OriginalRender();
 if(!model)return;
 if(view==="overview")v4ToggleOverview();
 if(view==="ledger")v4Columns();
 if(view==="assurance"){v4Assurance();v4LoadTimeline()}
};
const v4OriginalRenderTable=renderTable;
renderTable=function(...args){
 v4OriginalRenderTable(...args);
 if(view==="ledger")v4Columns();
};
v4Init();
document.documentElement.dataset.dashboardV4="ready";
