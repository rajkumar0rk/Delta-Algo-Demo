//! Strict pure order/fill attribution validator. Only a verified terminal order
//! and matching exchange inventory may constitute a reconciliation proof.
#[derive(Clone,Debug)]
pub struct Expected<'a>{pub client_id:&'a str,pub product:u64,pub side:i8,pub lots:u32,pub before:i64}
#[derive(Clone,Debug)]
pub struct Terminal<'a>{pub client_id:&'a str,pub order_id:&'a str,pub product:u64,pub side:i8,pub size:u32,pub unfilled:u32,pub terminal:bool}
#[derive(Clone,Debug)]
pub struct Fill<'a>{pub id:&'a str,pub order_id:&'a str,pub product:u64,pub side:i8,pub size:u32,pub price:f64,pub commission:f64,pub normal:bool}
#[derive(Debug,PartialEq)]pub struct Proof{pub filled:u32,pub position:i64,pub average:Option<f64>,pub commission:f64}
pub fn verify(e:Expected<'_>,o:Terminal<'_>,fills:&[Fill<'_>],position:i64)->Option<Proof>{
    if ![-1,1].contains(&e.side)||e.lots==0||e.product==0||e.client_id.is_empty()||o.order_id.is_empty()||o.client_id!=e.client_id||o.product!=e.product||o.side!=e.side||o.size!=e.lots||o.unfilled>o.size||!o.terminal{return None;}
    let filled=o.size-o.unfilled;
    let mut total=0u32;let mut notional=0.;let mut commission=0.;
    let mut ids=std::collections::HashSet::new();
    for f in fills{
        if f.order_id!=o.order_id||f.product!=e.product||f.side!=e.side||!f.normal||f.id.is_empty()||!ids.insert(f.id)||f.size==0||!f.price.is_finite()||f.price<=0.||!f.commission.is_finite()||f.commission<0.{return None;}
        total=total.checked_add(f.size)?;notional+=f.price*f64::from(f.size);commission+=f.commission;
    }
    if total!=filled||e.before.checked_add(i64::from(e.side)*i64::from(filled))?!=position||!notional.is_finite()||!commission.is_finite(){return None;}
    Some(Proof{filled,position,average:if filled==0{None}else{Some(notional/f64::from(filled))},commission})
}
#[cfg(test)]mod tests{use super::*;#[test]fn rejects_missing_duplicate_and_wrong_inventory(){
    let e=Expected{client_id:"x1",product:3,side:1,lots:1,before:0};
    let o=Terminal{client_id:"x1",order_id:"42",product:3,side:1,size:1,unfilled:0,terminal:true};
    let f=Fill{id:"a",order_id:"42",product:3,side:1,size:1,price:3745.,commission:0.01,normal:true};
    assert!(verify(e.clone(),o.clone(),&[],1).is_none());
    assert!(verify(e.clone(),o.clone(),&[f.clone(),f.clone()],1).is_none());
    assert!(verify(e.clone(),o.clone(),&[f.clone()],0).is_none());
    assert_eq!(verify(e,o,&[f],1).unwrap().average,Some(3745.));
}}
