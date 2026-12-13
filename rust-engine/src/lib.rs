//! Allocation-free signal kernels and explicit order-intent lifecycle.
//! Demo-only migration; native writer requires explicit guarded activation.
#![forbid(unsafe_code)]
pub mod book;
pub mod durable;
pub mod signing;
pub mod indicators;
pub mod retest;
pub mod relay;
pub mod native_l2_relay;
pub mod native_public_hub;
pub mod support_probe;
pub mod native_observer;
pub mod native_dashboard;
pub mod native_options;
pub mod demo_read;
pub mod eth_exit;
pub mod rsi;
pub mod reconcile;
pub mod risk;
pub mod outbox;
pub mod xaut_runtime;
pub mod lead_lag_execution;
pub mod r19_paper;
pub mod signal_transport;
pub mod demo_ws;
pub mod oi_paper;
pub mod lead_lag_paper;
pub mod production_ws;
pub mod lead_lag_native;
pub mod eth_paper;
pub mod paper_runtime;
pub mod lead_reconcile;
pub mod oi_runtime;
pub const NS: u64 = 1_000_000_000;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Asset { Btc, Eth, Xaut }
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action { Hold, OpenLong, OpenShort, CloseLong, CloseShort }
impl Action {
    pub fn name(self) -> &'static str {
        match self { Self::Hold=>"HOLD", Self::OpenLong=>"OPEN_LONG",
            Self::OpenShort=>"OPEN_SHORT", Self::CloseLong=>"CLOSE_LONG",
            Self::CloseShort=>"CLOSE_SHORT" }
    }
}
#[derive(Clone, Copy, Debug)]
pub struct Quote { pub at: f64, pub observed: f64, pub bid: f64, pub ask: f64, pub bid_size: f64, pub ask_size: f64 }
impl Quote {
    pub fn valid(self, now: f64) -> bool {
        [self.at,self.observed,self.bid,self.ask,self.bid_size,self.ask_size,now].iter().all(|v|v.is_finite())
            && (0.0..=2.0).contains(&(now-self.at)) && self.at<=self.observed && self.observed<=now
            && self.bid>0.0 && self.bid<=self.ask && self.bid_size>0.0 && self.ask_size>0.0
    }
}
pub fn lead_lag(asset:Asset, side:i8, b:Quote, d:Quote, now:f64)->Action {
    if asset==Asset::Xaut || !b.valid(now) || !d.valid(now) || (b.at-d.at).abs()>1.0 {return Action::Hold;}
    let (long,short,entry,exit)=match asset {
        Asset::Btc=>(b.bid-d.ask,b.ask-d.bid,100.0,25.0),
        Asset::Eth=>((b.bid-d.ask)/d.ask,(b.ask-d.bid)/d.bid,0.00125,0.0003125),
        Asset::Xaut=>unreachable!(),
    };
    match side {
        0 if long>=entry=>Action::OpenLong,
        0 if short<=-entry=>Action::OpenShort,
        1 if short<=exit=>Action::CloseLong,
        -1 if long>=-exit=>Action::CloseShort,
        _=>Action::Hold
    }
}
#[derive(Clone,Copy,Debug,Default)]
pub struct Sample { pub at:u64,pub mid:f64,pub signed:f64 }
#[derive(Clone,Copy,Debug,Default)]
pub struct Flow {pub ready:bool,pub side:i8,pub count:usize,pub buys:usize,pub sells:usize,pub impact:f64,pub threshold:f64}
fn sign(v:f64)->i8 { if v>0.0 {1} else if v<0.0 {-1} else {0} }
pub fn r19(rows:&[Sample],bid:f64,ask:f64)->Flow {
    let rows=&rows[rows.len().saturating_sub(261)..];
    let mut f=Flow{count:rows.len(),..Flow::default()};
    if rows.iter().any(|r|!r.mid.is_finite()||r.mid<=0.0||!r.signed.is_finite()) {return f;}
    let cur=&rows[rows.len().saturating_sub(20)..];
    f.buys=cur.iter().filter(|r|r.signed>0.0).count();
    f.sells=cur.iter().filter(|r|r.signed<0.0).count();
    if rows.len()<261 || rows.windows(2).any(|p|p[0].at>=p[1].at) || rows[260].at-rows[0].at>4161*NS {return f;}
    f.impact=(rows[260].mid/rows[240].mid-1.0)*1e4;
    let mut old=[0.0_f64;12];
    for (i,v) in old.iter_mut().enumerate(){*v=((rows[(i+1)*20].mid/rows[i*20].mid-1.0)*1e4).abs();}
    old.sort_unstable_by(f64::total_cmp);
    f.threshold=old[9];
    f.ready=true;
    let d=sign(f.buys as f64-f.sells as f64);
    let count=if d==1 {f.buys}else{f.sells};
    let signed:f64=cur.iter().map(|r|r.signed).sum();
    if d!=0 && (10..=14).contains(&count) && sign(signed)==d
        && f64::from(d)*f.impact>0.0 && f64::from(d)*f.impact>=f.threshold
        && bid.is_finite() && ask.is_finite() && 0.0<bid && bid<ask
        && (ask-bid)/((bid+ask)/2.0)<=0.0002 {f.side=-d;}
    f
}
#[derive(Clone,Copy,Debug)]
pub struct Oi {pub at:u64,pub value:f64}
pub fn r6(rows:&[Sample],oi:&[Oi],t:u64)->i8 {
    let Some(start)=t.checked_sub(600*NS) else{return 0;};
    let split=t-300*NS;
    let (Some(first),Some(last))=(rows.first(),oi.last()) else{return 0;};
    if first.at>start||start-first.at>30*NS||last.at>t||t-last.at>900*NS{return 0;}
    if rows.iter().any(|r|r.at>t||!r.mid.is_finite()||r.mid<=0.0)||rows.windows(2).any(|w|w[0].at>=w[1].at)
        ||oi.iter().any(|r|r.at>t||!r.value.is_finite()||r.value<=0.0)||oi.windows(2).any(|w|w[0].at>=w[1].at){return 0;}
    let Some(prev)=oi.iter().rev().find(|r|r.at<=split) else{return 0;};
    if split-prev.at>900*NS||last.at<=prev.at||last.value/prev.value-1.0<0.005{return 0;}
    let(mut low,mut high,mut old,mut cur,mut mid)=(f64::INFINITY,f64::NEG_INFINITY,0,0,0.0);
    for r in rows {
        if (start..split).contains(&r.at){low=low.min(r.mid);high=high.max(r.mid);old+=1;}
        else if r.at>=split{cur+=1;mid=r.mid;}
    }
    if old<17||cur<17{return 0;}
    if mid>=high*1.0005{1}else if mid<=low*0.9995{-1}else{0}
}

