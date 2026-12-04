/* Delta Demo client controls — served same-origin, never inline. */
"use strict";
const $=id=>document.getElementById(id);
let model=null,selected="BTC_futures",view="overview",paused=false,historyOffset=0,historyKind="round_trips",historyCount=0,historyMore=false;
const PAGE_SIZE=35;
const tz={timeZone:"Asia/Kolkata",year:"numeric",month:"short",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false};
const money=(n,dec=2)=>n===null||n===undefined||n===""||!Number.isFinite(Number(n))?"—":(Number(n)<0?"−$":"$")+Math.abs(Number(n)).toLocaleString("en-US",{minimumFractionDigits:dec,maximumFractionDigits:dec});
const number=(n,dec=0)=>n===null||n===undefined||!Number.isFinite(Number(n))?"—":Number(n).toLocaleString("en-US",{minimumFractionDigits:dec,maximumFractionDigits:dec});
const percent=n=>n===null||n===undefined||!Number.isFinite(Number(n))?"—":Number(n).toFixed(2)+"%";
const timefmt=s=>{if(!s)return "—";let d=new Date(s);return Number.isNaN(d.getTime())?"—":d.toLocaleString("en-IN",tz)+" IST"};
const ago=n=>n===null||n===undefined||!Number.isFinite(Number(n))?"No heartbeat":Number(n).toFixed(1)+"s ago";
const lower=(s)=>String(s||"").replaceAll("_"," ").toLowerCase();
const lane=id=>model?.lanes.find(x=>x.id===id)||null;
function node(tag,text,cls){const e=document.createElement(tag);if(text!==undefined&&text!==null)e.textContent=String(text);if(cls)e.className=cls;return e}
function clear(id){const e=$(id);e.replaceChildren();return e}
function appendTextRow(dest,label,value,clazz){const e=node("div",null,"row"),l=node("span",label),v=node("b",value===null||value===undefined||value===""?"—":value,clazz);e.append(l,v);dest.append(e);return e}
function chip(status){const x=node("span",lower(status),"badge "+String(status||"not_started"));return x}
function tone(n){return n===null||n===undefined?"":Number(n)<0?"red":Number(n)>0?"green":""}
function metric(label,value,hint,clazz){const el=node("div",null,"kpi");el.append(node("div",label,"label"),node("div",value,"big "+(clazz||"")),node("div",hint||"","hint"));return el}
function setView(name){
 if(!["overview","strategies","ledger","performance","health","compare","incidents","assurance"].includes(name))return;
 view=name;
 document.querySelectorAll(".view").forEach(s=>s.hidden=s.id!=="view-"+name);
 document.querySelectorAll("[data-nav]").forEach(b=>b.classList.toggle("active",b.dataset.nav===name));
 const titles={overview:["Every strategy. One live view.","Independent futures services · Demo orders separated from paper estimates"],strategies:["Individual strategy details","Every setting, position, signal, and fee source"],ledger:["Trades, fills & events","Separate journal history per strategy"],performance:["Performance by strategy","Monthly paper P&L and costs, without double counting"],health:["Operational health & safety","Fresh heartbeats, process state and shared-account risks"],compare:["Compare strategy performance","Closed-trade metrics without mixing Demo exchange and paper accounts"],incidents:["Incident center","Current bot health and historical warning/error timeline"],assurance:["Execution assurance","Authenticated stop evidence, market quality, order timeline and reconciliation gaps"]};
 $("page-title").textContent=titles[name][0];$("page-subtitle").textContent=titles[name][1];
 if(name==="ledger")configureHistoryKind();
 if(model)render();if(name==="ledger")loadHistory();
}
function makeLaneCard(s){
 const box=node("button",null,"strategy-card");box.type="button";box.setAttribute("aria-label","Inspect "+s.label);
 const top=node("div",null,"card-top"),group=node("div",null,"position-head");
 group.append(node("div",s.asset==="BTC"?"₿":s.asset==="XAUT"?"Au":"Ξ","token "+(s.asset==="ETH"?"eth":"")));
 const text=node("div",null);text.append(node("div",s.label,"lane-name"),node("div",s.paper?"PAPER SIMULATION":"DEMO EXCHANGE ORDERS","lane-desc"));group.append(text);
 top.append(group,chip(s.state));box.append(top);
 const stats=node("div",null,"lane-stats");
 const left=node("div");left.append(node("small",s.paper?"CLOSED PAPER NET":"EST. FILL NET"),node("div",money(s.closed_net_usd),"value "+tone(s.closed_net_usd)));
 const right=node("div");right.append(node("small",s.paper?"CLOSED TRADES":"EXCHANGE FILLS"),node("div",number(s.trades_count),"value"));
 stats.append(left,right);box.append(stats);
 const bottom=node("div",null,"lane-bottom");
 bottom.append(node("span",(s.timeframe)+" · "+(s.paper?"PAPER":"DEMO ORDERS")),node("strong",ago(s.heartbeat_age_seconds)));
 box.append(bottom);
 box.addEventListener("click",()=>{selected=s.id;syncSelectors();configureHistoryKind();setView("strategies")});
 return box;
}
function renderOverview(){
 const k=clear("overview-kpis");let act=model.active_bot_units;const dashboard=model.dashboard_service.state==="active";
 k.append(metric("Running services",number(act+(dashboard?1:0))+" / "+model.total_services,"systemd-active processes",act===model.bot_services&&dashboard?"green":"yellow"),
          metric("Healthy strategy bots",number(model.healthy_bots)+" / "+(model.bot_services-(model.paused_bots||0)),"Recent heartbeat · "+number(model.paused_bots||0)+" paused",model.healthy_bots===model.bot_services-(model.paused_bots||0)?"green":"yellow"),
          metric("Operational alerts",number(model.alerts),"Stale, offline or halted lanes",model.alerts?"red":"green"),
          metric("Execution modes",model.paper_services+" + "+model.order_writing_services,model.paper_services+" paper · "+model.order_writing_services+" Demo order-writing","teal"));
 const ord=clear("overview-exchange"),paper=clear("overview-paper");
 model.lanes.forEach(x=>(x.paper?paper:ord).append(makeLaneCard(x)));
 const notes=clear("overview-notes");
 const first=model.lanes.find(x=>x.id==="BTC_futures");
 appendTextRow(notes,"Shared Delta account equity",money(first?.exchange_equity_usd));
 appendTextRow(notes,"Real exchange contracts","BTCUSD / ETHUSD");
 if(model.lanes.some(x=>x.market==="options"))appendTextRow(notes,"Options exchange order access","Disabled (paper only)","green");
 appendTextRow(notes,"Last API refresh",timefmt(model.fetched_at_utc));
 const activity=clear("overview-activity");
 const entries=model.lanes.filter(x=>x.last_event).map(x=>({label:x.label,event:x.last_event}))
  .sort((a,b)=>String(b.event.time_utc).localeCompare(String(a.event.time_utc))).slice(0,5);
 if(!entries.length)activity.append(node("div","No journal events yet.","center-note"));
 entries.forEach(x=>appendTextRow(activity,x.label+" · "+x.event.kind,timefmt(x.event.time_utc)));
}
function syncSelectors(){
 for(const id of ["detail-select","ledger-select","performance-select"]){const el=$(id);if(el.value!==selected)el.value=selected;}
}
function initSelectors(){
 for(const id of ["detail-select","ledger-select","performance-select"]){
  const e=$(id);
  for(const s of model.lanes){const o=node("option",s.label+" · "+(s.paper?"Paper":"Demo orders"));o.value=s.id;e.append(o)}
  e.value=selected;
  e.addEventListener("change",()=>{selected=e.value;historyOffset=0;syncSelectors();configureHistoryKind();render();if(view==="ledger")loadHistory()});
 }
 configureHistoryKind();
}
function formatPosition(p){
 if(!p)return null;
 return [
  ["Contract / symbol",p.symbol],["Direction",p.side?.toUpperCase()],["Lots / size",p.contracts??p.size],
  ["Entry price",money(p.entry??p.entry_underlying,2)],["Option kind",p.option_type],
  ["Strike",p.strike],["Premium paid",money(p.entry_premium_usd)],
  ["Entry option ask",money(p.entry_ask)],["Initial / ATR stop",money(p.strategy_atr_stop??p.initial_stop)],
  ["Current stop",money(p.stop)],["Stop order ID",p.stop_id??p.stop_order_id],
  ["Pre-liquidation stop",money(p.preliq_stop)],["Modeled liquidation",money(p.liq_proxy??p.exchange_liquidation_price)],
  ["Margin/notional",p.margin_usd!=null?money(p.margin_usd)+" / "+money(p.notional_usd):null],
  ["Trailing active",p.trail_active===undefined?null:p.trail_active?"Yes":"Not yet"],
  ["Trail activation / distance",p.activation_points!=null?number(p.activation_points,2)+" / "+number(p.distance_points??p.trailing_distance_points,2):null],
  ["Entry time",p.entry_time?timefmt(new Date(Number(p.entry_time)*1000).toISOString()):null]
 ].filter(x=>x[1]!==undefined&&x[1]!==null);
}
function renderDetails(){
 const s=lane(selected);if(!s)return;
 $("details-title").textContent=s.label+" · Strategy details";syncSelectors();
 const k=clear("detail-kpis");
 k.append(metric(s.paper?"Closed paper net":"Estimated fills net",money(s.closed_net_usd),s.net_pnl_type,tone(s.closed_net_usd)),
          metric(s.paper?"Completed trades":"Exchange fills",number(s.trades_count),s.paper?"Closed paper positions":"Fills are NOT completed trades"),
          metric("Live heartbeat",ago(s.heartbeat_age_seconds),s.service_state+" · "+lower(s.state),s.state==="healthy"?"green":"yellow"),
          metric(s.paper?"Paper cash":"Exchange equity",money(s.paper?s.paper_cash_usd:s.exchange_equity_usd),s.paper?"Independent simulated wallet":"Shared Delta Portfolio Margin"));
 const position=clear("detail-position"),p=s.position;
 $("position-dot").className="position-indicator"+(p?" open":"");
 if(!p)position.append(node("div","No active "+(s.paper?"paper":"bot-owned")+" position in this journal.","center-note"));
 else formatPosition(p).forEach(([a,b])=>appendTextRow(position,a,b));
 if(s.pending||s.exit_pending)appendTextRow(position,"Pending execution / exit",s.pending?"Exchange order pending":"Paper exit waiting for valid bid","yellow");
 const config=clear("detail-config");
 appendTextRow(config,"Instrument",s.asset+"USD");
 appendTextRow(config,"Strategy timeframe",s.timeframe+(/^(BTC|ETH|XAUT)-FLOW-REVERSAL-R(19|23)-FROZEN$/.test(s.profile)?" · receive-time book samples":/^(BTC|ETH|XAUT)-LEAD-LAG-L1$/.test(s.profile)?" · synchronized quotes":" · closed candles only"));
 appendTextRow(config,"Execution",(s.profile==="rsi14_momentum_retest_c"||s.profile?.startsWith("eth_rsi14_")||s.profile?.startsWith("btc_rsi14_"))?"Trade-stream PAPER":s.paper?"Quote-based PAPER":"Delta DEMO exchange orders");
 if(/^(BTC|ETH|XAUT)-FLOW-REVERSAL-R(19|23)-FROZEN$/.test(s.profile)){
  const f=s.flow_metrics||{};
  appendTextRow(config,"Signal logic","Frozen large-impact order-flow reversal");
  appendTextRow(config,"Warm-up",number(f.sample_count)+" / 261 · "+(f.signal_ready?"Ready":"Warming"));
  appendTextRow(config,"Buy / sell buckets",number(f.buy_buckets)+" / "+number(f.sell_buckets));
  appendTextRow(config,"Net signed volume",number(f.net_signed_volume));
  appendTextRow(config,"Impact / P80 threshold (bps)",number(f.impact_bps)+" / "+number(f.threshold_bps));
  appendTextRow(config,"Spread (%)",number(f.spread_pct));
  appendTextRow(config,"Next eligible entry",f.next_eligible_entry?new Date(f.next_eligible_entry*1000).toLocaleString():"Now");
  appendTextRow(config,"Remaining hold (seconds)",number(f.remaining_hold_s));
  appendTextRow(config,"Sizing",s.asset==="XAUT"?"1 lot (0.001 XAUT) · 1× · $100":s.asset==="ETH"?"1 lot (0.01 ETH) · 1× isolated · $100":"1 lot (0.001 BTC) · 1× isolated · $100");
  appendTextRow(config,"SL / TP / trail","Disabled");
  appendTextRow(config,"Execution","CRC-verified L2 · 250ms · market PAPER");
  appendTextRow(config,"Funding","Public proxy; missing remains unknown");
  if(/^(BTC|ETH|XAUT)-FLOW-REVERSAL-R23-FROZEN$/.test(s.profile)){
   appendTextRow(config,"Volatility warm-up",number(f.volatility_history_count)+" / 144 minimum · "+number((f.volatility_elapsed_s||0)/3600)+" / 24 hours");
   appendTextRow(config,"Prior mean 5m RV (bps)",number(f.volatility_bps));
   appendTextRow(config,"Volatility rank",f.volatility_rank==null?"—":number(100*f.volatility_rank)+"%");
   appendTextRow(config,"Regime",f.volatility_regime||"WARMUP");
   const skips=f.volatility_skipped||{};
   appendTextRow(config,"Skipped signals","LOW "+number(skips.LOW)+" · HIGH "+number(skips.HIGH)+" · WARMUP "+number(skips.WARMUP)+" · busy "+number(f.busy_skips));
   appendTextRow(config,"Prior observations used",number(f.volatility_prior_count));
  }
  appendTextRow(config,"Feed health",f.book_verified?"Verified":"Unavailable");
  for(const d of (s.r19_daily||[]).slice(0,7))appendTextRow(config,"Daily "+d.day,"Net "+money(d.net)+" · gross "+money(d.gross)+" · fees "+money(d.fees)+" · funding "+money(d.funding));
 }else if(/^(BTC|ETH|XAUT)-LEAD-LAG-/.test(s.profile)){
  const m=s.lead_lag_metrics||{},sig=m.signal||{};
  appendTextRow(config,"Signal source","Binance "+s.asset+"USDT futures");
  appendTextRow(config,"Execution","Delta "+s.asset+"USD · observed L1 PAPER");
  appendTextRow(config,"Entry / exit spread",s.asset!=="BTC"?"0.125% / 0.03125% (candidate)":"100 / 25 points");
  appendTextRow(config,"Sizing",s.asset==="XAUT"?"5 lots (0.005 XAUT) · 10× isolated · $100":s.asset==="ETH"?"5 lots (0.05 ETH) · 10× isolated · $100":"5 lots (0.005 BTC) · 10× isolated · $100");
  appendTextRow(config,"Fixed SL / TP","None · modeled liquidation protection");
  appendTextRow(config,"Long / short spread",s.asset!=="BTC"?(sig.long_spread==null?"—":number(100*sig.long_spread)+"%")+" / "+(sig.short_spread==null?"—":number(100*sig.short_spread)+"%"):number(sig.long_spread)+" / "+number(sig.short_spread));
  appendTextRow(config,"Completed candle pairs",number(m.completed_pairs));
  appendTextRow(config,"Unfilled entries",number(m.unfilled));
  appendTextRow(config,"Funding","Modeled; missing evidence not treated as zero");
 }else if(/^(BTC|ETH|XAUT)-OI-(EXPANSION-R6|RETEST-R8)-(FROZEN|RSI)$/.test(s.profile)){
  appendTextRow(config,"Signal logic",/-OI-RETEST-R8-FROZEN$/.test(s.profile)?"OI +0.5% · breakout → retest → reclaim · 15s evaluation":"OI +0.5% · prior 5M range breakout 0.05% · 15s evaluation");
  appendTextRow(config,"Execution","CRC-verified top 10 book · 250ms simulated delay");
  appendTextRow(config,"Stop / target","0.5% / 1.5%");
  appendTextRow(config,"Max hold / cooldown","4h / 5m");
  appendTextRow(config,"Maximum spread","0.02%");
  appendTextRow(config,"Sizing",s.asset==="XAUT"?"1 lot (0.001 XAUT) · 1× · $100":s.asset==="ETH"?"1 lot (0.01 ETH) · 1× · $100":"1 lot (0.001 BTC) · 1× · $100");
  appendTextRow(config,"OI",number(s.oi_metrics?.oi));
  if(s.profile==="BTC-OI-EXPANSION-R6-RSI"){const r=s.r6_rsi_metrics||{};appendTextRow(config,"Closed 15m RSI",number(r.rsi));appendTextRow(config,"RSI entry","Long ≤ 60 / Short ≥ 40");appendTextRow(config,"Feed",r.active_source||"—");appendTextRow(config,"Protection",r.protection_available?"Available":"Unavailable");appendTextRow(config,"Backup",r.backup_fresh?"Fresh":"Unavailable");appendTextRow(config,"Emergency protection loss","5s · first executable quote");}
  if(/-OI-RETEST-R8-FROZEN$/.test(s.profile)){
   const r=s.retest_metrics||{};
   for(const [label,key] of [["OI change","oi_change"],["Previous high","range_high"],["Previous low","range_low"],["Direction","breakout_direction"],["Fixed retest level","retest_level"],["Setup created (epoch)","setup_created_at"],["Remaining setup (s)","setup_remaining_s"],["Reclaim price","reclaim_price"],["Spread","spread"],["Remaining hold (s)","remaining_hold_s"],["MFE points","mfe_points"],["MAE points","mae_points"],["TP reached (%)","tp_reached_pct"]])appendTextRow(config,label,r[key]==null?"—":number(r[key]));
   appendTextRow(config,"Retest touched",r.retest_touched?"Yes":"No");
  }
  appendTextRow(config,"Window ready",s.oi_metrics?.signal_ready?"Yes":"Warming");
  appendTextRow(config,"Valid samples",number(s.oi_metrics?.sample_count));
  appendTextRow(config,"Funding",s.asset==="XAUT"?"Modeled 4h settlements":"Modeled 8h settlements");
 }else if(s.profile?.startsWith("eth_rsi14_")){
  appendTextRow(config,"Signal logic","RSI14 80/20 · first 25% pullback · 1M breakout/retest · completed 1H EMA50");
  appendTextRow(config,"Initial stop","4 × entry ATR14 (15M)");
  appendTextRow(config,"Fee protection","3 × entry ATR · fee-inclusive breakeven");
  appendTextRow(config,"Trailing",(s.profile==="eth_rsi14_chandelier"||s.profile==="eth_rsi14_swing_chandelier_d")?"12 × entry ATR activation · 3 × current ATR distance":"12 × entry ATR activation · 4 × entry ATR distance");
  appendTextRow(config,"Continuation exit",s.profile==="eth_rsi14_continuation"?"After trail activation · next 1M open":"Disabled");
  appendTextRow(config,"Latest completed ATR",money(s.current_atr));
  if(s.profile==="eth_rsi14_swing_chandelier_d"){
   appendTextRow(config,"Entry B","Confirmed swing breakout · 50% body · 4H EMA50 · prior 3 candles ≤2 ATR");
   appendTextRow(config,"Entry selection","First valid; original retest wins ties");
   appendTextRow(config,"4H EMA50",money(s.ema4));
   appendTextRow(config,"Trailing rounding","Distance rounded up to product tick");
  }
  appendTextRow(config,"Sizing","5 fixed lots (0.05 ETH) · 10× isolated");
  appendTextRow(config,"Starting capital",money(s.config.PORTFOLIO_BUDGET_USD));
  appendTextRow(config,"Reserved margin",money(s.paper_margin_used_usd));
  appendTextRow(config,"Available reserve",money(s.paper_available_reserve_usd));
  appendTextRow(config,"Top-up / compounding","Disabled / Disabled");
  appendTextRow(config,"Trading days / TP","All days / none");
 }else if(s.profile==="rsi14_momentum_retest_c"||s.profile?.startsWith("btc_rsi14_")){
  appendTextRow(config,"Signal logic","RSI14 80/20 · first 25% pullback · 1M breakout/retest · completed 1H EMA50");
  appendTextRow(config,"Initial stop","1,000 points");
  appendTextRow(config,"Fee protection","750 points · fee-inclusive breakeven");
  appendTextRow(config,"Trailing",(s.profile==="btc_rsi14_chandelier"||s.profile==="btc_rsi14_swing_chandelier_d")?"3,000 activation · 3 × current ATR distance":"3,000 activation · 1,000 distance");
  if(s.profile==="btc_rsi14_chandelier"||s.profile==="btc_rsi14_swing_chandelier_d")appendTextRow(config,"Latest completed 15M Wilder ATR14",money(s.current_atr));
  if(s.profile==="btc_rsi14_swing_chandelier_d"){
   appendTextRow(config,"Entry B","Confirmed swing breakout · 50% body · 4H EMA50 · prior 3 candles ≤2 ATR");
   appendTextRow(config,"Entry selection","First valid; original retest wins ties");
   appendTextRow(config,"4H EMA50",money(s.ema4));
   appendTextRow(config,"Trailing rounding","Distance rounded up to product tick");
  }
  appendTextRow(config,"Continuation exit",s.profile==="rsi14_momentum_retest_c"?"After trail activation · first observed trade after confirmation":"Disabled");
  appendTextRow(config,"Sizing","5 fixed lots (0.005 BTC) · 10× isolated");
  appendTextRow(config,"Starting capital",money(s.config.PORTFOLIO_BUDGET_USD));
  appendTextRow(config,"Reserved margin",money(s.paper_margin_used_usd));
  appendTextRow(config,"Available reserve",money(s.paper_available_reserve_usd));
  appendTextRow(config,"Top-up / compounding","Disabled / Disabled");
  appendTextRow(config,"Trading days / TP","All days / none");
 }else{
 appendTextRow(config,"Signal logic","EMA20 pullback · Supertrend (10,3)");
 appendTextRow(config,"Initial protective stop","2 × ATR(14)");
 appendTextRow(config,"Trailing (BTC)",s.timeframe==="1H"?"Activate 100 · distance 50":"Activate 150 · distance 50");
 appendTextRow(config,"Trailing (ETH)",s.timeframe==="1H"?"0.125% / 0.0625%":"0.1875% / 0.0625%");
 if(s.market==="options"){
  appendTextRow(config,"Option selection","Nearest liquid CALL / PUT");
  appendTextRow(config,"Premium incl. entry costs",money(s.config.OPTION_PREMIUM_BUDGET_USD??10));
  appendTextRow(config,"Expiry constraints","Min "+number(s.config.OPTION_MIN_DTE_HOURS??36)+" hours");
 }else{
  appendTextRow(config,"Margin setting",s.config.MARGIN_MODE||"Portfolio (check VPS)");
  appendTextRow(config,"Target notional multiplier",number(s.config.LEVERAGE??100)+"× (not isolated guarantee)");
  appendTextRow(config,"Margin per trade input",money(s.config.MARGIN_PER_TRADE_USD??10));
  appendTextRow(config,"Preliq feature",s.config.PRELIQ_STOP_ENABLED===false?"Off":"On (exchange dependent)");
 }
 }
 if(s.configuration_error)appendTextRow(config,"Config warning",s.configuration_error,"red");
 const m=clear("detail-market");
 appendTextRow(m,"Signal mark (production)",money(s.ticker?.mark,2));
 if(!s.paper)appendTextRow(m,"Execution mark (Demo)",money(s.execution_ticker?.mark,2));
 appendTextRow(m,"Last signal price (production)",money(s.ticker?.last,2));
 appendTextRow(m,"Signal data source",s.market_data_source==="india_production_public"?
   "Delta India production · public GET only":(s.market_data_source||"Unverified / older runtime"));
 appendTextRow(m,"Feed health",s.market_data_status==="degraded"?
   "DEGRADED · "+(s.market_data_error||"market feed rejected"):
   s.market_data_status==="healthy"?"Fresh validated data":"Not recorded",s.market_data_status==="degraded"?"yellow":"");
 appendTextRow(m,"Last completed candle",timefmt(s.last_candle));
 appendTextRow(m,"Latest signal",s.latest_signal?.side?.toUpperCase()||"No signal");
 appendTextRow(m,"Signal close",money(s.latest_signal?.signal_close));
 appendTextRow(m,"Signal time",s.latest_signal?.bar_ts?timefmt(new Date(s.latest_signal.bar_ts*1000).toISOString()):"—");
 appendTextRow(m,"Heartbeat age",ago(s.heartbeat_age_seconds));
 appendTextRow(m,"Systemd state",s.service_state+" · "+(s.service_substate||"—"));
 appendTextRow(m,"Halt status",s.halted?"HALTED":"No halt recorded",s.halted?"red":"green");
 const costs=clear("detail-costs");
 appendTextRow(costs,"Accounting source",s.paper?"Forward paper ledger":"Authenticated exchange fill journal");
 appendTextRow(costs,"Fee model",s.fee_model);
 appendTextRow(costs,"Commissions",money(s.fees_usd,4));
 appendTextRow(costs,"GST",money(s.gst_usd,4));
 appendTextRow(costs,"Profit factor",s.paper?number(s.profit_factor,2):"Not derivable from fill count");
 appendTextRow(costs,"Drawdown",s.paper?percent(s.drawdown_pct):"Not available");
 appendTextRow(costs,(s.profile==="rsi14_momentum_retest_c"||s.profile?.startsWith("eth_rsi14_")||s.profile?.startsWith("btc_rsi14_"))?"Trade-price estimated equity":"Open equity marked to bid",s.paper?money(s.paper_equity_bid_usd):"—");
 appendTextRow(costs,"Last fill sync",timefmt(s.last_fill_synced_at));
 $("detail-note").textContent=s.stats_note||"This dashboard never sends trading commands.";
}
function configureHistoryKind(){
 const s=lane(selected),el=$("ledger-kind"),wanted=s?.paper?"trades":"round_trips";
 el.replaceChildren();
 const opts=s?.paper?[["trades","Closed paper trades"],["events","Strategy events"]]
                   :[["round_trips","Completed exchange trades · Est. P&L"],["fills","Individual exchange fills"],["events","Strategy events"]];
 for(const [key,text] of opts){const o=node("option",text);o.value=key;el.append(o)}
 historyKind=wanted;el.value=wanted;historyOffset=0;
}
function renderTable(headers,rows){
 const h=clear("ledger-head"),tr=node("tr");
 headers.forEach(x=>tr.append(node("th",x)));h.append(tr);
 const b=clear("ledger-body");
 if(!rows.length){const r=node("tr"),td=node("td","No records found yet.","center-note");td.colSpan=headers.length;r.append(td);b.append(r);return}
 for(const row of rows){
  const r=node("tr");
  row.forEach(v=>{
   const styled=v&&typeof v==="object"&&Object.hasOwn(v,"text")?v:null;
   const cell=node("td",styled?styled.text:v??"—");
   if(styled&&Number.isFinite(Number(styled.numeric)))cell.className=tone(styled.numeric);
   r.append(cell);
  });
  b.append(r);
 }
}
async function loadHistory(){
 if(view!=="ledger")return;
 const s=lane(selected);if(!s)return;
 const q=new URLSearchParams({lane:selected,kind:historyKind,limit:String(PAGE_SIZE),offset:String(historyOffset)});
 try{
  const r=await fetch("/api/dashboard/history?"+q.toString(),{cache:"no-store"});
  if(!r.ok)throw Error("History API HTTP "+r.status);
  const j=await r.json();
  historyMore=j.more;historyCount=j.total;
  if(historyKind==="events"){
   renderTable(["Time (IST)","Severity","Event","Safe details"],j.rows.map(x=>[
    timefmt(x.time_utc),x.level,x.kind,JSON.stringify(x.details||{}).slice(0,160)]));
  }else if(historyKind==="fills"){
   renderTable(["Timestamp (IST)","Side","Lots","Fill price","Commission","Liquidation charge","Type"],j.rows.map(x=>[
    timefmt(x.created_at),x.side,number(x.size,0),money(x.price),money(x.commission,4),money(x.liquidation_charge,4),x.fill_type]));
  }else if(historyKind==="round_trips"){
   renderTable(["Entry (IST)","Exit (IST)","Contract","Side","Lots","Avg entry","Avg exit","Gross P&L","Fees","Est. GST","Liq. charge","Est. net P&L"],j.rows.map(x=>[
    timefmt(x.entry_time_utc),timefmt(x.closed_at_utc),s.asset+"USD",
    x.side==="buy"?"LONG":"SHORT",number(x.contracts),money(x.entry_price),money(x.exit_price),
    {text:money(x.gross_pnl_usd,4),numeric:x.gross_pnl_usd},
    money(x.commissions_usd,4),money(x.gst_usd,4),money(x.liquidation_charges_usd,4),
    {text:money(x.net_pnl_usd,4),numeric:x.net_pnl_usd}]));
  }else{
   renderTable(["Closed (IST)","Contract","Side","Lots","Entry / ask","Exit / bid","Net P&L","Fees","GST","Exit reason"],j.rows.map(x=>[
    timefmt(x.closed_at_utc),x.symbol,x.side?.toUpperCase(),number(x.contracts),
    money(x.entry_price??x.option_buy_ask),money(x.exit_price??x.option_exit_bid),
    {text:money(x.net_pnl_usd),numeric:x.net_pnl_usd},money(x.commissions_usd,4),money(x.gst_usd,4),x.reason]));
  }
  $("ledger-count").textContent=number(j.total)+" "+(historyKind==="round_trips"?"completed exchange round trips":historyKind==="trades"?"closed paper trades":historyKind==="fills"?"exchange fills":"journal events");
  $("ledger-prev").disabled=historyOffset===0;$("ledger-next").disabled=!historyMore;
  $("ledger-page").textContent=(j.total?number(historyOffset+1):"0")+"–"+number(Math.min(historyOffset+PAGE_SIZE,j.total))+" / "+number(j.total);
  $("ledger-note").textContent=historyKind==="round_trips"
    ?"Instrument-level estimates reconstructed from authenticated BTCUSD/ETHUSD fills; same-symbol manual trades may be included, so these are not guaranteed bot-only results. Fees and liquidation charges are exchange-reported, GST is estimated at 18%. Funding, credits and transfers excluded. If fill history starts mid-position, earlier trades cannot be reconstructed; opening fees on still-open trades are not included."
    :historyKind==="fills"
    ?"Individual exchange executions, not completed trades. Commission is exchange-reported; GST and funding need separate reconciliation."
    :historyKind==="trades"
    ?"These are completed PAPER trades only. Ask-entry/bid-exit options and spread-sensitive futures quotes include modeled costs; no exchange order was placed for this ledger."
    :"Events are a redacted, read-only operational log; secrets and arbitrary event payloads are never displayed.";
 }catch(e){renderTable(["Error"],[[e.message]]);$("ledger-note").textContent="Could not read this journal."}
}
function renderPerformance(){
 const s=lane(selected);if(!s)return;syncSelectors();
 const k=clear("performance-kpis");
 k.append(metric(s.paper?"Closed paper net":"Estimated fills net",money(s.closed_net_usd),"Net before funding on exchange lanes",tone(s.closed_net_usd)),
          metric(s.paper?"Closed trades":"Fill count",number(s.trades_count),"Do not count fills as round-trip trades"),
          metric("Commissions + GST",s.fees_usd==null?"—":money((s.fees_usd||0)+(s.gst_usd||0),4),"Reported or modeled as labeled"),
          metric(s.paper?"Win rate":"Account equity",s.paper?percent(s.win_rate_pct):money(s.exchange_equity_usd),"Shared equity appears twice on exchange lanes"));
 const notes=clear("performance-details");
 appendTextRow(notes,"Execution",s.paper?"Forward PAPER":"Delta DEMO exchange");
 appendTextRow(notes,"Price source",s.paper?"Paper bid/ask marks":"Authenticated exchange fills");
 appendTextRow(notes,"Profit factor",s.paper?number(s.profit_factor,3):"Not available");
 appendTextRow(notes,"Closed drawdown",s.paper?percent(s.drawdown_pct):"Not available");
 appendTextRow(notes,"GST",money(s.gst_usd,4));
 appendTextRow(notes,"Commissions",money(s.fees_usd,4));
 appendTextRow(notes,"Margin type",s.paper?"Independent hypothetical wallet":"Shared Portfolio Margin");
 appendTextRow(notes,"Funding accounting",s.paper?"Not modeled":"Excluded from net estimate");
 const chart=clear("monthly-chart"),table=clear("monthly-table");
 if(!s.paper){chart.append(node("div","Monthly bot-specific completed-trade P&L cannot be inferred reliably from account-level fills. Exchange estimates are presented separately.","center-note"));const r=node("tr"),cell=node("td","Not available for exchange fills.","center-note");cell.colSpan=5;r.append(cell);table.append(r);$("monthly-foot").textContent="No invented monthly exchange trade performance.";return}
 const months=s.monthly||[];if(!months.length){chart.append(node("div","No closed paper trades yet. Monthly performance will appear after the first completed trade.","center-note"));const r=node("tr"),cell=node("td","No paper trades yet.","center-note");cell.colSpan=5;r.append(cell);table.append(r);$("monthly-foot").textContent="Statistics update after a paper position exits.";return}
 const max=Math.max(1,...months.map(m=>Math.abs(Number(m.net)||0)));
 months.slice(0,12).forEach(m=>{
  const r=node("div",null,"chart-row");r.append(node("div",m.month,"muted"));
  const track=node("div",null,"chart-track"),fill=node("div",null,"chart-fill"+(Number(m.net)<0?" loss":""));
  fill.style.width=Math.max(2,Math.abs(Number(m.net)||0)/max*100)+"%";track.append(fill);
  r.append(track,node("b",money(m.net),tone(m.net)));chart.append(r);
 });
 months.forEach(m=>{const r=node("tr");[m.month,number(m.trades),money(m.net),money(m.fees),money(m.gst)].forEach((x,i)=>r.append(node("td",x,i===2?tone(m.net):"")));table.append(r)});
 $("monthly-foot").textContent="Monthly realized PAPER profit by UTC close month, net of modeled commission and GST. Opening paper positions are excluded until closed.";
}
function renderHealth(){
 const body=clear("health-body");
 for(const s of model.lanes){
  const r=node("tr");
  const cells=[s.label,s.timeframe,s.paper?"Paper":"Demo orders",s.service_state,ago(s.heartbeat_age_seconds),s.state,s.last_event?.kind||"—"];
  cells.forEach((x,i)=>r.append(node("td",x,i===5?(s.state==="healthy"?"green":"yellow"):"")));
  body.append(r);
 }
 const row=node("tr");["Web dashboard","—","Read-only",model.dashboard_service.state,"—",model.dashboard_service.state,"—"].forEach((v,i)=>row.append(node("td",v,i===5?"green":"")));body.append(row);
 const btc=lane("BTC_futures"),eth=lane("ETH_futures");
 $("shared-equity").textContent=money(btc?.exchange_equity_usd??eth?.exchange_equity_usd);
 const w=clear("warning-list");
 model.warnings.forEach(x=>{const p=node("p",x,"muted");p.style.fontSize="11.5px";w.append(p)});
}
function render(){
 if(!model)return;
 if(view==="overview")renderOverview();
 if(view==="strategies")renderDetails();
 if(view==="performance")renderPerformance();
 if(view==="health")renderHealth();
}
let refreshInFlight=false;
async function refresh(){
 if(paused||refreshInFlight)return;
 refreshInFlight=true;
 try{
  const response=await fetch("/api/dashboard",{cache:"no-store"});
  if(!response.ok)throw Error("Server returned "+response.status);
  const data=await response.json();
  const ids=Array.isArray(data.lanes)?data.lanes.map(l=>l.id):[];
  const multi=ids.filter(id=>typeof id==="string"&&/^multi_[a-z][a-z0-9_]{0,24}$/.test(id));
  const multiInventory=multi.length>0&&ids.length-multi.length===29&&new Set(ids).size===ids.length;
  if(!Array.isArray(data.lanes)||data.lanes.length!==data.bot_services||(![8,10,11,12,13,15,16,17,22,24,29,30,31].includes(data.bot_services)&&!multiInventory))throw Error("Unexpected trading bot count");
  const init=model===null;model=data;
  if(init)initSelectors();
  $("error").classList.remove("visible");
  $("last-updated").textContent="Checked "+timefmt(data.fetched_at_utc);
  render();
 }catch(e){
  $("error").classList.add("visible");
  $("error").textContent="Dashboard data unavailable: "+e.message+". Existing bots continue independently; do not infer they are offline.";
  $("last-updated").textContent="Refresh failed";
 }finally{refreshInFlight=false}
}
document.querySelectorAll("[data-nav]").forEach(e=>e.addEventListener("click",()=>setView(e.dataset.nav)));
$("refresh-button").addEventListener("click",()=>{paused=false;$("pause-button").textContent="Ⅱ Pause";refresh();if(view==="ledger")loadHistory()});
$("health-refresh").addEventListener("click",refresh);
$("pause-button").addEventListener("click",()=>{paused=!paused;$("pause-button").textContent=paused?"▶ Resume":"Ⅱ Pause";if(!paused)refresh()});
$("ledger-kind").addEventListener("change",()=>{historyKind=$("ledger-kind").value;historyOffset=0;loadHistory()});
$("ledger-prev").addEventListener("click",()=>{historyOffset=Math.max(0,historyOffset-PAGE_SIZE);loadHistory()});
$("ledger-next").addEventListener("click",()=>{if(historyMore){historyOffset+=PAGE_SIZE;loadHistory()}});
$("boot-warning").classList.remove("visible");
refresh();
setInterval(()=>{if(!document.hidden)refresh()},15000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh()});
document.documentElement.dataset.dashboardJs="ready";
