//! Independent full-history GET-only fill audit and compatible sanitized dashboard report.
use super::*;
use std::{collections::{BTreeMap,BTreeSet},io::{Read,Write},os::unix::fs::{MetadataExt,OpenOptionsExt,PermissionsExt}};
use crate::lead_reconcile::{all_fills,normalize_fill,historical_terminal};
fn time(v:&Value)->R<f64>{let dt=chrono::DateTime::parse_from_rfc3339(v.as_str().ok_or("audit_time")?).map_err(|_|"audit_time")?;Ok(dt.timestamp_micros() as f64/1e6)}
fn utc(t:f64)->R<String>{chrono::DateTime::from_timestamp_micros((t*1e6) as i64).map(|d|d.to_rfc3339()).ok_or("audit_timestamp".into())}
fn text(v:&Value)->R<&str>{v.as_str().filter(|s|!s.is_empty()).ok_or("audit_string".into())}
fn has(j:&Journal,table:&str)->R<bool>{Ok(sql(j.db.query_row("SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",[table],|r|r.get::<_,u64>(0)))?>0)}
fn atomic(path:&Path,v:&Value)->R<()>{
    let parent=path.parent().ok_or("audit_path")?;let tmp=parent.join(format!(".audit-{}.tmp",uuid::Uuid::new_v4()));
    let r=(||->R<()>{let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp).map_err(|_|"audit_write")?;
        serde_json::to_writer(&mut f,v).map_err(|_|"audit_json")?;f.write_all(b"\n").map_err(|_|"audit_write")?;f.sync_all().map_err(|_|"audit_sync")?;std::fs::rename(&tmp,path).map_err(|_|"audit_replace")?;File::open(parent).and_then(|f|f.sync_all()).map_err(|_|"audit_sync")?;Ok(())})();let _=std::fs::remove_file(tmp);r
}
fn private_cache(path:&Path,uid:&str)->R<serde_json::Map<String,Value>>{
    let f=match OpenOptions::new().read(true).custom_flags(nix::libc::O_NOFOLLOW|nix::libc::O_NONBLOCK).open(path){Ok(f)=>f,Err(e) if e.kind()==std::io::ErrorKind::NotFound=>return Ok(serde_json::Map::new()),Err(_)=>return Err("audit_cache_open".into())};
    let md=f.metadata().map_err(|_|"audit_cache_metadata")?;
    need(md.is_file()&&md.uid()==nix::unistd::getuid().as_raw()&&md.permissions().mode()&0o077==0&&md.len()<=16*1024*1024,"audit_cache_permissions")?;
    let mut raw=String::new();f.take(16*1024*1024+1).read_to_string(&mut raw).map_err(|_|"audit_cache_read")?;need(raw.len()<=16*1024*1024,"audit_cache_bound")?;let v=parse(&raw)?;
    need(v["uid"]==uid,"audit_cache_identity")?;v["orders"].as_object().cloned().ok_or("audit_cache_schema".into())
}
#[derive(Default)]struct Cycle{entry:String,entry_qty:f64,entry_notional:f64,exit_qty:f64,exit_notional:f64,gross:f64,fees:f64,penalty:f64,side:i8,fills:u64}
fn round(v:f64,p:f64)->f64{(v*p).round()/p}
fn trips(rows:&[Value],lot:f64)->R<Vec<Value>>{
    need(lot.is_finite()&&lot>0.,"audit_contract")?;
    let mut result=Vec::new();let mut q:f64=0.;let mut avg:f64=0.;let mut c=Cycle::default();
    for r in rows{
        let size=n(&r["size"])?;let price=n(&r["price"])?;let fee=n(&r["commission"])?;let penalty=n(&r["liquidation_charge"])?;
        need(size>0.&&price>0.&&fee>=0.&&penalty>=0.,"audit_fill_values")?;
        let side=match r["side"].as_str(){Some("buy")=>1i8,Some("sell")=>-1,_=>return Err("audit_fill_side".into())};let stamp=text(&r["created_at"])?;
        let mut remaining=size;
        if q!=0.&&q*(side as f64)<0.{
            let closing=f64::min(q.abs(),remaining);let fraction=closing/size;let direction=q.signum();
            c.gross+=closing*lot*(price-avg)*direction;c.exit_qty+=closing;c.exit_notional+=closing*price;c.fees+=fee*fraction;c.penalty+=penalty*fraction;c.fills+=1;
            q-=direction*closing;remaining-=closing;
            if q.abs()<=1e-8{
                q=0.;avg=0.;
                result.push(json!({"entry_time_utc":c.entry,"closed_at_utc":stamp,"side":if c.side>0{"buy"}else{"sell"},"contracts":round(c.exit_qty,1e8),"entry_price":round(c.entry_notional/c.entry_qty,1e6),"exit_price":round(c.exit_notional/c.exit_qty,1e6),"gross_pnl_usd":round(c.gross,1e4),"commissions_usd":round(c.fees,1e4),"gst_usd":round(c.fees*0.18,1e4),"liquidation_charges_usd":round(c.penalty,1e4),"net_pnl_usd":round(c.gross-c.fees*1.18-c.penalty,1e4),"fill_count":c.fills,"attribution":"verified_strategy_order_ids"}));c=Cycle::default();
            }
        }
        if remaining>1e-8{
            if q==0.{c.entry=stamp.into();c.side=side;}
            avg=(q.abs()*avg+remaining*price)/(q.abs()+remaining);q+=remaining*side as f64;
            c.entry_qty+=remaining;c.entry_notional+=remaining*price;c.fees+=fee*remaining/size;c.penalty+=penalty*remaining/size;c.fills+=1;
        }
    }Ok(result)
}
fn analyze(rows:&[Value],owned:&BTreeMap<String,String>,expected:&BTreeMap<String,f64>,unknown:usize,pos:f64,lot:f64)->R<Value>{
    let mut known=Vec::new();let mut totals=BTreeMap::<String,f64>::new();let mut inventory=0.;
    for f in rows{let oid=text(&f["order_id"])?;if owned.contains_key(oid){let size=n(&f["size"])?;*totals.entry(oid.to_owned()).or_default()+=size;inventory+=size*if f["side"]=="buy"{1.}else{-1.};known.push(f.clone());}}
    let unowned=rows.len()-known.len();let missing=expected.iter().filter(|(k,v)|(totals.get(*k).copied().unwrap_or(0.)-**v).abs()>1e-8).count();
    let matches=(inventory-pos).abs()<1e-8;let complete=unknown==0&&unowned==0&&missing==0&&matches;
    let mut rounds=if complete{trips(&known,lot)?}else{vec![]};let closed=rounds.len();let net=rounds.iter().map(|r|r["net_pnl_usd"].as_f64().unwrap()).sum::<f64>();rounds.reverse();
    let fees=known.iter().map(|r|r["commission"].as_f64().unwrap()).sum::<f64>();
    let public:Vec<_>=rows.iter().rev().map(|r|{let mut out=r.clone();let attr=owned.get(r["order_id"].as_str().unwrap_or("")).map(String::as_str).unwrap_or("unattributed");let o=out.as_object_mut().unwrap();o.remove("fill_id");o.remove("order_id");out["attribution"]=json!(attr);out}).collect();
    Ok(json!({"fill_count":rows.len(),"owned_fill_count":known.len(),"unattributed_fill_count":unowned,"missing_fill_orders":missing,"unverified_orders":unknown,"inventory_matches":matches,"coverage_complete":complete,"actual_fills_verified":complete&&!known.is_empty(),"closed_trades":complete.then_some(closed),"net_before_funding_usd":complete.then_some(round(net,1e4)),"commissions_usd":complete.then_some(round(fees,1e6)),"estimated_gst_usd":complete.then_some(round(fees*0.18,1e6)),"round_trips":rounds,"fills":public}))
}
fn verify_order(o:&Value,cid:&str,p:&Value,pid:u64)->R<(String,i64)>{
    let size=int(&o["size"])?;let unfilled=int(&o["unfilled_size"])?;
    need(o["client_order_id"]==cid&&int(&o["product_id"])?==pid as i64&&o["side"]==p["side"]&&size==int(&p["size"])?&&0<=unfilled&&unfilled<=size&&o["reduce_only"]==p["reduce_only"],"audit_order_identity")?;
    Ok((id(&o["id"]).ok_or("audit_order_id")?,size-unfilled))
}
fn saved(j:&Journal,cache:&serde_json::Map<String,Value>,asset:&str,cid:&str,p:&Value,action:&str,status:&str)->R<Option<Value>>{
    if status!="reconciled"{return Ok(None);}
    if has(j,"rust_terminal_proofs")?{
        let raw:Option<String>=sql(j.db.query_row("SELECT payload FROM rust_terminal_proofs WHERE cid=?",[cid],|r|r.get(0)).optional())?;
        if let Some(raw)=raw{let v=parse(&raw)?;let o=v["order"].clone();verify_order(&o,cid,p,j.pid)?;need(matches!(o["state"].as_str(),Some("closed"|"cancelled")),"audit_terminal_state")?;return Ok(Some(o));}
    }
    let Some(o)=cache.get(&format!("{asset}:{cid}"))else{return Ok(None)};
    if !matches!(o["state"].as_str(),Some("closed"|"cancelled")){return Ok(None);}
    need(o["action"]==action&&o["side"]==p["side"]&&int(&o["size"])?==int(&p["size"])?,"audit_cached_identity")?;
    let v=json!({"client_order_id":cid,"product_id":j.pid,"side":o["side"],"size":o["size"],"unfilled_size":int(&o["size"])?-int(&o["filled"])?,"reduce_only":p["reduce_only"],"id":o["order_id"],"state":o["state"]});verify_order(&v,cid,p,j.pid)?;Ok(Some(v))
}
type IntentRow=(String,String,Value,String,f64);
fn intents(j:&Journal)->R<Vec<IntentRow>>{
    let mut q=sql(j.db.prepare("SELECT cid,action,payload,status,created FROM intents ORDER BY created,cid LIMIT 25001"))?;
    let rows=sql(q.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,f64>(4)?))))?;
    let mut out=Vec::new();for row in rows{let(c,a,p,s,t)=sql(row)?;need(t.is_finite()&&t>0.,"audit_intent_time")?;out.push((c,a,parse(&p)?,s,t));}need(out.len()<=25000,"audit_intent_limit")?;Ok(out)
}
fn recovered(rows:&[Value],proof:&Value,entry:&IntentRow,owned:&mut BTreeMap<String,String>,expected:&mut BTreeMap<String,f64>,seen:&mut BTreeSet<String>,pid:u64)->R<usize>{
    let(cid,action,p,status,created)=entry;let oid=text(&proof["entry_order_id"])?;let qty=n(&proof["closed_size"])?;
    let side=match action.as_str(){"OPEN_LONG"=>"buy","OPEN_SHORT"=>"sell",_=>return Err("audit_exit_entry_action".into())};let opposite=if side=="buy"{"sell"}else{"buy"};
    need(status=="reconciled"&&proof["entry_cid"]==*cid&&p["client_order_id"]==*cid&&p["side"]==side&&int(&p["product_id"])?==pid as i64&&qty>0.&&qty<=n(&p["size"])?&&owned.get(oid)==Some(action)&&expected.get(oid)==Some(&qty),"audit_exit_entry_identity")?;
    let entry_ids=proof["entry_fill_ids"].as_array().ok_or("audit_exit_entry_ids")?;let exits=proof["fills"].as_array().ok_or("audit_exit_fills")?;
    need(!entry_ids.is_empty()&&!exits.is_empty(),"audit_exit_empty")?;
    let ids:Vec<_>=entry_ids.iter().chain(exits.iter().map(|x|&x["fill_id"])).map(text).collect::<R<_>>()?;
    let unique:BTreeSet<_>=ids.iter().copied().collect();need(unique.len()==ids.len()&&ids.iter().all(|s|!seen.contains(*s)),"audit_exit_duplicate")?;
    let idx:Vec<_>=rows.iter().enumerate().filter(|(_,r)|r["fill_id"].as_str().is_some_and(|s|unique.contains(s))).map(|(i,_)|i).collect();
    need(idx.len()==ids.len()&&idx.last().unwrap()-idx[0]+1==ids.len(),"audit_exit_cycle")?;
    let cycle=&rows[idx[0]..=*idx.last().unwrap()];
    need(cycle.iter().zip(ids.iter()).all(|(r,i)|r["fill_id"]==*i),"audit_exit_sequence")?;
    let opens=&cycle[..entry_ids.len()];let closes=&cycle[entry_ids.len()..];
    need(opens.iter().all(|f|f["order_id"]==oid&&f["side"]==side&&f["fill_type"]=="normal")&&rows.iter().filter(|r|r["order_id"]==oid).count()==opens.len(),"audit_exit_open_fills")?;
    need(closes.iter().zip(exits).all(|(f,s)|f==s&&f["side"]==opposite&&f["order_id"]!=oid),"audit_exit_fresh_mismatch")?;
    need((opens.iter().map(|f|f["size"].as_f64().unwrap()).sum::<f64>()-qty).abs()<1e-8&&(closes.iter().map(|f|f["size"].as_f64().unwrap()).sum::<f64>()-qty).abs()<1e-8,"audit_exit_quantity")?;
    for f in cycle{need(time(&f["created_at"])? >= *created-1.,"audit_exit_time")?;}
    let kinds:BTreeSet<_>=closes.iter().map(|f|text(&f["fill_type"])).collect::<R<_>>()?;
    let label=match proof["reason"].as_str(){
        Some("liquidation_verified") if kinds.contains("liquidation")=>"LIQUIDATION",
        Some("exchange_forced_exit_verified") if !kinds.contains("liquidation")&&(kinds.contains("adl")||kinds.contains("settlement"))=>"EXCHANGE_FORCED_EXIT",
        Some("external_close_verified") if kinds==BTreeSet::from(["normal"])=>"EXTERNAL_CLOSE",
        Some("native_stop_verified") if kinds==BTreeSet::from(["normal"])=>"NATIVE_STOP",
        _=>return Err("audit_exit_reason".into())
    };
    let orders:BTreeSet<_>=closes.iter().map(|f|text(&f["order_id"])).collect::<R<_>>()?;
    for o in orders{
        let filled:Vec<_>=closes.iter().filter(|f|f["order_id"]==o).collect();
        need(rows.iter().filter(|f|f["order_id"]==o).count()==filled.len()&&(owned.get(o).is_none()||owned.get(o).is_some_and(|x|x=="NATIVE_STOP"&&label=="NATIVE_STOP")),"audit_exit_order_overlap")?;
        owned.insert(o.into(),label.into());expected.insert(o.into(),filled.iter().map(|f|f["size"].as_f64().unwrap()).sum());
    }
    seen.extend(ids.into_iter().map(str::to_owned));Ok(exits.len())
}
fn lane(api:&DemoReader,uid:&str,dir:&Path,asset:&str,p:Product,start:f64,cache:&mut serde_json::Map<String,Value>)->R<Value>{
    let j=Journal::open(&dir.join(format!("{asset}.sqlite3")),uid,p.pid,true)?;
    let rows=intents(&j)?;let before=j.state("active")?;
    let mut owned=BTreeMap::new();let mut expected=BTreeMap::new();let mut timeline=Vec::new();let mut unknown=0;
    let earliest=rows.first().map(|r|r.4.min(start)).unwrap_or(start);
    let mut fresh=Vec::new();for f in all_fills(api,p.pid,earliest)?{let v=normalize_fill(&f)?;if time(&v["created_at"])? >=earliest{fresh.push(v);}}
    fresh.sort_by(|a,b|time(&a["created_at"]).unwrap().total_cmp(&time(&b["created_at"]).unwrap()).then_with(||a["fill_id"].as_str().cmp(&b["fill_id"].as_str())));
    for (cid,action,payload,status,at) in &rows{
        need(int(&payload["product_id"])?==p.pid as i64&&payload["client_order_id"]==*cid,"audit_intent_identity")?;
        let old=saved(&j,cache,asset,cid,payload,action,status)?;
        // Immutable terminal orders already bound to this exact reconciled
        // intent are still checked against every fresh authenticated fill.
        let order=if old.is_some(){old}else{historical_terminal(api,p.pid,cid,payload,*at,None).ok().flatten()};
        let mut state="unverified".to_owned();let mut filled=None;
        if let Some(o)=order{
            let(oid,qty)=verify_order(&o,cid,payload,p.pid)?;state=text(&o["state"])?.into();
            need(owned.insert(oid.clone(),action.clone()).is_none(),"audit_duplicate_order")?;
            expected.insert(oid.clone(),qty as f64);filled=Some(qty);
            if matches!(state.as_str(),"closed"|"cancelled"){
                cache.insert(format!("{asset}:{cid}"),json!({"order_id":oid,"state":state,"filled":qty,"size":payload["size"],"side":payload["side"],"action":action}));
            }
        }else{unknown+=1;}
        timeline.push(json!({"at":utc(*at)?,"action":action,"journal_status":status,"exchange_status":state,"filled_contracts":filled}));
    }
    if has(&j,"rust_terminal_proofs")?{
        let mut q=sql(j.db.prepare("SELECT cid,payload FROM rust_terminal_proofs"))?;
        for r in sql(q.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))))?{
            let(cid,raw)=sql(r)?;let entry=rows.iter().find(|r|r.0==cid).ok_or("audit_native_intent")?;need(entry.3=="reconciled","audit_native_not_reconciled")?;
            let v=parse(&raw)?;let (oid,qty)=verify_order(&v["order"],&cid,&entry.2,p.pid)?;
            need(matches!(v["order"]["state"].as_str(),Some("closed"|"cancelled")),"audit_native_terminal")?;
            let mut proof=Vec::new();for f in v["fills"].as_array().ok_or("audit_native_fills")?{proof.push(normalize_fill(f)?);}
            let mut actual:Vec<_>=fresh.iter().filter(|f|f["order_id"]==oid).cloned().collect();
            let sort=|a:&Value,b:&Value|a["fill_id"].as_str().cmp(&b["fill_id"].as_str());proof.sort_by(sort);actual.sort_by(sort);
            need(proof==actual&&actual.iter().all(|f|f["side"]==entry.2["side"]&&f["fill_type"]=="normal")&&(actual.iter().map(|f|f["size"].as_f64().unwrap()).sum::<f64>()-qty as f64).abs()<1e-8,"audit_native_fresh_fill_mismatch")?;
        }
    }
    // Known stop IDs can only originate from an owned entry-linked state
    // or previously verified, account-bound private cache.
    if let (Some(stop),Some(cid))=(id(&before["stop_id"]),before["entry_cid"].as_str()){
        if cache.get(&format!("{asset}:{cid}")).is_some_and(|o|o["action"].as_str().is_some_and(|a|a.starts_with("OPEN"))){
            cache.insert(format!("{asset}:stop:{stop}"),json!({"order_id":stop,"action":"NATIVE_STOP"}));
        }
    }
    for(k,o) in cache.iter(){if k.starts_with(&format!("{asset}:stop:"))&&o["action"]=="NATIVE_STOP"{let oid=text(&o["order_id"])?;need(k==&format!("{asset}:stop:{oid}"),"audit_stop_cache")?;owned.entry(oid.into()).or_insert_with(||"NATIVE_STOP".into());}}
    let mut recovered_count=0;let mut seen=BTreeSet::new();
    if has(&j,"exit_evidence")?{
        let mut q=sql(j.db.prepare("SELECT entry_cid,payload FROM exit_evidence ORDER BY entry_cid"))?;
        for r in sql(q.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))))?{
            let(cid,raw)=sql(r)?;let entry=rows.iter().find(|r|r.0==cid).ok_or("audit_exit_intent")?;
            recovered_count+=recovered(&fresh,&parse(&raw)?,entry,&mut owned,&mut expected,&mut seen,p.pid)?;
        }
    }
    let s=read_account(api,p)?;
    need(rows==intents(&j)?&&before==j.state("active")?,"audit_snapshot_changed")?;
    let size=s.size()?;let mut item=analyze(&fresh,&owned,&expected,unknown,size as f64,p.lot)?;
    timeline.reverse();item["status"]=json!("checked");item["position_contracts"]=json!(size);item["position_entry_price"]=json!(if size!=0{Some(n(&s.position["entry_price"])?)}else{None});item["open_orders"]=json!(s.orders.len());item["order_intents"]=json!(timeline.len());item["orders"]=json!(timeline);item["recovered_exit_fills"]=json!(recovered_count);Ok(item)
}
pub fn publish(root:&Path)->R<()>{let dir=root.join("shared/lead-lag-subaccount1");publish_to(root,&dir)}
pub fn publish_to(root:&Path,output:&Path)->R<()>{
    let dir=root.join("shared/lead-lag-subaccount1");let _lock=lock(&output.join("audit.lock"))?;
    let (api,uid)=identity(root)?;let products=products(&api)?;
    let cache_path=dir.join("audit-order-cache.json");let mut cache=private_cache(&cache_path,&uid)?;
    let home=std::env::var_os("HOME").ok_or("audit_home")?;let unit=std::path::PathBuf::from(home).join(".config/systemd/user/delta-algo-demo-lead-lag-subaccount1.service");
    let start=std::fs::metadata(unit).and_then(|m|m.modified()).map_err(|_|"audit_start")?.duration_since(UNIX_EPOCH).map_err(|_|"audit_start")?.as_secs_f64()-60.;
    let mut report=json!({"schema":1,"checked_at":now(),"account":"Subaccount 1","mode":"demo","identity_verified":true,"account_equity_usd":null,"lanes":{},"funding_included":false,"gst_estimated":true,"runtime":"rust"});
    if let Ok(w)=api.get("/v2/wallet/balances","",true){report["account_equity_usd"]=json!(number(&w["meta"]["net_equity"]));}
    let mut failed=false;
    for (i,asset) in ["BTC","ETH"].iter().enumerate(){
        let mut candidate=cache.clone();
        let item=match lane(&api,&uid,&dir,asset,products[i],start,&mut candidate){Ok(v)=>{cache=candidate;v},Err(e)=>{failed=true;json!({"status":"unavailable","error_type":"RustAuditError","error_code":e.chars().filter(|c|c.is_ascii_alphanumeric()||"_:/.-".contains(*c)).take(150).collect::<String>()})}};
        report["lanes"][*asset]=item;
    }
    atomic(&output.join("audit-order-cache.json"),&json!({"uid":uid,"orders":cache}))?;atomic(&output.join("fill-audit.json"),&report)?;
    println!("{}",json!({"event":"LEAD_LAG_FILL_AUDIT","identity_verified":true,"runtime":"rust","lanes":(["BTC","ETH"].map(|a|json!({"asset":a,"status":report["lanes"][a]["status"],"coverage_complete":report["lanes"][a]["coverage_complete"],"closed_trades":report["lanes"][a]["closed_trades"],"actual_fills_verified":report["lanes"][a]["actual_fills_verified"]}))),"orders_enabled":false}));
    if failed{Err("audit_incomplete".into())}else{Ok(())}
}
#[cfg(test)]mod tests{
    use super::*;
    fn f(id:&str,oid:&str,side:&str,size:f64,price:f64,fee:f64)->Value{json!({"fill_id":id,"order_id":oid,"side":side,"size":size,"price":price,"commission":fee,"liquidation_charge":0.,"fill_type":"normal","created_at":"2026-12-12T00:00:00+00:00"})}
    #[test]fn net_and_ownership_gate(){
        let rows=vec![f("1","a","buy",5.,80000.,0.2),f("2","b","sell",5.,80200.,0.2)];
        let owned=BTreeMap::from([("a".into(),"OPEN_LONG".into()),("b".into(),"CLOSE_LONG".into())]);let expected=BTreeMap::from([("a".into(),5.),("b".into(),5.)]);
        let v=analyze(&rows,&owned,&expected,0,0.,0.001).unwrap();assert_eq!(v["closed_trades"],1);assert_eq!(v["net_before_funding_usd"],0.528);assert!(v["fills"][0].get("order_id").is_none());
        let v=analyze(&rows,&owned,&expected,1,0.,0.001).unwrap();assert_eq!(v["coverage_complete"],false);assert!(v["net_before_funding_usd"].is_null());
    }
    #[test]fn partial_close_reversal_fee_split(){let rows=vec![f("1","a","buy",2.,100.,0.02),f("2","b","sell",3.,110.,0.03),f("3","c","buy",1.,105.,0.01)];let t=trips(&rows,1.).unwrap();assert_eq!(t.len(),2);assert_eq!(t[0]["gross_pnl_usd"],20.);assert_eq!(t[1]["gross_pnl_usd"],5.);assert_eq!(t[0]["commissions_usd"],0.04);}
}
