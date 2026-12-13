//! Exact Lead-Lag B decision and native bracket protection primitives.
//! The exchange lifecycle is intentionally separate: these functions never
//! submit orders, adopt foreign inventory, or cancel protective orders.
use crate::{Action,Asset,Quote,lead_lag};
use rust_decimal::{Decimal,prelude::ToPrimitive};
use serde_json::{Value,json};
use std::str::FromStr;
fn num(v:&Value)->Option<f64>{v.as_f64().or_else(||v.as_str()?.parse().ok()).filter(|v|v.is_finite())}
fn positive(v:f64)->bool{v.is_finite()&&v>0.}
fn age(v:f64,max:f64)->bool{(0.0..=max).contains(&v)}
fn tick_round(price:f64,tick:f64,up:bool)->Option<f64>{
    if !positive(price)||!positive(tick){return None;}
    let p=Decimal::from_str(&price.to_string()).ok()?;
    let t=Decimal::from_str(&tick.to_string()).ok()?;
    let q=p.checked_div(t)?;
    (if up{q.ceil()}else{q.floor()}).checked_mul(t)?.to_f64().filter(|x|positive(*x))
}
fn lot(asset:Asset)->Option<f64>{match asset{Asset::Btc=>Some(0.001),Asset::Eth=>Some(0.01),_=>None}}
pub fn decision(asset:Asset,h:&Value,q:&Value,owned:i64,now:f64)->Action{
    fn checked(asset:Asset,h:&Value,q:&Value,owned:i64,now:f64)->Option<Action>{
        if owned.unsigned_abs()>5{return None;}
        let s=&h["latest_live"];
        if s["mode"]!="synchronized_l1"||h["connected"]["binance_book"]!=true||h["connected"]["delta"]!=true{return None;}
        let observed=num(&s["signal_observed_at"])?;
        let bb=num(&s["binance_bid"])?;let ba=num(&s["binance_ask"])?;
        let db=num(&s["delta_bid"])?;let da=num(&s["delta_ask"])?;
        let bid=num(&q["bid"])?;let ask=num(&q["ask"])?;
        let bs=num(&q["bid_size"])?;let asz=num(&q["ask_size"])?;
        if !age(now-observed,2.)||!age(now-num(&q["timestamp"])?,2.)||!age(num(&h["loop_age_s"])?,1.)
            ||!age(num(&h["binance_book_age_s"])?,2.)||!age(num(&h["market"]["quote_age_s"])?,2.)||!age(num(&s["skew_s"])?,1.){return None;}
        if !(positive(bb)&&bb<=ba&&positive(db)&&db<=da&&positive(bid)&&bid<=ask&&positive(bs)&&positive(asz)){return None;}
        // The source ages have already been checked. The quote adapters below
        // carry only the synchronized production prices, never Demo spreads.
        let b=Quote{at:observed,observed,bid:bb,ask:ba,bid_size:1.,ask_size:1.};
        let d=Quote{at:observed,observed,bid:db,ask:da,bid_size:1.,ask_size:1.};
        let a=lead_lag(asset,owned.signum() as i8,b,d,now);
        let size=if owned==0{5.}else{owned.unsigned_abs() as f64};
        if matches!(a,Action::OpenLong|Action::CloseShort)&&asz<size{return None;}
        if matches!(a,Action::OpenShort|Action::CloseLong)&&bs<size{return None;}
        if owned==0&&bid.max(ask)*lot(asset)?*5./10.>100.{return None;}
        Some(a)
    }
    checked(asset,h,q,owned,now).unwrap_or(Action::Hold)
}
#[derive(Clone,Copy,Debug,PartialEq)]
pub struct Bracket{pub limit:f64,pub stop:f64}
pub fn bounded_entry(asset:Asset,bid:f64,ask:f64,mark:f64,side:i8,lev:f64,maintenance_pct:f64,tick:f64)->Option<Bracket>{
    if ![bid,ask,mark,lev,maintenance_pct,tick].iter().all(|v|positive(*v))||bid>ask||![-1,1].contains(&side){return None;}
    let im=1./lev;let m=maintenance_pct/100.;
    if m>=im{return None;}
    let limit=if side==1{tick_round(ask*(1.+0.0005),tick,false)?}else{tick_round(bid*(1.-0.0005),tick,true)?};
    if (side==1&&limit<ask)||(side==-1&&limit>bid){return None;}
    let reference=if side==1{limit.max(mark)}else{limit.min(mark)};
    let old=if side==1{reference*(1.-im)/(1.-m)}else{reference*(1.+im)/(1.+m)};
    let relative=if side==1{reference*(1.-im+m)}else{reference*(1.+im-m)};
    let conservative=if side==1{old.max(relative)}else{old.min(relative)};
    let minimum=match asset{Asset::Btc=>1.,Asset::Eth=>0.2,_=>return None};
    let buffer=minimum+reference*0.005;
    let stop=tick_round(conservative+f64::from(side)*buffer,tick,side==1)?;
    if f64::from(side)*(mark-stop)<=0.{return None;}
    Some(Bracket{limit,stop})
}
pub fn actual_required_stop(asset:Asset,side:i8,entry:f64,liquidation:f64,tick:f64)->Option<f64>{
    if !positive(entry)||!positive(liquidation)||![-1,1].contains(&side)||f64::from(side)*(entry-liquidation)<=0.{return None;}
    let buffer=match asset{Asset::Btc=>1.,Asset::Eth=>0.2,_=>return None};
    tick_round(liquidation+f64::from(side)*buffer,tick,side==1)
}
fn int(v:&Value)->Option<i64>{let x=num(v)?;if x.fract()==0.&&x.abs()<9e15{Some(x as i64)}else{None}}
pub fn owned_stop(order:&Value,active:&Value,product:i64)->bool{
    let Some(size)=int(&active["size"]) else{return false;};
    if size==0||size.unsigned_abs()>5||product<=0{return false;}
    int(&order["product_id"])==Some(product)&&order["reduce_only"]==true&&order["side"]==if size>0{"sell"}else{"buy"}
        &&order["stop_order_type"]=="stop_loss_order"&&order["stop_trigger_method"]=="mark_price"
        &&int(&order["size"])==Some(size.abs())&&int(&order["id"]).zip(int(&active["stop_id"])).is_some_and(|(a,b)|a>0&&a==b)
}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum Protection{Verified,TightenOnce,ReduceOnlyExit,HaltForeign,AwaitFlatExitProof}
/// Decide protection remediation. No mutation here. A caller must independently
/// refresh position, mark and order and durably record a single tighten attempt.
pub fn protection(asset:Asset,product:i64,active:&Value,size:i64,orders:&[Value],liq:Option<f64>,mark:Option<f64>,tick:f64,amend_attempted:bool)->Protection{
    if size==0{return Protection::AwaitFlatExitProof;}
    if int(&active["size"])!=Some(size){return Protection::HaltForeign;}
    if orders.is_empty(){return Protection::ReduceOnlyExit;}
    if orders.len()!=1||!owned_stop(&orders[0],active,product){return Protection::HaltForeign;}
    let side=size.signum() as i8;
    let Some(desired)=num(&active["entry"]).and_then(|entry|actual_required_stop(asset,side,entry,liq?,tick)) else{return Protection::ReduceOnlyExit;};
    let Some(old)=num(&orders[0]["stop_price"]).filter(|v|positive(*v)) else{return Protection::ReduceOnlyExit;};
    if f64::from(side)*(old-desired)>=0.{return Protection::Verified;}
    if !amend_attempted&&orders[0]["state"]=="pending"&&int(&orders[0]["unfilled_size"])==Some(size.abs())&&mark.is_some_and(|m|positive(m)&&f64::from(side)*(m-desired)>0.){
        Protection::TightenOnce
    }else{Protection::ReduceOnlyExit}
}
pub fn fixture(v:&Value)->Value{
    let asset=if v["asset"]=="BTC"{Asset::Btc}else{Asset::Eth};
    match v["kind"].as_str(){
        Some("decision")=>json!(decision(asset,&v["health"],&v["quote"],v["owned"].as_i64().unwrap(),v["now"].as_f64().unwrap()).name()),
        Some("bracket")=>{
            let n=|k:&str|v[k].as_f64().unwrap();
            bounded_entry(asset,n("bid"),n("ask"),n("mark"),v["side"].as_i64().unwrap() as i8,n("leverage"),n("maintenance"),n("tick")).map_or(Value::Null,|b|json!([b.limit,b.stop]))
        },
        Some("owned_stop")=>json!(owned_stop(&v["order"],&v["active"],v["product"].as_i64().unwrap())),
        _=>Value::Null
    }
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn native_stop_requires_ownership_and_buffer(){
        let a=json!({"size":2,"entry":80000.,"stop_id":21});
        let o=json!({"id":21,"product_id":7,"side":"sell","size":2,"unfilled_size":2,"reduce_only":true,"stop_order_type":"stop_loss_order","stop_trigger_method":"mark_price","stop_price":72000.,"state":"pending"});
        assert_eq!(protection(Asset::Btc,7,&a,2,&[o.clone()],Some(72000.),Some(80000.),0.5,false),Protection::TightenOnce);
        assert_eq!(protection(Asset::Btc,7,&a,2,&[o.clone()],Some(72000.),Some(80000.),0.5,true),Protection::ReduceOnlyExit);
        assert_eq!(protection(Asset::Btc,8,&a,2,&[o.clone()],Some(72000.),Some(80000.),0.5,false),Protection::HaltForeign);
        assert_eq!(protection(Asset::Btc,7,&a,0,&[],None,None,0.5,false),Protection::AwaitFlatExitProof);
    }
}
