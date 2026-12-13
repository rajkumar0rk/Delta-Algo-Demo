//! Frozen XAUT R6 and BTC R8 paper runtimes, including opt-in protected
//! gap recovery from l2_cpu_candidate. This replay engine never submits orders.
use crate::{r6,Sample,Oi,NS,retest::Retest};
use serde::{Serialize,Deserialize};
use serde_json::{Value,json};
use std::collections::{VecDeque,BTreeMap};
const LOT:f64=0.001;
const CAP:f64=0.01;
const LAT:u64=250_000_000;
const COOL:u64=300*NS;
type R<T>=Result<T,&'static str>;
type Rate=(u64,f64,u64);
type Index=(u64,f64);
type Evidence=(Option<Rate>,Option<Index>);
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum Profile{XautR6,BtcR8}
impl Profile{
    pub(crate) fn name(self)->&'static str{match self{Self::XautR6=>"XAUT-OI-EXPANSION-R6-FROZEN",Self::BtcR8=>"BTC-OI-RETEST-R8-FROZEN"}}
    fn fee(self)->f64{if self==Self::XautR6{0.0001*1.18}else{0.0005*1.18}}
    pub(crate) fn interval(self)->u64{if self==Self::XautR6{14400*NS}else{28800*NS}}
    fn qty(self)->&'static str{if self==Self::XautR6{"quantity_xaut"}else{"quantity_btc"}}
    fn config(self)->Value{
        let mut v=json!({"starting_capital_usd":100.,"leverage":1,"contracts":1,"margin_mode":"isolated","auto_margin_topup":false,"compounding":false,"max_positions":1,"profile":self.name()});
        v[self.qty()]=json!(LOT);v[if self==Self::XautR6{"contract_value_xaut"}else{"contract_value_btc"}]=json!(LOT);v
    }
}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct Position{
    pub entry_at:f64,pub side:i8,pub entry:f64,pub contracts:u32,pub initial_margin_usd:f64,
    pub stop:f64,pub target:f64,pub funding:f64,pub funding_count:u64,pub funding_estimated_missing:u64,
    pub next_funding:u64,pub gap:bool,
    #[serde(flatten)] pub extras:BTreeMap<String,Value>
}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct Account{pub config:Value,pub wallet_usd:f64,pub realized_net_usd:f64,pub trades:u64,pub peak_wallet_usd:f64,pub max_realized_drawdown_usd:f64}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct Risk{pub peak_equity_usd:f64,pub max_drawdown_fraction:f64,pub tracking_started_ns:Option<u64>}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct State{
    pub profile:String,pub position:Option<Position>,pub pending:Option<(u64,i8,String)>,pub cool:u64,
    pub paper_account:Account,pub funding_rate:Option<Rate>,pub index:Option<Index>,pub last_signal:Option<Value>,
    #[serde(default,skip_serializing_if="Option::is_none")]pub settlement_evidence:Option<BTreeMap<String,Evidence>>,
    #[serde(default,skip_serializing_if="Option::is_none")]pub observed_risk:Option<Risk>
}
impl State{
    pub(crate) fn initial(profile:Profile)->Self{Self{profile:profile.name().into(),position:None,pending:None,cool:0,
        paper_account:Account{config:profile.config(),wallet_usd:100.,realized_net_usd:0.,trades:0,peak_wallet_usd:100.,max_realized_drawdown_usd:0.},
        funding_rate:None,index:None,last_signal:None,settlement_evidence:None,observed_risk:None}}
}
fn positive(x:f64)->bool{x.is_finite()&&x>0.}
fn add(t:u64,d:u64)->R<u64>{t.checked_add(d).ok_or("timestamp_overflow")}
fn walk(levels:&[(f64,f64)])->Option<f64>{
    let mut left=1.0_f64;let mut value=0.;
    for &(p,q) in levels{
        if !positive(p)||!positive(q){return None;}
        let n=left.min(q);left-=n;value+=p*n;if left<=1e-9{return Some(value);}
    }None
}
fn event_position(p:&Position,kind:&str)->R<Value>{let mut v=serde_json::to_value(p).map_err(|_|"serialize_position")?;v["kind"]=kind.into();Ok(v)}
fn fresh_before(due:u64,at:u64)->bool{due.checked_sub(at).is_some_and(|d|d>0&&d<=COOL)}
pub struct Engine{
    profile:Profile,pub state:State,protected:bool,rows:VecDeque<Sample>,ois:VecDeque<Oi>,retest:Retest,
    last:Option<u64>,last_eval:Option<u64>,last_protection:Option<u64>,last_rest_stamp:u64,quote:Option<(f64,f64)>,pub trade_count:u64,
    pub events:Vec<Value>,pub gaps:u64,pub evaluations:u64
}
impl Engine{
    pub fn new(profile:Profile,mut state:State,protected:bool)->R<Self>{
        if state.profile!=profile.name()||state.paper_account.config!=profile.config(){return Err("frozen_journal_identity");}
        if let Some(p)=&state.position{
            if ![-1,1].contains(&p.side)||p.contracts!=1||!positive(p.entry)||p.extras.get(profile.qty()).and_then(Value::as_f64)!=Some(LOT){return Err("position_schema");}
        }
        if ![state.paper_account.wallet_usd,state.paper_account.realized_net_usd,state.paper_account.peak_wallet_usd,state.paper_account.max_realized_drawdown_usd].iter().all(|v|v.is_finite()){return Err("account_schema");}
        if state.observed_risk.is_none(){state.observed_risk=Some(Risk{peak_equity_usd:state.paper_account.peak_wallet_usd,max_drawdown_fraction:0.,tracking_started_ns:None});}
        if !positive(state.observed_risk.as_ref().unwrap().peak_equity_usd){return Err("risk_schema");}
        Ok(Self{profile,state,protected,rows:VecDeque::new(),ois:VecDeque::new(),retest:Retest::default(),last:None,last_eval:None,last_protection:None,last_rest_stamp:0,quote:None,trade_count:0,events:Vec::new(),gaps:0,evaluations:0})
    }
    pub(crate) fn accepts_book_time(&self,t:u64)->bool{!self.protected||self.last_protection.is_none_or(|last|t>last)}
    pub(crate) fn protection_lost(&mut self,t:u64,reason:&str)->R<()>{
        if self.protected&&self.state.pending.is_none()&&self.last_protection.is_none_or(|last|t.saturating_sub(last)>5*NS){
            if let Some(p)=&self.state.position{
                self.state.pending=Some((add(t,LAT)?,-p.side,"emergency_protection_lost".into()));
                self.events.push(json!({"kind":"exit_requested","reason":"emergency_protection_lost","detail":reason}));
            }
        }Ok(())
    }
    pub fn gap(&mut self,t:u64,reason:&str)->R<()>{
        self.retest.reset();
        if !self.protected||self.state.position.is_none()||self.state.pending.as_ref().is_some_and(|p|p.2=="entry"){self.state.pending=None;}
        self.protection_lost(t,reason)?;
        if let Some(p)=&mut self.state.position{p.gap=true;p.extras.insert("gap_reason".into(),json!(reason));}
        self.state.cool=add(t,COOL)?;self.rows.clear();self.last=None;self.last_eval=None;self.quote=None;self.gaps+=1;
        self.events.push(json!({"kind":"market_data_gap","reason":reason}));Ok(())
    }
    pub fn oi(&mut self,t:u64,value:f64){
        if positive(value)&&self.ois.back().is_none_or(|x|x.at<=t){
            self.ois.push_back(Oi{at:t,value});
            while self.ois.len()>1&&self.ois[1].at<t.saturating_sub(3600*NS){self.ois.pop_front();}
        }
    }
    fn preserve_settlement(&mut self,t:u64){
        if let Some(p)=&self.state.position{if p.next_funding<=t{
            self.state.settlement_evidence.get_or_insert_with(BTreeMap::new).entry(p.next_funding.to_string()).or_insert((self.state.funding_rate,self.state.index));
        }}
    }
    pub fn rate(&mut self,t:u64,value:f64,due:u64){
        self.preserve_settlement(t);
        if value.is_finite()&&value.abs()<=CAP+1e-9&&due>=t.saturating_sub(10*NS){self.state.funding_rate=Some((t,value,due));}
    }
    pub fn index(&mut self,t:u64,value:f64){self.preserve_settlement(t);if positive(value){self.state.index=Some((t,value));}}
    fn funding(&mut self,t:u64,mid:f64)->R<()>{
        let Some(p)=&mut self.state.position else{return Ok(());};
        let interval=self.profile.interval();
        if t.saturating_sub(p.next_funding)/interval>10000{return Err("funding_replay_limit");}
        while p.next_funding<=t{
            let due=p.next_funding;
            let(r,i)=self.state.settlement_evidence.as_mut().and_then(|e|e.remove(&due.to_string())).unwrap_or((self.state.funding_rate,self.state.index));
            let valid=r.zip(i).filter(|((at,_,rd),(it,_))|*rd==due&&fresh_before(due,*at)&&fresh_before(due,*it));
            let amount=valid.map_or(-LOT*mid.max(p.entry)*CAP,|((_,rate,_),(_,idx))|-f64::from(p.side)*LOT*idx*rate);
            p.funding+=amount;p.funding_count+=1;if valid.is_none(){p.funding_estimated_missing+=1;}p.next_funding=add(due,interval)?;
            self.events.push(json!({"kind":"modeled_funding","funding_usd":amount,"adverse_cap":valid.is_none(),"due":due as f64/NS as f64}));
        }Ok(())
    }
    pub(crate) fn heartbeat(&self,t:u64)->Value{
        let fresh=self.last.is_some_and(|x|t>=x&&t-x<=5*NS);
        let oi=self.ois.back().filter(|x|t>=x.at&&t-x.at<=900*NS);
        let rate=self.state.funding_rate.filter(|r|t>=r.0&&t-r.0<=300*NS).map(|r|r.1);
        let index=self.state.index.filter(|r|t>=r.0&&t-r.0<=300*NS).map(|r|r.1);
        let asset=if self.profile==Profile::XautR6{"XAUT"}else{"BTC"};
        let p=&self.state.position;let a=&self.state.paper_account;
        let margin=p.as_ref().map_or(0.,|p|p.initial_margin_usd);
        let unreal=match(p,self.quote){(None,_)=>Some(0.),(Some(p),Some((b,a)))=>Some(f64::from(p.side)*((if p.side==1{b}else{a})-p.entry)*LOT),_=>None};
        let equity=match(p,self.quote){(None,_)=>Some(a.wallet_usd),(Some(p),Some((b,ask)))=>unreal.map(|u|a.wallet_usd+u-(p.entry+if p.side==1{b}else{ask})*LOT*self.profile.fee()+p.funding),_=>None};
        let mut account=serde_json::to_value(a).expect("account");
        account["margin_used_usd"]=json!(margin);account["available_reserve_usd"]=json!(a.wallet_usd-margin-margin*self.profile.fee());
        account["unrealized_pnl_usd"]=json!(unreal);account["equity_usd"]=json!(equity);account["funding_verified"]=false.into();account["liquidation_verified"]=false.into();
        account["observed_drawdown_pct"]=json!(100.*self.state.observed_risk.as_ref().unwrap().max_drawdown_fraction);
        account["observed_risk_tracking_started_ns"]=json!(self.state.observed_risk.as_ref().unwrap().tracking_started_ns);
        json!({"now":t as f64/NS as f64,"profile":self.profile.name(),"asset":asset,"symbol":format!("{asset}USD"),"paper":true,"trading_enabled":false,"runtime":"rust","market_data_source":"india_production_public_l2","execution_transport":"websocket","shared_l2_runner":self.profile==Profile::XautR6,"shared_l2_relay":self.profile==Profile::BtcR8,"book_verified":fresh,"protected_gap_recovery":self.protected,"protection_quote_age_s":self.last_protection.map(|x|t.saturating_sub(x) as f64/NS as f64),"sample_count":self.rows.len(),"signal_ready":fresh&&oi.is_some()&&self.ois.len()>=2&&self.rows.front().is_some_and(|x|x.at<=t.saturating_sub(600*NS)),"last_trade_at":self.last.map(|x|x as f64/NS as f64),"last_trade_price":self.quote.map(|(b,a)|(b+a)/2.),"best_bid":self.quote.map(|x|x.0),"best_ask":self.quote.map(|x|x.1),"gaps":self.gaps,"trades_observed":self.trade_count,"oi":oi.map(|x|x.value),"oi_age_s":self.ois.back().map(|x|t.saturating_sub(x.at) as f64/NS as f64),"oi_poll_interval_s":600,"funding_rate":rate,"index_price":index,"funding_interval_s":self.profile.interval()/NS,"market_data_status":if fresh&&oi.is_some()&&rate.is_some()&&index.is_some(){"healthy"}else if fresh{"warming"}else{"degraded"},"paper_account":account})
    }
    fn signal(&mut self,t:u64,spread:f64)->i8{
        if spread>0.0002{self.retest.reset();return 0;}
        if self.profile==Profile::XautR6{return r6(self.rows.make_contiguous(),self.ois.make_contiguous(),t);}
        let Some(start)=t.checked_sub(600*NS)else{self.retest.reset();return 0;};
        let split=t-300*NS;
        if self.rows.front().is_none_or(|r|r.at>start||start-r.at>30*NS){self.retest.reset();return 0;}
        let(mut high,mut low,mut old,mut cur,mut mid)=(f64::NEG_INFINITY,f64::INFINITY,0,0,0.);
        for r in &self.rows{
            if (start..split).contains(&r.at){high=high.max(r.mid);low=low.min(r.mid);old+=1;}
            else if (split..=t).contains(&r.at){cur+=1;mid=r.mid;}
        }
        if old<17||cur<17{self.retest.reset();return 0;}
        let d=match(self.ois.iter().rev().find(|x|x.at<=t),self.ois.iter().rev().find(|x|x.at<=split)){
            (Some(a),Some(b)) if t-a.at<=900*NS&&split-b.at<=900*NS&&a.at>b.at&&a.value/b.value-1.>=0.005=>if mid>=high*1.0005{1}else if mid<=low*0.9995{-1}else{0},
            _=>0
        };
        self.retest.step(t,d,mid,high,low)
    }
    fn observe_risk(&mut self,eq:f64){
        let r=self.state.observed_risk.as_mut().unwrap();r.peak_equity_usd=r.peak_equity_usd.max(eq);
        r.max_drawdown_fraction=r.max_drawdown_fraction.max((r.peak_equity_usd-eq)/r.peak_equity_usd);
    }
    pub fn book(&mut self,t:u64,b:&[(f64,f64)],a:&[(f64,f64)],risk_only:bool)->R<()>{
        if b.is_empty()||a.is_empty()||b[0].0>=a[0].0||!b.iter().chain(a).all(|(p,q)|positive(*p)&&positive(*q)){return Err("unverified_book");}
        if risk_only&&!self.protected{return Err("risk_only_requires_protection");}
        if risk_only&&self.state.pending.as_ref().is_some_and(|p|p.2=="entry"){self.state.pending=None;}
        if self.last.is_some_and(|last|t<last||t-last>5*NS){self.gap(t,"book_silence")?;}
        if self.protected{
            if self.last_protection.is_some_and(|last|t<=last){return Err("nonmonotonic_protection_quote");}
            self.protection_lost(t,"verified_quote_gap")?;
            if self.state.position.as_ref().is_none_or(|p|(if p.side==1{b}else{a}).iter().map(|x|x.1).sum::<f64>()>=f64::from(p.contracts)){self.last_protection=Some(t);}
        }
        let(bp,ap)=(b[0].0,a[0].0);let mid=(bp+ap)/2.;self.last=Some(t);self.quote=Some((bp,ap));
        let r=self.state.observed_risk.as_mut().unwrap();if r.tracking_started_ns.is_none(){r.tracking_started_ns=Some(t);}
        let mut sig=0;
        if !risk_only&&self.last_eval.is_none_or(|last|t.saturating_sub(last)>=15*NS){
            self.last_eval=Some(t);self.evaluations+=1;self.rows.push_back(Sample{at:t,mid,signed:0.});
            while self.rows.len()>1&&self.rows[1].at<=t.saturating_sub(600*NS){self.rows.pop_front();}
            sig=self.signal(t,(ap-bp)/mid);
            if sig!=0{self.state.last_signal=Some(json!({"side":sig,"at":t as f64/NS as f64,"mid":mid}));}
        }
        if let Some(p)=&mut self.state.position{
            if self.profile==Profile::BtcR8{
                let mv=f64::from(p.side)*((if p.side==1{bp}else{ap})-p.entry);
                let mfe=p.extras.get("mfe_points").and_then(Value::as_f64).unwrap_or(0.).max(mv);
                let mae=p.extras.get("mae_points").and_then(Value::as_f64).unwrap_or(0.).max(-mv);
                p.extras.insert("mfe_points".into(),json!(mfe));p.extras.insert("mae_points".into(),json!(mae));p.extras.insert("tp_reached_pct".into(),json!(100.*mfe/(p.entry*0.015)));
            }
        }
        self.funding(t,mid)?;
        if let Some(p)=&self.state.position{if p.gap&&!self.protected&&self.state.pending.is_none(){self.state.pending=Some((add(t,LAT)?,-p.side,"gap_recovery".into()));}}
        let fee=self.profile.fee();
        if self.state.pending.as_ref().is_some_and(|p|t>=p.0){
            let(_,d,why)=self.state.pending.take().unwrap();
            if let Some(fill)=walk(if d==1{a}else{b}){
                if why=="entry"{
                    if self.state.position.is_some(){return Err("entry_with_owned_position");}
                    if fill*LOT*(1.+fee)<=self.state.paper_account.wallet_usd{
                        let mut extras=BTreeMap::new();extras.insert(self.profile.qty().into(),json!(LOT));
                        if self.profile==Profile::BtcR8{for k in ["mfe_points","mae_points","tp_reached_pct"]{extras.insert(k.into(),json!(0.));}}
                        let interval=self.profile.interval();
                        let p=Position{entry_at:t as f64/NS as f64,side:d,entry:fill,contracts:1,initial_margin_usd:fill*LOT,stop:fill*(1.-f64::from(d)*0.005),target:fill*(1.+f64::from(d)*0.015),funding:0.,funding_count:0,funding_estimated_missing:0,next_funding:add(t/interval*interval,interval)?,gap:false,extras};
                        self.events.push(event_position(&p,"entry")?);self.state.position=Some(p);
                    }else{self.state.cool=add(t,COOL)?;self.events.push(json!({"kind":"entry_rejected","reason":"insufficient_capital"}));}
                }else if let Some(p)=self.state.position.take(){
                    let gross=f64::from(p.side)*(fill-p.entry)*LOT;let ef=p.entry*LOT*fee;let xf=fill*LOT*fee;let net=gross-ef-xf+p.funding;
                    let account=&mut self.state.paper_account;account.wallet_usd+=net;account.realized_net_usd+=net;account.trades+=1;account.peak_wallet_usd=account.peak_wallet_usd.max(account.wallet_usd);account.max_realized_drawdown_usd=account.max_realized_drawdown_usd.max(account.peak_wallet_usd-account.wallet_usd);
                    let eq=account.wallet_usd;
                    let mut v=event_position(&p,"trade_closed")?;
                    for(k,val) in json!({"exit":fill,"exit_at":t as f64/NS as f64,"reason":why,"gross_pnl_usd":gross,"entry_fee_gst_usd":ef,"exit_fee_gst_usd":xf,"net_pnl_usd":net,"modeled_funding_usd":p.funding}).as_object().unwrap(){v[k]=val.clone();}
                    self.events.push(v);self.state.cool=add(t,COOL)?;self.state.settlement_evidence=None;self.observe_risk(eq);
                }
            }else{
                self.events.push(json!({"kind":"depth_rejected","reason":why}));
                if self.state.position.is_some(){self.state.pending=Some((add(t,LAT)?,d,why));}
            }
        }
        if let Some(p)=self.state.position.as_ref(){
            let d=p.side;let price=if d==1{bp}else{ap};let mv=f64::from(d)*(price/p.entry-1.);
            let eq=self.state.paper_account.wallet_usd+f64::from(d)*(price-p.entry)*LOT-(p.entry+price)*LOT*fee+p.funding;
            let why=if p.gap&&!self.protected{Some("gap_recovery")}else if mv<=-0.005{Some("stop")}else if mv>=0.015{Some("target")}else if t as f64/NS as f64-p.entry_at>=14400.{Some("timeout")}else{None};
            self.observe_risk(eq);
            if self.state.pending.is_none(){if let Some(why)=why{self.state.pending=Some((add(t,LAT)?,-d,why.into()));self.events.push(json!({"kind":"exit_requested","reason":why}));}}
        }else if sig!=0&&!risk_only&&self.state.pending.is_none()&&t>=self.state.cool{
            let interval=self.profile.interval();let r=t%interval;
            if r.min(interval-r)>15*NS{self.state.pending=Some((add(t,LAT)?,sig,"entry".into()));self.events.push(json!({"kind":"entry_requested","side":sig}));}
        }Ok(())
    }
    pub fn rest(&mut self,received:u64,stamp:u64,now:u64,b:&[(f64,f64)],a:&[(f64,f64)])->R<bool>{
        let Some(p)=&self.state.position else{return Ok(false);};
        if !self.protected||!now.checked_sub(received).is_some_and(|x|x<=2*NS)||!now.checked_sub(stamp).is_some_and(|x|x<=2*NS)||received<=self.last_protection.unwrap_or(0)||stamp<=self.last_rest_stamp{return Ok(false);}
        if (if p.side==1{b}else{a}).iter().map(|x|x.1).sum::<f64>()<f64::from(p.contracts){return Ok(false);}
        self.last_rest_stamp=stamp;let n=self.events.len();self.book(received,b,a,true)?;
        for e in &mut self.events[n..]{e["execution_source"]="rest_exit_only".into();e["quote_exchange_ns"]=json!(stamp);e["quote_receive_ns"]=json!(received);e["sequence_verified"]=false.into();}
        self.last=None;Ok(true)
    }
}
fn n(v:&Value)->R<f64>{v.as_f64().filter(|x|x.is_finite()).ok_or("fixture_number")}
fn t(v:&Value)->R<u64>{v.as_u64().ok_or("fixture_time")}
fn levels(v:&Value)->R<Vec<(f64,f64)>>{v.as_array().ok_or("fixture_levels")?.iter().map(|x|Ok((n(&x[0])?,n(&x[1])?))).collect()}
pub fn fixture(v:&Value)->R<Value>{
    let profile=match v["profile"].as_str(){Some("R6")=>Profile::XautR6,Some("R8")=>Profile::BtcR8,_=>return Err("fixture_profile")};
    let state=if v["state"].is_null(){State::initial(profile)}else{serde_json::from_value(v["state"].clone()).map_err(|_|"fixture_state")?};
    let mut e=Engine::new(profile,state,v["protected"].as_bool().unwrap_or(false))?;
    for x in v["events"].as_array().ok_or("fixture_events")?{
        match x[0].as_str(){
            Some("book")=>e.book(t(&x[1])?,&levels(&x[2])?,&levels(&x[3])?,false)?,
            Some("oi")=>e.oi(t(&x[1])?,n(&x[2])?),
            Some("gap")=>e.gap(t(&x[1])?,x[2].as_str().ok_or("fixture_reason")?)?,
            Some("rate")=>e.rate(t(&x[1])?,n(&x[2])?,t(&x[3])?),
            Some("index")=>e.index(t(&x[1])?,n(&x[2])?),
            Some("rest")=>{e.rest(t(&x[1])?,t(&x[2])?,t(&x[3])?,&levels(&x[4])?,&levels(&x[5])?)?;},
            Some("protection_lost")=>e.protection_lost(t(&x[1])?,x[2].as_str().ok_or("fixture_reason")?)?,
            _=>return Err("fixture_event")
        }
    }
    Ok(json!({"state":e.state,"events":e.events,"gaps":e.gaps,"evaluations":e.evaluations}))
}
#[cfg(test)]mod tests{use super::*;
    #[test]fn rest_cannot_open_flat_position(){
        let mut e=Engine::new(Profile::XautR6,State::initial(Profile::XautR6),true).unwrap();
        assert!(!e.rest(100*NS,99*NS,100*NS,&[(3700.,2.)],&[(3701.,2.)]).unwrap());assert_eq!(e.evaluations,0);assert!(e.state.position.is_none());
    }
}
