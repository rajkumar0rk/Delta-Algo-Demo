//! Native frozen XAUT R19 paper state machine: book sampling, trade signed
//! volume, full-depth fills, funding uncertainty and persistent account state.
//! Replay only until actual feed/runtime and historical parity are accepted.
use crate::{r19,Sample,NS};
use serde::{Serialize,Deserialize};
use serde_json::{Value,json};
use std::collections::VecDeque;
const PROFILE:&str="XAUT-FLOW-REVERSAL-R19-FROZEN";
const LOT:f64=0.001;
const FEE:f64=0.0001*1.18;
const LAT:u64=250_000_000;
const HOLD:u64=3600*NS;
const COOL:u64=3615*NS;
const INTERVAL:u64=14400*NS;
type R<T>=Result<T,&'static str>;
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct Position{
    pub entry_at:f64,pub entry_ns:u64,pub side:i8,pub entry:f64,pub contracts:u32,pub quantity_xaut:f64,
    pub initial_margin_usd:f64,pub funding:f64,pub funding_complete:bool,pub funding_count:u64,pub next_funding:u64,pub gap:bool
}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct Account{
    pub config:Value,pub wallet_usd:Option<f64>,pub realized_net_usd:Option<f64>,pub known_net_usd:f64,
    pub trades:u64,pub unknown_net_trades:u64,pub peak_wallet_usd:f64,pub max_realized_drawdown_usd:f64
}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct State{
    pub profile:String,pub position:Option<Position>,pub pending:Option<(u64,i8,String)>,pub cool:u64,
    pub paper_account:Account,pub funding_rate:Option<(u64,f64,u64)>,pub index:Option<(u64,f64)>,pub last_signal:Option<Value>
}
fn config()->Value{json!({"starting_capital_usd":100.,"leverage":1,"contracts":1,"quantity_xaut":LOT,"contract_value_xaut":LOT,"margin_mode":"isolated","auto_margin_topup":false,"compounding":false,"max_positions":1,"profile":PROFILE})}
impl Default for State{
    fn default()->Self{Self{profile:PROFILE.into(),position:None,pending:None,cool:0,paper_account:Account{config:config(),wallet_usd:Some(100.),realized_net_usd:Some(0.),known_net_usd:0.,trades:0,unknown_net_trades:0,peak_wallet_usd:100.,max_realized_drawdown_usd:0.},funding_rate:None,index:None,last_signal:None}}
}
fn add(t:u64,delta:u64)->R<u64>{t.checked_add(delta).ok_or("timestamp_overflow")}
fn positive(x:f64)->bool{x.is_finite()&&x>0.}
fn walk(levels:&[(f64,f64)])->Option<f64>{
    let mut left=1.0_f64;let mut v=0.;
    for &(p,q) in levels{
        if !positive(p)||!positive(q){return None;}
        let take=left.min(q);v+=take*p;left-=take;if left<=1e-9{return Some(v);}
    }None
}
pub struct Engine{
    pub state:State,rows:VecDeque<Sample>,last:Option<u64>,sample:Option<u64>,signed:f64,
    pub gaps:u64,pub evaluations:u64,pub trade_count:u64,pub events:Vec<Value>,quote:Option<(f64,f64)>
}
impl Engine{
    pub fn new(state:State)->R<Self>{
        if state.profile!=PROFILE||state.paper_account.config!=config(){return Err("frozen_journal_identity");}
        if let Some(p)=&state.position{if ![-1,1].contains(&p.side)||p.contracts!=1||p.quantity_xaut!=LOT||!positive(p.entry)||p.next_funding<=p.entry_ns{return Err("position_schema");}}
        Ok(Self{state,rows:VecDeque::with_capacity(261),last:None,sample:None,signed:0.,gaps:0,evaluations:0,trade_count:0,events:Vec::new(),quote:None})
    }
    pub fn heartbeat(&self,t:u64)->Value{
        let fresh=self.last.is_some_and(|x|t>=x&&t-x<=5*NS);
        // VecDeque can wrap; evaluate on a contiguous logical window.
        let rows:Vec<_>=self.rows.iter().copied().collect();
        let flow=self.quote.map(|(b,a)|r19(&rows,b,a));
        let p=&self.state.position;let a=&self.state.paper_account;
        let margin=p.as_ref().map_or(0.,|p|p.entry*LOT);
        let unreal=match(p,self.quote){(None,_)=>Some(0.),(Some(p),Some((b,a)))=>Some(f64::from(p.side)*((if p.side==1{b}else{a})-p.entry)*LOT),_=>None};
        let equity=match(p,self.quote){(None,_)=>a.wallet_usd,(Some(p),Some((b,ask))) if p.funding_complete=>a.wallet_usd.zip(unreal).map(|(cash,u)|cash+u-(p.entry+if p.side==1{b}else{ask})*LOT*FEE+p.funding),_=>None};
        let mut account=serde_json::to_value(a).expect("account");
        account["margin_used_usd"]=json!(margin);account["available_reserve_usd"]=json!(a.wallet_usd.map(|x|x-margin-margin*FEE));account["unrealized_pnl_usd"]=json!(unreal);account["equity_usd"]=json!(equity);account["funding_verified"]=false.into();account["liquidation_verified"]=false.into();
        let rate=self.state.funding_rate.filter(|r|t>=r.0&&t-r.0<=300*NS).map(|r|r.1);
        let index=self.state.index.filter(|r|t>=r.0&&t-r.0<=300*NS).map(|r|r.1);
        json!({"now":t as f64/NS as f64,"profile":PROFILE,"asset":"XAUT","symbol":"XAUTUSD","paper":true,"trading_enabled":false,"runtime":"rust_shadow","execution_transport":"websocket","execution_timing_revision":2,"shared_l2_runner":false,"shared_l2_relay":false,"market_data_source":"india_production_public_l2","book_verified":fresh,"signal_ready":fresh&&flow.is_some_and(|f|f.ready),"sample_count":rows.len(),"last_trade_at":self.last.map(|x|x as f64/NS as f64),"last_trade_price":self.quote.map(|(b,a)|(b+a)/2.),"best_bid":self.quote.map(|x|x.0),"best_ask":self.quote.map(|x|x.1),"gaps":self.gaps,"trades_observed":self.trade_count,"funding_rate":rate,"index_price":index,"funding_interval_s":14400,"market_data_status":if fresh{"healthy"}else{"degraded"},"paper_account":account,"flow_metrics":{"sample_count":rows.len(),"signal_ready":fresh&&flow.is_some_and(|f|f.ready),"side":flow.map_or(0,|f|f.side),"buy_buckets":flow.map_or(0,|f|f.buys),"sell_buckets":flow.map_or(0,|f|f.sells),"impact_bps":flow.filter(|f|f.ready).map(|f|f.impact),"threshold_bps":flow.filter(|f|f.ready).map(|f|f.threshold)}})
    }
    pub fn gap(&mut self,reason:&str){
        self.state.pending=None;if let Some(p)=&mut self.state.position{p.gap=true;}
        self.rows.clear();self.last=None;self.sample=None;self.signed=0.;self.quote=None;self.gaps+=1;
        self.events.push(json!({"kind":"market_data_gap","reason":reason}));
    }
    pub fn trade(&mut self,size:f64,side:i8){
        if positive(size)&&[-1,1].contains(&side){self.trade_count+=1;if self.last.is_some(){self.signed+=f64::from(side)*size;}}
    }
    fn funding(&mut self,t:u64)->R<()>{
        let Some(p)=&mut self.state.position else{return Ok(());};
        // A bounded event stream cannot silently replay an unbounded funding gap.
        if t.saturating_sub(p.next_funding)/INTERVAL>10000{return Err("funding_replay_limit");}
        while p.next_funding<=t{
            let due=p.next_funding;
            let amount=self.state.funding_rate.zip(self.state.index).and_then(|((rt,rate,rd),(it,index))|{
                if rd==due&&due.checked_sub(rt).is_some_and(|x|x>0&&x<=300*NS)&&due.checked_sub(it).is_some_and(|x|x>0&&x<=300*NS){
                    Some(-f64::from(p.side)*LOT*index*rate)
                }else{None}
            });
            if let Some(a)=amount{p.funding+=a;}else{p.funding_complete=false;}
            p.funding_count+=1;p.next_funding=add(due,INTERVAL)?;
            self.events.push(json!({"kind":"modeled_funding","funding_usd":amount,"due":due as f64/NS as f64,"actual_settlement":false,"missing":amount.is_none()}));
        }Ok(())
    }
    pub fn rate(&mut self,t:u64,rate:f64,due:u64)->R<()>{
        self.funding(t)?;if rate.is_finite()&&rate.abs()<=0.01+1e-9&&due>t{self.state.funding_rate=Some((t,rate,due));}Ok(())
    }
    pub fn index(&mut self,t:u64,price:f64)->R<()>{self.funding(t)?;if positive(price){self.state.index=Some((t,price));}Ok(())}
    pub fn book(&mut self,t:u64,b:&[(f64,f64)],a:&[(f64,f64)])->R<()>{
        if b.is_empty()||a.is_empty()||!b.iter().chain(a).all(|(p,q)|positive(*p)&&positive(*q))||b[0].0>=a[0].0{return Err("unverified_book");}
        if self.last.is_some_and(|last|t<last||t-last>5*NS){self.gap("book_silence_or_clock");}
        let(bp,ap)=(b[0].0,a[0].0);let mid=(bp+ap)/2.;self.last=Some(t);self.quote=Some((bp,ap));
        let mut sig=0;
        if let Some(last)=self.sample{
            if t-last>=15*NS{
                if self.rows.len()==261{self.rows.pop_front();}
                self.rows.push_back(Sample{at:t,mid,signed:self.signed});self.sample=Some(t);self.signed=0.;self.evaluations+=1;
                sig=r19(self.rows.make_contiguous(),bp,ap).side;
            }
        }else{self.sample=Some(t);self.signed=0.;}
        self.funding(t)?;
        if let Some(p)=&self.state.position{
            if p.gap&&self.state.pending.is_none(){self.state.pending=Some((add(t,LAT)?,-p.side,"gap_recovery".into()));}
        }
        if self.state.pending.as_ref().is_some_and(|x|t>=x.0){
            let(due,d,why)=self.state.pending.take().unwrap();
            if why=="entry"&&t-due>5*NS{self.events.push(json!({"kind":"entry_expired"}));}
            else if let Some(fill)=walk(if d==1{a}else{b}){
                if why=="entry"{
                    if self.state.position.is_none()&&self.state.paper_account.wallet_usd.is_some_and(|cash|fill*LOT*(1.+FEE)<=cash){
                        let next=add(t/INTERVAL*INTERVAL,INTERVAL)?;
                        let p=Position{entry_at:t as f64/NS as f64,entry_ns:t,side:d,entry:fill,contracts:1,quantity_xaut:LOT,initial_margin_usd:fill*LOT,funding:0.,funding_complete:true,funding_count:0,next_funding:next,gap:false};
                        let mut v=serde_json::to_value(&p).map_err(|_|"serialization")?;v["kind"]="entry".into();self.events.push(v);self.state.position=Some(p);
                    }else{self.events.push(json!({"kind":"entry_rejected","reason":"insufficient_or_unknown_capital"}));}
                }else if let Some(p)=self.state.position.take(){
                    let gross=f64::from(p.side)*(fill-p.entry)*LOT;let ef=p.entry*LOT*FEE;let xf=fill*LOT*FEE;
                    let net=if p.funding_complete{Some(gross-ef-xf+p.funding)}else{None};
                    let account=&mut self.state.paper_account;account.trades+=1;
                    if let Some(net)=net{
                        account.known_net_usd+=net;
                        if let Some(cash)=&mut account.wallet_usd{
                            *cash+=net;
                            if let Some(realized)=&mut account.realized_net_usd{*realized+=net;}
                            account.peak_wallet_usd=account.peak_wallet_usd.max(*cash);
                            account.max_realized_drawdown_usd=account.max_realized_drawdown_usd.max(account.peak_wallet_usd-*cash);
                        }
                    }else{account.unknown_net_trades+=1;account.wallet_usd=None;account.realized_net_usd=None;}
                    let mut v=serde_json::to_value(&p).map_err(|_|"serialization")?;
                    for(k,val)in json!({"kind":"trade_closed","exit":fill,"exit_at":t as f64/NS as f64,"reason":why,"gross_pnl_usd":gross,"entry_fee_gst_usd":ef,"exit_fee_gst_usd":xf,"net_pnl_usd":net,"modeled_funding_usd":if p.funding_complete{Some(p.funding)}else{None}}).as_object().unwrap(){v[k]=val.clone();}
                    self.events.push(v);
                }
            }else{
                self.events.push(json!({"kind":"depth_rejected","reason":why}));
                if self.state.position.is_some(){self.state.pending=Some((add(t,LAT)?,d,why));}
            }
        }
        if let Some(p)=&self.state.position{
            if self.state.pending.is_none(){
                let timeout=add(p.entry_ns,HOLD)?;
                let why=if p.gap{Some("gap_recovery")}else if t>=timeout{Some("timeout")}else{None};
                if let Some(why)=why{
                    self.state.pending=Some((add(if why=="timeout"{timeout}else{t},LAT)?,-p.side,why.into()));
                    self.events.push(json!({"kind":"exit_requested","reason":why}));
                }
            }
        }
        if sig!=0&&t>=self.state.cool{
            self.state.cool=add(t,COOL)?;self.state.last_signal=Some(json!({"side":sig,"at":t as f64/NS as f64,"mid":mid}));
            if self.state.position.is_some()||self.state.pending.is_some(){self.events.push(json!({"kind":"busy_skip","side":sig}));}
            else if self.state.paper_account.wallet_usd.is_none(){self.events.push(json!({"kind":"entry_rejected","reason":"unknown_funding_balance"}));}
            else{self.state.pending=Some((add(t,LAT)?,sig,"entry".into()));self.events.push(json!({"kind":"entry_requested","side":sig}));}
        }Ok(())
    }
}
fn f(v:&Value)->R<f64>{v.as_f64().filter(|x|x.is_finite()).ok_or("fixture_number")}
fn t(v:&Value)->R<u64>{v.as_u64().ok_or("fixture_time")}
fn levels(v:&Value)->R<Vec<(f64,f64)>>{v.as_array().ok_or("fixture_levels")?.iter().map(|x|Ok((f(&x[0])?,f(&x[1])?))).collect()}
pub fn fixture(v:&Value)->R<Value>{
    let mut e=Engine::new(if v["state"].is_null(){State::default()}else{serde_json::from_value(v["state"].clone()).map_err(|_|"fixture_state")?})?;
    for x in v["events"].as_array().ok_or("fixture_events")?{
        match x[0].as_str(){
            Some("book")=>e.book(t(&x[1])?,&levels(&x[2])?,&levels(&x[3])?)?,
            Some("trade")=>e.trade(f(&x[1])?,x[2].as_i64().ok_or("fixture_side")? as i8),
            Some("gap")=>e.gap(x[1].as_str().ok_or("fixture_reason")?),
            Some("rate")=>e.rate(t(&x[1])?,f(&x[2])?,t(&x[3])?)?,
            Some("index")=>e.index(t(&x[1])?,f(&x[2])?)?,
            _=>return Err("fixture_event")
        }
    }
    Ok(json!({"state":e.state,"events":e.events,"gaps":e.gaps,"evaluations":e.evaluations,"trade_count":e.trade_count}))
}
#[cfg(test)]mod tests{use super::*;
    #[test]fn no_partial_depth_fill(){assert_eq!(walk(&[(10.,0.4),(11.,0.5)]),None);assert_eq!(walk(&[(10.,0.5),(12.,0.5)]),Some(11.));}
    #[test]fn unknown_funding_is_not_zero(){
        let mut s=State::default();s.position=Some(Position{entry_at:14000.,entry_ns:14000*NS,side:1,entry:3700.,contracts:1,quantity_xaut:LOT,initial_margin_usd:3.7,funding:0.,funding_complete:true,funding_count:0,next_funding:14400*NS,gap:false});
        let mut e=Engine::new(s).unwrap();e.gap("restart");e.book(14401*NS,&[(3699.,2.)],&[(3701.,2.)]).unwrap();
        e.book(14402*NS,&[(3699.,2.)],&[(3701.,2.)]).unwrap();
        assert_eq!(e.state.paper_account.unknown_net_trades,1);assert!(e.state.paper_account.wallet_usd.is_none());
    }
}