/// Decision state only. A durable journal and authenticated fill proof are mandatory
/// in a future execution adapter; no direct exchange calls in this crate.
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum Inventory { Flat, Long, Short }
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub struct Intent { pub sequence:u64,pub side:i8,pub lots:u32,pub reduce_only:bool }
#[derive(Debug,PartialEq,Eq)]
pub enum Reject { Pending, InvalidAction, BadSequence, ProofMismatch, DurabilityMissing }
pub struct OrderGate { inventory:Inventory,pending:Option<Intent>,last_sequence:u64,lots:u32 }
impl OrderGate {
    pub fn new(lots:u32)->Option<Self>{if lots==0{None}else{Some(Self{inventory:Inventory::Flat,pending:None,last_sequence:0,lots})}}
    pub fn inventory(&self)->Inventory{self.inventory}
    pub fn pending(&self)->Option<Intent>{self.pending}
    pub fn prepare(&self,a:Action,sequence:u64)->Result<Intent,Reject>{
        if self.pending.is_some(){return Err(Reject::Pending);}
        if sequence<=self.last_sequence{return Err(Reject::BadSequence);}
        let (side,reduce_only)=match (self.inventory,a){
            (Inventory::Flat,Action::OpenLong)=>(1,false),(Inventory::Flat,Action::OpenShort)=>(-1,false),
            (Inventory::Long,Action::CloseLong)=>(-1,true),(Inventory::Short,Action::CloseShort)=>(1,true),
            _=>return Err(Reject::InvalidAction)
        };
        Ok(Intent{sequence,side,lots:self.lots,reduce_only})
    }
    pub fn record(&mut self,a:Action,intent:Intent,durable:bool)->Result<(),Reject>{
        if !durable{return Err(Reject::DurabilityMissing);}
        if self.prepare(a,intent.sequence)?!=intent{return Err(Reject::ProofMismatch);}
        self.pending=Some(intent);self.last_sequence=intent.sequence;Ok(())
    }
    pub fn reconcile(&mut self,sequence:u64,filled:u32,position:i64)->Result<(),Reject>{
        let p=self.pending.ok_or(Reject::ProofMismatch)?;
        if p.sequence!=sequence || (filled!=0&&filled!=p.lots){return Err(Reject::ProofMismatch);}
        let before=match self.inventory {Inventory::Flat=>0,Inventory::Long=>i64::from(self.lots),Inventory::Short=>-i64::from(self.lots)};
        let expected=before+i64::from(p.side)*i64::from(filled);
        if position!=expected || position.abs()>i64::from(self.lots){return Err(Reject::ProofMismatch);}
        self.inventory=if position>0{Inventory::Long}else if position<0{Inventory::Short}else{Inventory::Flat};
        self.pending=None;Ok(())
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    fn q(bid:f64,ask:f64)->Quote{Quote{at:99.0,observed:99.1,bid,ask,bid_size:1.,ask_size:1.}}
    #[test]fn lead_boundaries(){
        assert_eq!(lead_lag(Asset::Btc,0,q(80101.,80102.),q(80000.,80001.),100.),Action::OpenLong);
        assert_eq!(lead_lag(Asset::Btc,0,q(80100.,80101.),q(80000.,80001.),100.),Action::Hold);
        assert_eq!(lead_lag(Asset::Btc,1,q(80024.,80025.),q(80000.,80001.),100.),Action::CloseLong);
        assert_eq!(lead_lag(Asset::Btc,0,q(80101.,80102.),q(80000.,80001.),102.),Action::Hold);
    }
    #[test]fn flow_reversal(){
        let mut r=[Sample::default();261];
        for (i,s) in r.iter_mut().enumerate(){*s=Sample{at:(i as u64+1)*15*NS,mid:if i==260{101.}else{100.},signed:if i>=249{10.}else{-1.}};}
        assert_eq!(r19(&r,100.99,101.01).side,-1);
        assert!(!r19(&r[..253],100.,100.01).ready);
        assert_eq!(r19(&r,100.,101.).side,0);
    }
    #[test]fn durable_pending_and_reduce_only(){
        let mut g=OrderGate::new(1).unwrap();
        let p=g.prepare(Action::OpenLong,1).unwrap();
        assert_eq!(g.record(Action::OpenLong,p,false),Err(Reject::DurabilityMissing));
        g.record(Action::OpenLong,p,true).unwrap();
        assert_eq!(g.prepare(Action::OpenLong,2),Err(Reject::Pending));
        assert_eq!(g.reconcile(1,1,0),Err(Reject::ProofMismatch));
        g.reconcile(1,1,1).unwrap();
        let x=g.prepare(Action::CloseLong,2).unwrap();
        assert!(x.reduce_only);
        g.record(Action::CloseLong,x,true).unwrap();
        g.reconcile(2,1,0).unwrap();
        assert_eq!(g.inventory(),Inventory::Flat);
    }
}

pub mod lead_paper_runtime;

pub mod eth_runtime;

pub mod lead_recovery;

mod public_rest;
