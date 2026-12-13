//! Shared per-account margin reservations. No order submission; a reservation
//! must remain held until authenticated terminal reconciliation.
use std::collections::HashMap;
#[derive(Clone,Copy,Debug,PartialEq,Eq,Hash)]pub enum Symbol{Btc,Eth,Xaut}
#[derive(Clone,Copy,Debug)]pub struct Config{pub symbol:Symbol,pub leverage:u32,pub lots:u32,pub contract_value:f64,pub budget:f64,pub needs_native_stop:bool}
impl Config{
    pub fn sub1(symbol:Symbol)->Self{match symbol{
        Symbol::Btc=>Self{symbol,leverage:10,lots:5,contract_value:0.001,budget:100.,needs_native_stop:true},
        Symbol::Eth=>Self{symbol,leverage:10,lots:5,contract_value:0.01,budget:100.,needs_native_stop:true},
        Symbol::Xaut=>Self{symbol,leverage:1,lots:1,contract_value:0.001,budget:100.,needs_native_stop:false},
    }}
}
#[derive(Clone,Copy,Debug)]pub struct Evidence{pub identity_verified:bool,pub isolated:bool,pub demo:bool,pub available:f64,pub age_s:f64,pub product_flat:bool,pub open_orders:u32,pub leverage:u32}
#[derive(Clone,Copy,Debug)]pub struct Quote{pub bid:f64,pub ask:f64,pub bid_size:f64,pub ask_size:f64,pub age_s:f64}
#[derive(Debug,PartialEq,Eq)]pub enum Rejection{UnverifiedAccount,StaleEvidence,NonFlat,Leverage,InvalidQuote,Spread,Depth,Budget,StopRequired,AlreadyReserved}
#[derive(Default)]pub struct Wallet{reserved:HashMap<Symbol,f64>}
impl Wallet{
    pub fn total(&self)->f64{self.reserved.values().sum()}
    pub fn reserve(&mut self,c:Config,e:Evidence,q:Quote,side:i8,fee_rate:f64,native_stop_verified:bool)->Result<f64,Rejection>{
        if !e.demo||!e.identity_verified||!e.isolated{return Err(Rejection::UnverifiedAccount);}
        if !(0.0..=2.0).contains(&e.age_s)||!(0.0..=2.0).contains(&q.age_s){return Err(Rejection::StaleEvidence);}
        if !e.product_flat||e.open_orders!=0{return Err(Rejection::NonFlat);}
        if e.leverage!=c.leverage||c.leverage==0{return Err(Rejection::Leverage);}
        if ![-1,1].contains(&side)||![q.bid,q.ask,q.bid_size,q.ask_size,c.contract_value,c.budget].iter().all(|x|x.is_finite()&&*x>0.)||q.ask<q.bid||c.lots==0||!fee_rate.is_finite()||fee_rate<0.{return Err(Rejection::InvalidQuote);}
        if c.symbol==Symbol::Xaut&&(q.ask-q.bid)/((q.ask+q.bid)/2.)>0.0002{return Err(Rejection::Spread);}
        if q.bid_size.min(q.ask_size)<f64::from(c.lots){return Err(Rejection::Depth);}
        if c.needs_native_stop&&!native_stop_verified{return Err(Rejection::StopRequired);}
        if self.reserved.contains_key(&c.symbol){return Err(Rejection::AlreadyReserved);}
        let n=q.ask*f64::from(c.lots)*c.contract_value;
        let amount=n/f64::from(c.leverage)+n*fee_rate*2.;
        if !amount.is_finite()||!e.available.is_finite()||amount>c.budget||amount+self.total()>e.available{return Err(Rejection::Budget);}
        self.reserved.insert(c.symbol,amount);Ok(amount)
    }
    /// Caller must have proved terminal disposition; never release on transport error.
    pub fn release_verified(&mut self,symbol:Symbol,terminal_verified:bool)->bool{terminal_verified&&self.reserved.remove(&symbol).is_some()}
}
#[cfg(test)]mod tests{use super::*;
#[test]fn account_reservation_is_conservative(){
    let mut w=Wallet::default();let c=Config::sub1(Symbol::Btc);
    let e=Evidence{identity_verified:true,isolated:true,demo:true,available:100.,age_s:0.,product_flat:true,open_orders:0,leverage:10};
    let q=Quote{bid:80000.,ask:80001.,bid_size:5.,ask_size:5.,age_s:0.};
    assert_eq!(w.reserve(c,e,q,1,0.00059,false),Err(Rejection::StopRequired));
    assert!(w.reserve(c,e,q,1,0.00059,true).is_ok());
    assert_eq!(w.reserve(c,e,q,1,0.00059,true),Err(Rejection::AlreadyReserved));
    assert!(!w.release_verified(Symbol::Btc,false));assert!(w.total()>0.);
    assert!(w.release_verified(Symbol::Btc,true));assert_eq!(w.total(),0.);
}}
