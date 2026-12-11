/* Read-only Subaccount 1 panel, separate from existing paper/portfolio lanes. */
(()=>{
 "use strict";
 const root=document.getElementById("subaccount1-lead-lag");
 if(!root)return;
 const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=String(text);if(cls)n.className=cls;return n;};
 const money=v=>v==null?"—":new Intl.NumberFormat("en-US",{style:"currency",currency:"USD",maximumFractionDigits:4}).format(v);
 const num=v=>v==null?"—":String(v);
 function table(rows,fields){
   const wrap=el("div",null,"tablewrap"),t=el("table"),thead=el("thead"),head=el("tr"),body=el("tbody");
   fields.forEach(([title])=>head.append(el("th",title)));thead.append(head);t.append(thead);
   for(const row of rows){const tr=el("tr");fields.forEach(([,key,format])=>tr.append(el("td",format?format(row[key]):num(row[key]))));body.append(tr);}
   if(!rows.length){const tr=el("tr"),td=el("td","No records");td.colSpan=fields.length;tr.append(td);body.append(tr);}
   t.append(body);wrap.append(t);return wrap;
 }
 const fmtTime=v=>v?new Date(v).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"}):"—";
 function render(data){
   const content=el("div"),cards=el("div",null,"split");
   content.append(el("p","Demo order writing: "+(data.order_writing_enabled?"enabled":"not verified")+" · Shared account equity: "+money(data.account_equity_usd)+" · Audit: "+(data.audit_fresh?"fresh":"stale / unavailable"),"muted"));
   for(const l of data.lanes){
     const a=l.audit||{},card=el("div",null,"panel");
     card.append(el("h3",l.label),el("p","Execution: Demo exchange orders · 5 lots · 10× target isolated","muted"));
     const rows=[["Service state",l.status],["Runtime",l.runtime],["Recovery checks",l.recovery_probes==null?"—":String(l.recovery_probes)+"/3"],["Recovery eligible",l.recovery_eligible_at==null?"—":fmtTime(new Date(l.recovery_eligible_at*1000).toISOString())],["Demo quote age",l.demo_quote_age==null?"—":num(l.demo_quote_age)+" s"],["Exchange position (lots)",a.position_contracts],["Exchange entry price",a.position_entry_price],["Open orders",a.open_orders],["Recorded intents",a.order_intents],["Authenticated fills",a.fill_count],["Attributed fills",a.owned_fill_count],["Unattributed fills",a.unattributed_fill_count],["Orders missing fill evidence",a.missing_fill_orders],["Coverage",a.coverage_complete===true?"Complete":a.coverage_complete===false?"Incomplete":"Not checked"],["Actual fill verification",a.actual_fills_verified?"Verified":a.coverage_complete&&a.fill_count===0?"No fills yet":"Not verified"],["Completed trades",a.closed_trades],["Net before funding",money(a.net_before_funding_usd)],["Exchange commissions",money(a.commissions_usd)],["Estimated GST",money(a.estimated_gst_usd)]];
     for(const [label,v] of rows){const r=el("div",null,"row");r.append(el("span",label),el("b",num(v)));card.append(r);}
     if(l.error||a.error_type)card.append(el("p","Diagnostic: "+(l.error||a.error_type),"yellow"));
     for(const [label,records,fields] of [
       ["Authenticated exchange fills",a.fills||[],[["Time (IST)","created_at",fmtTime],["Side","side"],["Lots","size"],["Price","price"],["Fee","commission",money],["Ownership","attribution"]]],
       ["Verified completed trades",a.round_trips||[],[["Closed (IST)","closed_at_utc",fmtTime],["Side","side"],["Entry","entry_price"],["Exit","exit_price"],["Net*","net_pnl_usd",money]]],
       ["Order verification",a.orders||[],[["Time (IST)","at",fmtTime],["Action","action"],["Journal","journal_status"],["Exchange","exchange_status"],["Filled lots","filled_contracts"]]]
     ]){const details=el("details");details.dataset.section=label;details.open=expanded.has(l.asset+label);details.addEventListener("toggle",()=>{if(details.open)expanded.add(l.asset+label);else expanded.delete(l.asset+label);});details.append(el("summary",label+" ("+records.length+" shown)"),table(records,fields));card.append(details);}
     cards.append(card);
   }
   content.append(cards,el("p","* Actual Demo exchange fills only. GST estimated at 18% of commission; funding excluded. Missing attribution or fill coverage suppresses P&L. Account equity shared by BTC and ETH; do not sum. Existing strategy totals exclude these two independent entries.","note"));
   root.replaceChildren(content);
 }
 const expanded=new Set();let busy=false;
 async function refresh(){
   if(busy||document.hidden)return;busy=true;
   try{const r=await fetch("/api/dashboard/subaccount1",{cache:"no-store"});if(!r.ok)throw Error("unavailable");render(await r.json());}
   catch(e){root.replaceChildren(el("p","Subaccount 1 data unavailable. Existing bots continue independently.","yellow"));}
   finally{busy=false;}
 }
 refresh();setInterval(refresh,10000);
})();
