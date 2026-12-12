//! Native observed-L1 paper accounting for active BTC/ETH Lead-Lag B.
//! Frozen strategy thresholds, executable depth, fees, funding and isolated
//! margin proxy. No exchange mutation. Replay does not open the live journal.
use crate::{Asset,Action,Quote,lead_lag};
use serde::{Serialize,Deserialize};
use serde_json::{Value,json};
type R<T>=Result<T,&'static str>;
fn positive(x:f64)->bool{x.is_finite()&&x>0.}
fn age(t:f64,at:f64,limit:f64)->bool{(0.0..=limit).contains(&(t-at))}
fn n(v:&Value)->Option<f64>{v.as_f64().filter(|x|x.is_finite())}
#[derive(Clone,Copy,Debug,Serialize,Deserialize)]
pub struct Config{pub capital:f64,pub leverage:f64,pub qty:f64,pub contracts:u32}
impl Config{pub fn for_asset(a:Asset)->R<Self>{Ok(Self{capital:100.,leverage:10.,qty:match a{Asset::Btc=>0.005,Asset::Eth=>0.05,_=>return Err("asset")},contracts:5})}}
#[derive(Clone,Debug,Serialize,Deserialize)]pub struct Exit{pub reason:String,pub requested_at:f64}
#[derive(Clone,Debug,Serialize,Deserialize)]pub struct Position{
    pub signal_entry_at:f64,pub side:i8,pub entry:f64,pub entry_at:f64,pub margin:f64,pub entry_fee:f64,pub fee_rate:f64,
    pub next_due:f64,pub interval:f64,pub funding:f64,pub funding_complete:bool,pub pending_exit:Option<Exit>
}
#[derive(Clone,Debug,Serialize,Deserialize)]pub struct State{
    pub started_at:f64,pub cash:Option<f64>,pub position:Option<Position>,pub closed:u64,pub unfilled:u64,pub missing_funding:u64
}
impl State{pub fn new(now:f64)->Self{Self{started_at:now,cash:Some(100.),position:None,closed:0,unfilled:0,missing_funding:0}}}
fn quote_json(q:Quote)->Value{json!({"at":q.at,"observed":q.observed,"bid":q.bid,"ask":q.ask,"bid_size":q.bid_size,"ask_size":q.ask_size})}
fn quote(v:&Value)->Option<Quote>{Some(Quote{at:n(&v["at"])?,observed:n(&v["observed"])?,bid:n(&v["bid"])?,ask:n(&v["ask"])?,bid_size:n(&v["bid_size"])?,ask_size:n(&v["ask_size"])?})}
fn fill(q:Option<Quote>,side:i8,lots:u32,now:f64)->Option<f64>{
    let q=q?;if ![-1,1].contains(&side)||lots==0||![q.at,q.observed,q.bid,q.ask,q.bid_size,q.ask_size,now].iter().all(|x|x.is_finite())||!age(now,q.at,2.)||q.at>q.observed||q.observed>now||q.bid<=0.||q.bid>q.ask{return None;}
    if side==1&&q.ask_size>=f64::from(lots){Some(q.ask)}else if side==-1&&q.bid_size>=f64::from(lots){Some(q.bid)}else{None}
}
pub fn isolated_margin(side:i8,qty:f64,entry:f64,mark:f64,margin:f64,maintenance:f64,fee:f64,funding:f64)->R<Value>{
    if ![-1,1].contains(&side)||![qty,entry,mark,margin].iter().all(|x|positive(*x))||!(0.0..1.0).contains(&maintenance)||!(0.0..1.0).contains(&fee)||!funding.is_finite(){return Err("invalid_liquidation_evidence");}
    let equity=margin+f64::from(side)*qty*(mark-entry)+funding;let required=qty*mark*(maintenance+fee);
    Ok(json!({"equity_usd":equity,"maintenance_and_close_fee_usd":required,"margin_deficit_usd":(required-equity).max(0.),"at_risk":equity<=required,"verified_exchange_liquidation":false}))
}
pub struct Engine{pub asset:Asset,pub config:Config,pub state:State,pub cursor:u64,pub events:Vec<Value>}
impl Engine{
    pub fn new(asset:Asset,now:f64)->R<Self>{Ok(Self{asset,config:Config::for_asset(asset)?,state:State::new(now),cursor:0,events:Vec::new()})}
    fn event(&mut self,now:f64,kind:&str,payload:Value){self.events.push(json!({"at":now,"kind":kind,"payload":payload}));}
    fn entry(&mut self,d:i8,obs:f64,now:f64,q:Option<Quote>,m:&Value,context:&Value)->R<()>{
        let c=self.config;
        let result=(||{
            if self.state.position.is_some()||self.state.cash.is_none()||!age(now,obs,5.){return Err("occupied_unknown_cash_or_stale_signal");}
            let price=fill(q,d,c.contracts,now).ok_or("executable_quote_missing")?;
            let terms=&m["terms"];let interval=n(&m["interval"]).ok_or("market_evidence_unavailable")?;let due=n(&m["next_due"]).ok_or("market_evidence_unavailable")?;
            let fresh=|key:&str,max:f64|n(&m[key]).is_some_and(|x|age(now,x,max));
            if !positive(interval)||!(due-now>0.&&due-now<=interval)||!fresh("rate_at",300.)||!fresh("product_at",600.)||!fresh("mark_at",5.){return Err("market_evidence_stale");}
            if c.qty*price>n(&terms["threshold"]).ok_or("market_evidence_unavailable")?||1./c.leverage<n(&terms["initial"]).ok_or("market_evidence_unavailable")?{return Err("unsupported_margin_tier");}
            let rate=n(&terms["fee"]).filter(|x|(0.0..0.01).contains(x)).ok_or("market_evidence_unavailable")?;
            let margin=price*c.qty/c.leverage;let fee=price*c.qty*rate;
            if self.state.cash.unwrap()<margin+fee{return Err("insufficient_isolated_cash");}
            Ok(Position{signal_entry_at:now,side:d,entry:price,entry_at:now,margin,entry_fee:fee,fee_rate:rate,next_due:due,interval,funding:0.,funding_complete:true,pending_exit:None})
        })();
        match result{
            Ok(p)=>{self.state.cash=self.state.cash.map(|v|v-p.entry_fee);let mut event=serde_json::to_value(&p).map_err(|_|"serialize")?;event["quote"]=quote_json(q.unwrap());event["source_observed_at"]=json!(obs);event["signal"]=context.clone();self.event(now,"modeled_entry",event);self.state.position=Some(p);},
            Err(reason)=>{self.state.unfilled+=1;self.event(now,"entry_unfilled",json!({"reason":reason,"signal_entry_at":now,"signal":context}));}
        }Ok(())
    }
    /// Compatibility path for the separate observed-quote RSI ledger.
    /// Cursor is the durable source event ID, not an internally generated signal.
    pub(crate) fn consume_observed(&mut self,seq:u64,kind:&str,ev:&Value,observed:f64,t:f64,q:Option<Quote>,m:&Value,exposure:(usize,f64),limits:(usize,f64))->R<()>{
        if seq<=self.cursor{return Ok(());}
        if kind=="entry"{
            let c=self.config;
            let result=(||->R<Position>{
                if self.state.position.is_some()||self.state.cash.is_none()||!age(t,observed,5.){return Err("occupied_unknown_cash_or_stale_signal");}
                let d=ev["side"].as_i64().filter(|x|[-1,1].contains(x)).ok_or("market_evidence_unavailable")? as i8;
                let price=fill(q,d,c.contracts,t).ok_or("executable_quote_missing")?;
                let terms=&m["terms"];let interval=n(&m["interval"]).ok_or("market_evidence_unavailable")?;let due=n(&m["next_due"]).ok_or("market_evidence_unavailable")?;
                let fresh=|k:&str,max:f64|n(&m[k]).is_some_and(|x|age(t,x,max));
                if !positive(interval)||!(due-t>0.&&due-t<=interval)||!fresh("rate_at",300.)||!fresh("product_at",600.)||!fresh("mark_at",5.){return Err("market_evidence_stale");}
                if c.qty*price>n(&terms["threshold"]).ok_or("market_evidence_unavailable")?||1./c.leverage<n(&terms["initial"]).ok_or("market_evidence_unavailable")?{return Err("unsupported_margin_tier");}
                let fee_rate=n(&terms["fee"]).filter(|x|(0.0..0.01).contains(x)).ok_or("market_evidence_unavailable")?;
                let margin=price*c.qty/c.leverage;let fee=price*c.qty*fee_rate;
                if exposure.0>=limits.0||exposure.1+margin>limits.1{return Err("portfolio_admission_limit");}
                if self.state.cash.unwrap()<margin+fee{return Err("insufficient_isolated_cash");}
                let at=n(&ev["entry_at"]).ok_or("market_evidence_unavailable")?;
                Ok(Position{signal_entry_at:at,side:d,entry:price,entry_at:t,margin,entry_fee:fee,fee_rate,next_due:due,interval,funding:0.,funding_complete:true,pending_exit:None})
            })();
            match result{
                Ok(p)=>{self.state.cash=self.state.cash.map(|v|v-p.entry_fee);let mut e=serde_json::to_value(&p).map_err(|_|"serialize")?;e["quote"]=quote_json(q.unwrap());e["source_observed_at"]=json!(observed);self.event(t,"modeled_entry",e);self.state.position=Some(p);},
                Err(reason)=>{self.state.unfilled+=1;self.event(t,"entry_unfilled",json!({"reason":reason,"signal_entry_at":ev["entry_at"]}));}
            }
        }else if kind=="trade_closed"{
            let reason=ev["reason"].as_str().unwrap_or("strategy_exit");
            if let Some(p)=&mut self.state.position{
                if n(&ev["entry_at"])==Some(p.signal_entry_at)&&p.pending_exit.is_none(){
                    p.pending_exit=Some(Exit{reason:reason.into(),requested_at:t});
                    self.event(t,"modeled_exit_requested",json!({"source_observed_at":observed,"reason":reason}));
                }
            }
        }
        self.cursor=seq;Ok(())
    }
    pub fn decide(&mut self,b:Option<Quote>,d:Option<Quote>,now:f64,q:Option<Quote>,m:&Value)->R<Action>{
        let (Some(b),Some(d))=(b,d)else{return Ok(Action::Hold);};
        if !b.valid(now)||!d.valid(now)||(b.at-d.at).abs()>1.{return Ok(Action::Hold);}
        let side=self.state.position.as_ref().map_or(0,|p|p.side);
        let a=lead_lag(self.asset,side,b,d,now);
        if a==Action::Hold||self.state.position.as_ref().is_some_and(|p|p.pending_exit.is_some()){return Ok(Action::Hold);}
        let (mut l,mut s)=(b.bid-d.ask,b.ask-d.bid);
        if self.asset==Asset::Eth{l/=d.ask;s/=d.bid;}
        let observed=b.observed.max(d.observed);
        let context=json!({"mode":"synchronized_l1","binance_bid":b.bid,"binance_ask":b.ask,"delta_bid":d.bid,"delta_ask":d.ask,"long_spread":l,"short_spread":s,"skew_s":(b.at-d.at).abs(),"signal_observed_at":observed,"usd_usdt_parity_assumed":true,"decision":a.name(),"decision_at":now,"quote_at":q.map(|q|q.at),"simulated":true,"actual_fill":false});
        self.cursor=self.cursor.checked_add(1).ok_or("cursor")?;
        match a{
            Action::OpenLong|Action::OpenShort=>self.entry(if a==Action::OpenLong{1}else{-1},observed,now,q,m,&context)?,
            Action::CloseLong|Action::CloseShort=>{
                if let Some(p)=&mut self.state.position{p.pending_exit=Some(Exit{reason:"spread_convergence".into(),requested_at:now});}
                self.event(now,"modeled_exit_requested",json!({"source_observed_at":observed,"reason":"spread_convergence","signal":context}));
            },
            Action::Hold=>{}
        }
        self.advance(now,q,m)?;Ok(a)
    }
    fn risk_at(&self,p:&Position,now:f64,m:&Value,buffer:f64)->R<Option<(f64,Value)>>{
        let Some(mark)=n(&m["mark"])else{return Ok(None);};let terms=&m["terms"];
        if p.pending_exit.is_some()||!p.funding_complete||!n(&m["mark_at"]).is_some_and(|t|age(now,t,5.))||!n(&m["product_at"]).is_some_and(|t|age(now,t,600.))||self.config.qty*mark>n(&terms["threshold"]).unwrap_or(0.){return Ok(None);}
        let adverse=mark-f64::from(p.side)*buffer;if !positive(adverse){return Ok(None);}
        let v=isolated_margin(p.side,self.config.qty,p.entry,adverse,p.margin,n(&terms["maintenance"]).ok_or("maintenance")?,p.fee_rate,p.funding)?;
        Ok(if v["at_risk"]==true{Some((mark,v))}else{None})
    }
    pub fn protect(&mut self,now:f64,m:&Value)->R<bool>{
        let Some(p)=&self.state.position else{return Ok(false);};let buffer=if self.asset==Asset::Btc{1.}else{0.2};
        if let Some((mark,mut v))=self.risk_at(p,now,m,buffer)?{
            self.state.position.as_mut().unwrap().pending_exit=Some(Exit{reason:"modeled_pre_liquidation".into(),requested_at:now});
            v["mark"]=json!(mark);v["buffer_points"]=json!(buffer);self.event(now,"pre_liquidation_requested",v);return Ok(true);
        }Ok(false)
    }
    pub fn advance(&mut self,now:f64,q:Option<Quote>,m:&Value)->R<()>{
        let Some(mut p)=self.state.position.take()else{return Ok(());};
        let c=self.config;
        if !positive(p.interval)||!p.next_due.is_finite()||(now-p.next_due)/p.interval>10000.{self.state.position=Some(p);return Err("funding_replay_limit");}
        while p.next_due<=now{
            let due=p.next_due;let e=&m["settlements"][format!("{}",due as i64)];
            let valid=n(&e["due"])==Some(due)&&n(&e["rate_at"]).is_some_and(|t|0.<due-t&&due-t<=300.)&&n(&e["mark_at"]).is_some_and(|t|0.<due-t&&due-t<=5.);
            let amount=if valid{n(&e["mark"]).zip(n(&e["rate"])).map(|(mark,rate)|-f64::from(p.side)*c.qty*mark*rate)}else{None};
            if let Some(amount)=amount{p.funding+=amount;}else{p.funding_complete=false;self.state.missing_funding+=1;}
            self.event(now,"modeled_funding",json!({"due":due,"amount":amount,"evidence":if amount.is_some(){e.clone()}else{Value::Null},"actual_settlement":false}));
            p.next_due+=p.interval;
        }
        if let Some((mark,mut v))=self.risk_at(&p,now,m,0.)?{
            p.pending_exit=Some(Exit{reason:"modeled_margin_breach".into(),requested_at:now});v["mark"]=json!(mark);self.event(now,"modeled_margin_breach",v);
        }
        if let Some(exit)=&p.pending_exit{
            if let Some(price)=fill(q,-p.side,c.contracts,now){
                let gross=f64::from(p.side)*(price-p.entry)*c.qty;let fee=price*c.qty*p.fee_rate;
                let delta=if p.funding_complete{Some((gross-fee+p.funding).max(-p.margin))}else{None};
                let net=delta.map(|d|d-p.entry_fee);self.state.cash=self.state.cash.zip(delta).map(|(x,y)|x+y);self.state.closed+=1;
                self.event(now,"modeled_trade_closed",json!({"entry":p.entry,"exit":price,"entry_at":p.entry_at,"signal_entry_at":p.signal_entry_at,"side":p.side,"quantity":c.qty,"gross_usd":gross,"entry_fee_usd":p.entry_fee,"exit_fee_usd":fee,"funding_usd":if p.funding_complete{Some(p.funding)}else{None},"net_usd":net,"reason":exit.reason,"exit_delay_s":now-exit.requested_at,"quote":quote_json(q.unwrap()),"actual_fill":false,"actual_liquidation":false}));
                return Ok(());
            }
        }
        self.state.position=Some(p);Ok(())
    }
}
pub fn fixture(v:&Value)->R<Value>{
    let asset=match v["asset"].as_str(){Some("BTC")=>Asset::Btc,Some("ETH")=>Asset::Eth,_=>return Err("asset")};
    let mut e=Engine::new(asset,0.)?;
    for x in v["events"].as_array().ok_or("events")?{
        let now=n(&x["now"]).ok_or("time")?;let q=quote(&x["quote"]);let m=&x["market"];
        match x["kind"].as_str(){Some("decide")=>{e.decide(quote(&x["binance"]),quote(&x["delta"]),now,q,m)?;},Some("advance")=>e.advance(now,q,m)?,Some("protect")=>{if e.protect(now,m)?{e.advance(now,q,m)?;}},_=>return Err("event")}
    }
    Ok(json!({"state":e.state,"cursor":e.cursor,"events":e.events}))
}
#[cfg(test)]mod tests{use super::*;
    #[test]fn liquidation_proxy_is_not_actual(){let v=isolated_margin(1,0.005,80000.,72000.,40.,0.005,0.00059,0.).unwrap();assert_eq!(v["at_risk"],true);assert_eq!(v["verified_exchange_liquidation"],false);}
}
