//! Conservative, read-only automatic rearm policy for a temporary
//! liquidation-evidence failure. Never retry a write or infer a fill from flat.
use crate::{demo_read::{DemoReader,number},lead_reconcile::{historical_terminal,all_fills},lead_lag_native::validate_payload};
use serde_json::{Value,json};
use std::collections::HashSet;
type R<T>=Result<T,String>;
pub const REASON:&str="temporary_liquidation_evidence_unavailable";
pub const COOLDOWN:f64=30.;
pub const INTERVAL:f64=5.;
pub const REPEAT_WINDOW:f64=900.;
pub const REQUIRED:u8=3;
fn need(b:bool,e:&str)->R<()>{if b{Ok(())}else{Err(e.into())}}
fn n(v:&Value)->R<f64>{number(v).ok_or("recovery_number".into())}
fn i(v:&Value)->R<i64>{let n=n(v)?;need(n.fract()==0.&&n.abs()<9e15,"recovery_integer")?;Ok(n as i64)}
fn id(v:&Value)->R<String>{v.as_u64().map(|n|n.to_string()).or_else(||v.as_str().filter(|s|!s.is_empty()&&s.len()<=128&&s.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'||b==b'_')).map(str::to_owned)).ok_or("recovery_id".into())}
pub fn transient(e:&str)->bool{
    matches!(e,"timeout"|"transport_error"|"unavailable"|"stale_protection_snapshot"|"private_event_during_read"|"recovery_stale_snapshot"|"recovery_transport_unavailable"|"recovery_order_unavailable")
        ||[429,500,502,503,504].iter().any(|s|e.starts_with(&format!("HTTP_{s}:")))
        ||matches!(e,"HTTP_400:/v2/orders/client_order_id/:id:order_not_found"|"HTTP_404:/v2/orders/client_order_id/:id:order_not_found")
}
#[derive(Clone,Debug)]pub struct Intent{pub cid:String,pub action:String,pub payload:Value,pub status:String,pub at:f64}
fn direction(pid:u64,e:&Intent,c:&Intent)->R<i64>{
    validate_payload(pid,&e.payload)?;validate_payload(pid,&c.payload)?;
    let d=match(e.action.as_str(),c.action.as_str(),e.payload["side"].as_str(),c.payload["side"].as_str()){
        ("OPEN_LONG","CLOSE_LONG",Some("buy"),Some("sell"))=>1,
        ("OPEN_SHORT","CLOSE_SHORT",Some("sell"),Some("buy"))=>-1,_=>return Err("recovery_pair_direction".into())};
    let q=i(&c.payload["size"])?;
    need(e.status=="reconciled"&&c.status=="reconciled"&&e.cid!=c.cid&&e.payload["client_order_id"]==e.cid&&c.payload["client_order_id"]==c.cid&&e.at.is_finite()&&c.at.is_finite()&&e.at>10.&&e.at<c.at&&e.payload["reduce_only"]==false&&c.payload["reduce_only"]==true&&q>0&&q<=i(&e.payload["size"])?,"recovery_pair_identity")?;
    Ok(d)
}
fn order(pid:u64,r:&Intent,o:&Value,qty:i64)->R<String>{
    need(o["client_order_id"]==r.cid&&i(&o["product_id"])?==pid as i64&&o["side"]==r.payload["side"]&&o["reduce_only"]==r.payload["reduce_only"]&&matches!(o["state"].as_str(),Some("closed"|"cancelled"))&&i(&o["size"])?==i(&r.payload["size"])?&&i(&o["unfilled_size"])? >=0&&i(&o["size"])?-i(&o["unfilled_size"])?==qty,"recovery_terminal_identity")?;
    id(&o["id"])
}
pub fn pair(pid:u64,e:&Intent,c:&Intent,eo:&Value,co:&Value,rows:Vec<Value>)->R<Value>{
    let d=direction(pid,e,c)?;let qty=i(&c.payload["size"])?;
    let ei=order(pid,e,eo,qty)?;let ci=order(pid,c,co,qty)?;
    need(ei!=ci,"recovery_duplicate_order")?;
    let mut timed=Vec::new();let mut seen=HashSet::new();
    for f in rows{
        let fid=id(&f["id"])?;need(seen.insert(fid)&&i(&f["product_id"])?==pid as i64&&f["fill_type"]=="normal"&&n(&f["price"])? >0.&&n(&f["commission"])? >=0.,"recovery_fill_identity")?;
        let penalty=&f["meta_data"]["liquidation_fee_in_settling_asset"];need(penalty.is_null()||number(penalty)==Some(0.),"recovery_liquidation_charge")?;
        let at=chrono::DateTime::parse_from_rfc3339(f["created_at"].as_str().ok_or("recovery_fill_time")?).map_err(|_|"recovery_fill_time")?.timestamp_micros();
        need(at as f64/1e6>=e.at-1.,"recovery_fill_before_entry")?;
        timed.push((at,f));
    }
    timed.sort_by_key(|(at,_)|*at);
    let(mut opened,mut closed)=(0,0);let mut last_entry=None;let mut opens=Vec::new();let mut exits=Vec::new();
    for(at,f)in timed{
        let q=i(&f["size"])?;need(q>0&&q<=qty,"recovery_fill_size")?;
        let fd=match f["side"].as_str(){Some("buy")=>1,Some("sell")=>-1,_=>return Err("recovery_fill_side".into())};let oid=id(&f["order_id"])?;
        if oid==ei&&fd==d&&closed==0&&opened+q<=qty{opened+=q;last_entry=Some(at);opens.push(id(&f["id"])?);}
        else if oid==ci&&fd==-d&&opened==qty&&closed+q<=qty&&last_entry.is_some_and(|a|at>a)&&at as f64/1e6>=c.at-1.{closed+=q;exits.push(crate::lead_reconcile::normalize_fill(&f)?);}
        else{return Err("recovery_foreign_or_ambiguous_fill".into());}
    }
    need(opened==qty&&closed==qty,"recovery_fill_coverage")?;
    Ok(json!({"entry_cid":e.cid,"close_cid":c.cid,"entry_order_id":ei,"close_order_id":ci,"entry_fill_ids":opens,"exit_fills":exits,"contracts":qty}))
}
pub fn read_pair(api:&DemoReader,pid:u64,e:&Intent,c:&Intent,saved_entry:Option<&Value>,saved_close:Option<&Value>)->R<Value>{
    direction(pid,e,c)?;
    let eo=historical_terminal(api,pid,&e.cid,&e.payload,e.at,saved_entry)?.ok_or("recovery_order_unavailable")?;
    let co=historical_terminal(api,pid,&c.cid,&c.payload,c.at,saved_close)?.ok_or("recovery_order_unavailable")?;
    pair(pid,e,c,&eo,&co,all_fills(api,pid,e.at)?)
}
/// In-memory consecutive evidence. Restart always resets probes, while the
/// cooldown and consumed close IDs are durable in SQLite.
#[derive(Default)]pub struct Probes{pub count:u8,last:Option<f64>,proof:Option<Value>}
impl Probes{
    pub fn reset(&mut self){*self=Self::default();}
    pub fn due(&self,t:f64,eligible:f64)->bool{t.is_finite()&&eligible.is_finite()&&t>=eligible&&self.last.is_none_or(|a|t-a>=INTERVAL)}
    pub fn start(&mut self,t:f64){self.last=Some(t);}
    pub fn failed(&mut self){self.count=0;self.proof=None;}
    pub fn success(&mut self,p:Value)->bool{
        if self.proof.as_ref().is_some_and(|old|old!=&p){self.count=0;}
        self.proof=Some(p);self.count=(self.count+1).min(REQUIRED);self.count==REQUIRED
    }
}
/// Offline replay only: no credential or network access.
pub fn fixture(v:&Value)->Value{
    let read=|a:&Value|->Option<Intent>{Some(Intent{cid:a["cid"].as_str()?.into(),action:a["action"].as_str()?.into(),payload:a["payload"].clone(),status:a["status"].as_str()?.into(),at:a["at"].as_f64()?})};
    let (Some(e),Some(c),Some(pid),Some(rows))=(read(&v["entry"]),read(&v["close"]),v["pid"].as_u64(),v["rows"].as_array())else{return Value::Null;};
    pair(pid,&e,&c,&v["entry_order"],&v["close_order"],rows.clone()).unwrap_or(Value::Null)
}
#[cfg(test)]mod tests{
    use super::*;
    fn fixtures()->(Intent,Intent,Value,Value,Vec<Value>){
        let ec="llb-0123456789abcdef01234567";let cc="llb-1123456789abcdef01234567";let t=1796860800.;
        let ep=json!({"product_id":7,"size":5,"side":"buy","order_type":"limit_order","reduce_only":false,"client_order_id":ec,"time_in_force":"ioc","limit_price":"80010","bracket_stop_loss_price":"73500","bracket_stop_trigger_method":"mark_price"});
        let cp=json!({"product_id":7,"size":2,"side":"sell","order_type":"market_order","reduce_only":true,"client_order_id":cc});
        let eo=json!({"id":99,"product_id":7,"size":5,"unfilled_size":3,"side":"buy","reduce_only":false,"client_order_id":ec,"state":"closed"});
        let co=json!({"id":100,"product_id":7,"size":2,"unfilled_size":0,"side":"sell","reduce_only":true,"client_order_id":cc,"state":"closed"});
        let f=|id,oid,side,at|json!({"id":id,"order_id":oid,"product_id":7,"side":side,"size":2,"price":"80001","commission":"0.1","fill_type":"normal","created_at":at});
        (Intent{cid:ec.into(),action:"OPEN_LONG".into(),payload:ep,status:"reconciled".into(),at:t},Intent{cid:cc.into(),action:"CLOSE_LONG".into(),payload:cp,status:"reconciled".into(),at:t+5.},eo,co,vec![f("a",99,"buy","2026-12-10T00:00:01Z"),f("b",100,"sell","2026-12-10T00:00:06Z")])
    }
    #[test]fn pair_requires_exact_full_normal_fills(){
        let(e,c,eo,co,rows)=fixtures();assert_eq!(pair(7,&e,&c,&eo,&co,rows.clone()).unwrap()["contracts"],2);
        assert!(pair(7,&e,&c,&eo,&co,vec![rows[0].clone()]).is_err());
        for (key,val) in [("order_id",json!(101)),("fill_type",json!("liquidation")),("size",json!(1)),("side",json!("buy")),("product_id",json!(8)),("created_at",json!("2026-12-10T00:00:00Z"))]{
            let mut a=rows.clone();a[1][key]=val;assert!(pair(7,&e,&c,&eo,&co,a).is_err());
        }
        let mut a=rows.clone();a.push(rows[1].clone());assert!(pair(7,&e,&c,&eo,&co,a).is_err());
        let mut a=rows.clone();a[1]["meta_data"]=json!({"liquidation_fee_in_settling_asset":"0.01"});assert!(pair(7,&e,&c,&eo,&co,a).is_err());
        let mut o=co.clone();o["reduce_only"]=false.into();assert!(pair(7,&e,&c,&eo,&o,rows).is_err());
    }
    #[test]fn cooldown_three_probes_and_restart(){
        let mut p=Probes::default();let v=json!({"close_cid":"c"});
        assert!(!p.due(129.99,130.));assert!(p.due(130.,130.));p.start(130.);assert!(!p.success(v.clone()));
        assert!(!p.due(134.99,130.));p.start(135.);assert!(!p.success(v.clone()));p.failed();assert_eq!(p.count,0);
        p.start(140.);assert!(!p.success(v.clone()));p.start(145.);assert!(!p.success(v.clone()));p.start(150.);assert!(p.success(v));
        p.reset();assert_eq!(p.count,0);
    }
    #[test]fn only_transient_errors_are_recoverable(){assert!(transient("timeout"));assert!(transient("HTTP_503:/v2/fills:api_error_unclassified"));assert!(!transient("HTTP_401:/v2/fills:api_error_unclassified"));assert!(!transient("recovery_foreign_or_ambiguous_fill"));assert!(!transient("invalid_number"));}
}
