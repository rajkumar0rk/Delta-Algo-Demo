//! Native BTC/ETH pending-order reconciliation. Every decision is tied to
//! actual terminal order and fills, never a POST acknowledgement or flat alone.
//! Remediation is an explicit result; this module never sends an order.
use crate::{demo_read::{DemoReader,number},reconcile::{Expected,Terminal,Fill,verify},lead_lag_execution::owned_stop};
use serde_json::{Value,json};
use std::collections::{BTreeMap,HashSet};
type R<T>=Result<T,String>;
fn need(ok:bool,r:&str)->R<()>{if ok{Ok(())}else{Err(r.into())}}
fn n(v:&Value)->R<f64>{number(v).ok_or("reconciliation_number".into())}
fn i(v:&Value)->R<i64>{let x=n(v)?;need(x.fract()==0.&&x.abs()<9e15,"reconciliation_integer")?;Ok(x as i64)}
fn side(v:&Value)->R<i8>{match v.as_str(){Some("buy")=>Ok(1),Some("sell")=>Ok(-1),_=>Err("reconciliation_side".into())}}
fn id(v:&Value)->R<String>{v.as_u64().map(|n|n.to_string()).or_else(||v.as_str().filter(|s|!s.is_empty()&&s.len()<=128&&s.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'||b==b'_')).map(str::to_owned)).ok_or("reconciliation_id".into())}
#[derive(Clone,Debug,PartialEq)]
pub enum Outcome{
    NoIntent,AwaitEvidence,AwaitBracket,CancelOwnedStop{order_id:i64},Halt{reason:&'static str},
    Settle{active:Value,halt_after_close:Option<&'static str>}
}
#[derive(Clone,Debug)]
pub struct Evidence{pub order:Value,pub fills:Vec<Value>}
fn match_order(o:&Value,pid:u64,cid:&str,p:&Value)->R<()>{
    need(o["client_order_id"]==cid&&i(&o["product_id"])?==pid as i64&&o["side"]==p["side"]&&i(&o["size"])?==i(&p["size"])?,"terminal_order_identity")
}
pub(crate) fn original(api:&DemoReader,pid:u64,cid:&str,p:&Value,created:f64)->R<Option<Value>>{
    match api.get(&format!("/v2/orders/client_order_id/{cid}"),"",false){
        Ok(o)=>{match_order(&o,pid,cid,p)?;return Ok(Some(o));},
        Err(e) if matches!(e.as_str(),"HTTP_400:/v2/orders/client_order_id/:id:order_not_found"|"HTTP_404:/v2/orders/client_order_id/:id:order_not_found")=>{},
        Err(e)=>return Err(e)
    }
    let mut found=None;let mut cursor=String::new();let mut seen=HashSet::new();
    for _ in 0..40{
        let q=format!("?product_ids={pid}&start_time={}&page_size=50{}",((created-10.)*1e6) as u64,if cursor.is_empty(){String::new()}else{format!("&after={}",urlencoding::encode(&cursor))});
        let r=api.get("/v2/orders/history",&q,true)?;
        let rows=r["result"].as_array().ok_or("history_schema")?;
        for o in rows{
            need(i(&o["product_id"])?==pid as i64,"history_product")?;
            if o["client_order_id"]==cid{
                match_order(o,pid,cid,p)?;
                need(matches!(o["state"].as_str(),Some("closed"|"cancelled")),"history_terminal")?;
                if let Some(old)=&found{need(old==o,"history_conflicting_order")?;}else{found=Some(o.clone());}
            }
        }
        cursor=page_cursor(&r)?;
        if cursor.is_empty(){need(rows.len()<50,"history_full_page")?;return Ok(found);}
        need(seen.insert(cursor.clone()),"history_cursor")?;
    }Err("history_page_limit".into())
}
/// Historical fallback is permitted only for a previously reconciled
/// immutable terminal mapping (caller verifies the journal/account).
/// Never use it to resolve an unknown pending submission.
pub(crate) fn historical_terminal(api:&DemoReader,pid:u64,cid:&str,p:&Value,created:f64,saved:Option<&Value>)->R<Option<Value>>{
    let result=original(api,pid,cid,p,created);
    match result{
        Ok(Some(o))=>Ok(Some(o)),
        Ok(None)=>Ok(saved.cloned()),
        Err(e) if e=="HTTP_409:/v2/orders/history:api_error_unclassified"&&saved.is_some()=>Ok(saved.cloned()),
        Err(e)=>Err(e)
    }
}
pub fn read_proof(api:&DemoReader,pid:u64,cid:&str,p:&Value,created:f64)->R<Option<Evidence>>{
    crate::lead_lag_native::validate_payload(pid,p)?;
    need(p["client_order_id"]==cid&&created.is_finite()&&created>10.,"intent_identity")?;
    let Some(o)=original(api,pid,cid,p,created)?else{return Ok(None);};
    if !matches!(o["state"].as_str(),Some("closed"|"cancelled")){return Ok(None);}
    let oid=id(&o["id"])?;
    let mut cursor=String::new();let mut seen=HashSet::new();let mut found=BTreeMap::<String,Value>::new();
    for _ in 0..40{
        let q=format!("?product_ids={pid}&start_time={}&page_size=50{}",((created-10.)*1e6) as u64,if cursor.is_empty(){String::new()}else{format!("&after={}",urlencoding::encode(&cursor))});
        let r=api.get("/v2/fills",&q,true)?;
        let rows=r["result"].as_array().ok_or("fills_schema")?;
        for f in rows{
            need(i(&f["product_id"])?==pid as i64,"fill_product")?;
            if id(&f["order_id"]).ok().as_ref()!=Some(&oid){continue;}
            let at=chrono::DateTime::parse_from_rfc3339(f["created_at"].as_str().ok_or("fill_time")?).map_err(|_|"fill_time")?.timestamp_micros() as f64/1e6;
            need(at>=created-1.,"fill_precedes_intent")?;
            let fid=id(&f["id"])?;
            if let Some(old)=found.insert(fid,f.clone()){need(old==*f,"conflicting_fill")?;}
        }
        cursor=page_cursor(&r)?;
        if cursor.is_empty(){need(rows.len()<50,"fills_full_page")?;return Ok(Some(Evidence{order:o,fills:found.into_values().collect()}));}
        need(seen.insert(cursor.clone()),"fills_cursor")?;
    }Err("fills_page_limit".into())
}
pub(crate) fn page_cursor(v:&Value)->R<String>{
    need(v["meta"].as_object().is_some_and(|m|m.contains_key("after")),"pagination_schema")?;
    match &v["meta"]["after"]{Value::Null=>Ok(String::new()),Value::String(s) if !s.is_empty()&&s.len()<=4096=>Ok(s.clone()),_=>Err("pagination_cursor_schema".into())}
}
/// Wire contract used by the independent Python audit.
pub(crate) fn normalize_fill(f:&Value)->R<Value>{
    let t=chrono::DateTime::parse_from_rfc3339(f["created_at"].as_str().ok_or("fill_time")?).map_err(|_|"fill_time")?;
    let size=n(&f["size"])?;let price=n(&f["price"])?;let commission=n(&f["commission"])?;
    let raw=&f["meta_data"]["liquidation_fee_in_settling_asset"];
    let penalty=if raw.is_null()||raw.as_str()==Some(""){0.}else{n(raw)?};
    need(size>0.&&size.fract()==0.&&price>0.&&commission>=0.&&penalty>=0.&&matches!(f["fill_type"].as_str(),Some("normal"|"liquidation"|"adl"|"settlement")),"fill_values")?;
    side(&f["side"])?;
    let t=t.to_utc();
    let stamp=t.to_rfc3339_opts(if t.timestamp_subsec_micros()==0{chrono::SecondsFormat::Secs}else{chrono::SecondsFormat::Micros},false);
    Ok(json!({"fill_id":id(&f["id"])?,"order_id":id(&f["order_id"])?,"created_at":stamp,"size":size,"price":price,"side":f["side"],"commission":commission,"liquidation_charge":penalty,"fill_type":f["fill_type"]}))
}
pub(crate) fn all_fills(api:&DemoReader,pid:u64,created:f64)->R<Vec<Value>>{
    let mut rows=BTreeMap::<String,Value>::new();let mut cursor=String::new();let mut seen=HashSet::new();let mut complete=false;
    for _ in 0..40{
        let q=format!("?product_ids={pid}&start_time={}&page_size=50{}",((created-1.)*1e6) as u64,if cursor.is_empty(){String::new()}else{format!("&after={}",urlencoding::encode(&cursor))});
        let v=api.get("/v2/fills",&q,true)?;let a=v["result"].as_array().ok_or("fills_schema")?;
        for f in a{need(i(&f["product_id"])?==pid as i64,"fill_product")?;let fid=id(&f["id"])?;if let Some(old)=rows.insert(fid,f.clone()){need(old==*f,"conflicting_fill")?;}}
        cursor=page_cursor(&v)?;if cursor.is_empty(){need(a.len()<50,"fills_full_page")?;complete=true;break;}need(seen.insert(cursor.clone()),"fills_cursor")?;
    }
    need(complete,"fills_page_limit")?;
    Ok(rows.into_values().collect())
}
/// An already-flat position must have a complete chronological authenticated
/// fill trail. An unknown external close is recorded but hard-halted.
pub fn flat_exit_proof(api:&DemoReader,pid:u64,active:&Value,p:&Value,created:f64,saved:Option<&Value>)->R<Value>{
    let cid=active["entry_cid"].as_str().ok_or("entry_cid")?;
    crate::lead_lag_native::validate_payload(pid,p)?;
    let entry=historical_terminal(api,pid,cid,p,created,saved)?.ok_or("entry_proof_missing")?;
    match_order(&entry,pid,cid,p)?;
    need(matches!(entry["state"].as_str(),Some("closed"|"cancelled"))&&i(&entry["size"])?-i(&entry["unfilled_size"])?==i(&active["size"])?.abs(),"entry_terminal_quantity")?;
    let oid=id(&entry["id"])?;let rows=all_fills(api,pid,created)?;
    let proof=flat_sequence(pid,active,&oid,rows,created)?;
    if proof["reason"]=="native_stop_verified"{
        let stop=id(&active["stop_id"])?;let o=api.get(&format!("/v2/orders/{stop}"),"",false)?;
        need(owned_stop(&o,active,pid as i64)&&matches!(o["state"].as_str(),Some("closed"|"cancelled"))&&i(&o["size"])?-i(&o["unfilled_size"])?==i(&active["size"])?.abs(),"native_stop_fill_unverified")?;
    }Ok(proof)
}
fn flat_sequence(pid:u64,active:&Value,oid:&str,rows:Vec<Value>,created:f64)->R<Value>{
    let size=i(&active["size"])?;need(size!=0&&size.unsigned_abs()<=5,"active_size")?;
    let mut sorted=Vec::new();let mut seen=HashSet::new();
    for f in rows{need(i(&f["product_id"])?==pid as i64&&seen.insert(id(&f["id"])?),"fill_identity")?;
        let t=chrono::DateTime::parse_from_rfc3339(f["created_at"].as_str().ok_or("fill_time")?).map_err(|_|"fill_time")?.timestamp_micros();
        need(t as f64/1e6>=created-1.,"fill_precedes_entry")?;
        sorted.push((t,f));}
    sorted.sort_by_key(|r|r.0);
    let mut opened=0;let mut closed=0;let mut cost=0.;let mut entry_ids=Vec::new();let mut exits=Vec::new();
    let stop=id(&active["stop_id"]).ok();let mut all_stop=true;let mut liquidation=false;let mut forced=false;
    for(_,f)in sorted{
        let normalized=normalize_fill(&f)?;
        let q=i(&f["size"])?;let price=n(&f["price"])?;need(q>0&&q<=5&&price>0.&&n(&f["commission"])? >=0.,"fill_values")?;
        let direction=i64::from(side(&f["side"])?);let order=id(&f["order_id"])?;
        if order==oid{need(closed==0&&direction==size.signum()&&f["fill_type"]=="normal"&&normalized["liquidation_charge"]==0.,"entry_sequence")?;opened+=q;cost+=q as f64*price;entry_ids.push(id(&f["id"])?);}
        else{need(opened==size.abs()&&direction==-size.signum()&&closed+q<=opened,"ambiguous_exit_sequence")?;
            need(matches!(f["fill_type"].as_str(),Some("normal"|"liquidation"|"adl"|"settlement")),"exit_fill_type")?;
            liquidation|=f["fill_type"]=="liquidation";forced|=matches!(f["fill_type"].as_str(),Some("adl"|"settlement"));all_stop&=stop.as_ref()==Some(&order)&&f["fill_type"]=="normal";closed+=q;exits.push(normalized);
        }
    }
    need(opened==size.abs()&&closed==opened&&(cost/opened as f64-n(&active["entry"])?).abs()<=1e-6_f64.max(n(&active["entry"])?*1e-7),"flat_exit_coverage")?;
    let reason=if liquidation{"liquidation_verified"}else if forced{"exchange_forced_exit_verified"}else if all_stop{"native_stop_verified"}else{"external_close_verified"};
    Ok(json!({"reason":reason,"entry_cid":active["entry_cid"],"entry_order_id":oid,"entry_fill_ids":entry_ids,"closed_size":closed,"fills":exits}))
}
pub fn transition(pid:u64,tick:f64,action:&str,p:&Value,active:&Value,pos:&Value,orders:&[Value],e:&Evidence,age:f64)->R<Outcome>{
    need(tick.is_finite()&&tick>0.&&age.is_finite()&&age>=0.,"risk_terms")?;
    crate::lead_lag_native::validate_payload(pid,p)?;
    let cid=p["client_order_id"].as_str().ok_or("cid")?;let d=side(&p["side"])?;
    match_order(&e.order,pid,cid,p)?;
    let lots=u32::try_from(i(&p["size"])?).map_err(|_|"lots")?;
    let before=if active.is_null(){0}else{i(&active["size"])?};let close=p["reduce_only"]==true;
    need(if close{before!=0&&before.unsigned_abs()==u64::from(lots)&&before.signum()==-i64::from(d)&&action==if d==-1{"CLOSE_LONG"}else{"CLOSE_SHORT"}}else{before==0&&action==if d==1{"OPEN_LONG"}else{"OPEN_SHORT"}},"intent_action_mismatch")?;
    let size=i(&pos["size"])?;need(size.unsigned_abs()<=5&&(size==0||i(&pos["product_id"])?==pid as i64),"position_identity")?;
    let oid=id(&e.order["id"])?;let mut ids=Vec::with_capacity(e.fills.len());let mut order_ids=Vec::with_capacity(e.fills.len());
    for f in &e.fills{ids.push(id(&f["id"])?);order_ids.push(id(&f["order_id"])?);}
    let mut fills=Vec::with_capacity(e.fills.len());
    for (k,f) in e.fills.iter().enumerate(){
        let raw=&f["meta_data"]["liquidation_fee_in_settling_asset"];let penalty=if raw.is_null()||raw.as_str()==Some(""){0.}else{n(raw)?};
        fills.push(Fill{id:&ids[k],order_id:&order_ids[k],product:u64::try_from(i(&f["product_id"])?).map_err(|_|"fill_product")?,side:side(&f["side"])?,size:u32::try_from(i(&f["size"])?).map_err(|_|"fill_size")?,price:n(&f["price"])?,commission:n(&f["commission"])?,normal:f["fill_type"]=="normal"&&penalty==0.});
    }
    let unfilled=u32::try_from(i(&e.order["unfilled_size"])?).map_err(|_|"unfilled")?;
    let Some(proof)=verify(Expected{client_id:cid,product:pid,side:d,lots,before},Terminal{client_id:cid,order_id:&oid,product:pid,side:d,size:lots,unfilled,terminal:matches!(e.order["state"].as_str(),Some("closed"|"cancelled"))},&fills,size)else{return Ok(Outcome::AwaitEvidence);};
    if close{
        if size!=0{return Ok(Outcome::Halt{reason:"partial_or_unfilled_close"});}
        if orders.is_empty(){return Ok(Outcome::Settle{active:Value::Null,halt_after_close:None});}
        if orders.len()==1&&owned_stop(&orders[0],active,pid as i64){return Ok(Outcome::CancelOwnedStop{order_id:i(&orders[0]["id"])?});}
        return Ok(Outcome::Halt{reason:"foreign_order_after_close"});
    }
    if proof.filled==0{
        return Ok(if orders.is_empty(){Outcome::Settle{active:Value::Null,halt_after_close:None}}else{Outcome::Halt{reason:"unexpected_order_after_unfilled_entry"}});
    }
    let entry=n(&pos["entry_price"])?;
    let avg=proof.average.ok_or("entry_fill_price")?;
    need(entry>0.&&(entry-avg).abs()<=1e-6_f64.max(avg*1e-7),"entry_fill_price_mismatch")?;
    let stop=if orders.len()==1{Some(&orders[0])}else{None};
    let candidate=json!({"size":size,"entry":entry,"entry_cid":cid,"stop_id":stop.and_then(|o|i(&o["id"]).ok()),"stop_price":n(&p["bracket_stop_loss_price"])?});
    let valid=stop.is_some_and(|o|owned_stop(o,&candidate,pid as i64)&&number(&o["stop_price"]).is_some_and(|v|v>0.));
    if !valid{
        if orders.is_empty()&&age<12.{return Ok(Outcome::AwaitBracket);}
        let mut emergency=candidate;emergency["stop_id"]=Value::Null;emergency["emergency"]=true.into();
        return Ok(Outcome::Settle{active:emergency,halt_after_close:Some("unverified_native_bracket")});
    }
    let limit=n(&p["limit_price"])?;
    let bound_violation=f64::from(d)*(entry-limit)>1e-8;
    Ok(Outcome::Settle{active:candidate,halt_after_close:if bound_violation{Some("entry_price_bound_violated")}else{None}})
}
pub fn audit_fixture(v:&Value)->Value{
    normalize_fill(v).unwrap_or(Value::Null)
}
#[cfg(test)]mod tests{use super::*;
    fn payload(close:bool)->Value{let mut p=json!({"product_id":7,"size":5,"side":if close{"sell"}else{"buy"},"client_order_id":"llb-0123456789abcdef01234567","reduce_only":close,"order_type":if close{"market_order"}else{"limit_order"}});
        if !close{p["time_in_force"]="ioc".into();p["limit_price"]="80010".into();p["bracket_stop_loss_price"]="73500".into();p["bracket_stop_trigger_method"]="mark_price".into();}p}
    fn proof(p:&Value,filled:u64)->Evidence{Evidence{order:json!({"id":99,"client_order_id":p["client_order_id"],"product_id":7,"side":p["side"],"size":5,"unfilled_size":5-filled,"state":"closed"}),fills:if filled>0{vec![json!({"id":"f1","order_id":99,"product_id":7,"side":p["side"],"size":filled,"price":"80001","commission":"0.1","fill_type":"normal"})]}else{vec![]}}}
    fn stop(size:u64)->Value{json!({"id":100,"product_id":7,"side":"sell","size":size,"reduce_only":true,"stop_order_type":"stop_loss_order","stop_trigger_method":"mark_price","stop_price":"73500"})}
    #[test]fn audit_fill_contract_and_cursor_validation(){
        let f=json!({"id":"f1","order_id":99,"created_at":"2026-12-10T00:00:01.123Z","side":"sell","size":"2","price":"80001","commission":"0.1","fill_type":"normal"});
        let n=normalize_fill(&f).unwrap();assert_eq!(n,json!({"fill_id":"f1","order_id":"99","created_at":"2026-12-10T00:00:01.123000+00:00","side":"sell","size":2.,"price":80001.,"commission":0.1,"fill_type":"normal","liquidation_charge":0.}));
        assert!(page_cursor(&json!({"meta":{"after":null}})).unwrap().is_empty());assert!(page_cursor(&json!({"meta":{}})).is_err());assert!(page_cursor(&json!({"meta":{"after":1}})).is_err());
        let mut f=f;f["meta_data"]=json!({"liquidation_fee_in_settling_asset":"NaN"});assert!(normalize_fill(&f).is_err());
    }
    #[test]fn native_stop_flat_exit_requires_complete_ordered_actual_fills(){
        let active=json!({"size":2,"entry":80001.,"stop_id":100,"entry_cid":"entry"});
        let a=json!({"id":"e1","order_id":99,"product_id":7,"side":"buy","size":2,"price":"80001","commission":"0.1","fill_type":"normal","created_at":"2026-12-10T00:00:01Z"});
        let z=json!({"id":"z1","order_id":100,"product_id":7,"side":"sell","size":2,"price":"73500","commission":"0.1","fill_type":"normal","created_at":"2026-12-10T00:00:02Z"});
        let created=chrono::DateTime::parse_from_rfc3339("2026-12-10T00:00:00Z").unwrap().timestamp() as f64;
        let proof=flat_sequence(7,&active,"99",vec![z.clone(),a.clone()],created).unwrap();
        assert_eq!(proof["reason"],"native_stop_verified");assert_eq!(proof["closed_size"],2);
        assert!(flat_sequence(7,&active,"99",vec![a.clone()],created).is_err());
        assert!(flat_sequence(7,&active,"99",vec![z.clone(),z.clone(),a.clone()],created).is_err());
        let mut foreign=z.clone();foreign["order_id"]=101.into();
        assert_eq!(flat_sequence(7,&active,"99",vec![a.clone(),foreign],created).unwrap()["reason"],"external_close_verified");
        let mut wrong=z;wrong["size"]=1.into();assert!(flat_sequence(7,&active,"99",vec![a,wrong],created).is_err());
    }
    #[test]fn partial_entry_and_unverified_bracket(){let p=payload(false);let e=proof(&p,2);let pos=json!({"size":2,"product_id":7,"entry_price":"80001"});
        let a=transition(7,0.5_f64,"OPEN_LONG",&p,&Value::Null,&pos,&[stop(2)],&e,2.).unwrap();
        assert!(matches!(a,Outcome::Settle{halt_after_close:None,..}));
        assert_eq!(transition(7,0.5,"OPEN_LONG",&p,&Value::Null,&pos,&[],&e,2.).unwrap(),Outcome::AwaitBracket);
        assert!(matches!(transition(7,0.5,"OPEN_LONG",&p,&Value::Null,&pos,&[],&e,13.).unwrap(),Outcome::Settle{halt_after_close:Some("unverified_native_bracket"),..}));
        let mut e2=e;e2.fills.clear();assert_eq!(transition(7,0.5,"OPEN_LONG",&p,&Value::Null,&pos,&[stop(2)],&e2,2.).unwrap(),Outcome::AwaitEvidence);
    }
    #[test]fn close_requires_fills_and_owned_stop_cancel(){let p=payload(true);let active=json!({"size":5,"stop_id":100,"entry":80000.,"entry_cid":"entry"});let flat=json!({"size":0});let e=proof(&p,5);
        assert_eq!(transition(7,0.5,"CLOSE_LONG",&p,&active,&flat,&[stop(5)],&e,1.).unwrap(),Outcome::CancelOwnedStop{order_id:100});
        assert!(matches!(transition(7,0.5,"CLOSE_LONG",&p,&active,&flat,&[],&e,1.).unwrap(),Outcome::Settle{active:Value::Null,..}));
        let pos=json!({"size":3,"product_id":7});assert_eq!(transition(7,0.5,"CLOSE_LONG",&p,&active,&pos,&[],&proof(&p,2),1.).unwrap(),Outcome::Halt{reason:"partial_or_unfilled_close"});
        let mut foreign=stop(5);foreign["id"]=101.into();assert_eq!(transition(7,0.5,"CLOSE_LONG",&p,&active,&flat,&[foreign],&e,1.).unwrap(),Outcome::Halt{reason:"foreign_order_after_close"});
    }
}
