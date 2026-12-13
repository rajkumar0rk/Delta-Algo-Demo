//! ETH 15m legacy, fixed-2R and profit-protection paper execution.
 //! Exact frozen strategy sizing and accounting, no private API or orders.
use crate::eth_exit::{self,Variant,Exit};
use rust_decimal::{Decimal,prelude::ToPrimitive};
use serde_json::{Value,json};
use std::str::FromStr;
type R<T>=Result<T,&'static str>;
const TICK:f64=0.05;const LOT:f64=0.01;const FEE:f64=0.0005*1.18;
#[derive(Clone,Copy,Debug,PartialEq,Eq)]pub enum Profile{Legacy,Fixed,Protect}
impl Profile{fn id(self)->&'static str{match self{Self::Legacy=>"legacy_15m",Self::Fixed=>"ETH_futures_paper15m_3atr_2r",Self::Protect=>"ETH_futures_paper15m_3atr_protect"}}}
fn n(v:&Value)->R<f64>{v.as_f64().filter(|x|x.is_finite()).ok_or("number")}
fn side(p:&Value)->R<i8>{match p["side"].as_str(){Some("buy")=>Ok(1),Some("sell")=>Ok(-1),_=>Err("side")}}
fn d(p:&Value)->R<f64>{Ok(f64::from(side(p)?))}
fn pos(x:f64)->bool{x.is_finite()&&x>0.}
fn quantize(x:f64,side:i8)->f64{if side==1{((x-1e-9)/TICK).ceil()*TICK}else{((x+1e-9)/TICK).floor()*TICK}}
fn decimal_round(x:f64,side:i8)->R<f64>{
    if !pos(x){return Err("stop_price");}
    let p=Decimal::from_str(&x.to_string()).map_err(|_|"decimal")?;
    let t=Decimal::from_str("0.05").map_err(|_|"decimal")?;
    (if side==1{(p/t).ceil()}else{(p/t).floor()}).checked_mul(t).and_then(|v|v.to_f64()).ok_or("decimal")
}
pub fn portfolio_proxy(entry:f64,qty:f64,side:i8,equity:f64,shock:f64)->R<Option<f64>>{
    if ![entry,qty,equity,shock].iter().all(|v|pos(*v))||shock>10.||![-1,1].contains(&side){return Err("portfolio_inputs");}
    let r=(shock/100.).max(0.005)*0.75;let cash=equity-qty*entry*FEE;
    if cash<=0.{return Err("portfolio_equity");}
    if side==1{let v=(qty*entry-cash)/(qty*(1.-r));Ok(if v>0.{Some(v)}else{None})}
    else{Ok(Some((qty*entry+cash)/(qty*(1.+r))))}
}
fn stop_proxy(entry:f64,liq:Option<f64>,side:i8)->R<Option<f64>>{
    let Some(liq)=liq else{return Ok(None);};
    let stop=decimal_round(liq+f64::from(side)*0.2,side)?;
    Ok(if f64::from(side)*(entry-stop)>0.{Some(stop)}else{None})
}
fn reason(e:Exit)->&'static str{match e{Exit::LiquidationProxy=>"liquidation_proxy",Exit::TakeProfit=>"take_profit",Exit::ProfitProtection=>"profit_protection",Exit::PreLiquidationStop=>"pre_liquidation_stop",Exit::UnderlyingAtr=>"underlying_atr"}}
pub struct Engine{
    profile:Profile,portfolio:bool,maintenance:f64,pub wallet:f64,pub position:Value,pub bar:Option<i64>,pub trades:Vec<Value>
}
impl Engine{
    pub fn new(profile:Profile,portfolio:bool,maintenance:f64,wallet:f64)->R<Self>{
        if !wallet.is_finite()||wallet<0.||!pos(maintenance)||maintenance>=1.{return Err("config");}
        Ok(Self{profile,portfolio:portfolio||profile!=Profile::Legacy,maintenance,wallet,position:Value::Null,bar:None,trades:Vec::new()})
    }
    fn open(&mut self,s:&Value,last:f64,mark:f64,q:&Value,t:f64)->R<()>{
        if !self.position.is_null(){return Ok(());}
        let c=n(&s["signal_close"])?;if !pos(c)||!pos(last)||!pos(mark){return Err("signal");}
        if (last-c).abs()/c>0.002{return Ok(());}
        let sign=side(s)?;let d=f64::from(sign);
        let fill=n(&q[if sign==1{"ask"}else{"bid"}])?;
        let b=n(&q["bid_size"])?;let a=n(&q["ask_size"])?;
        if !pos(fill)||!pos(b)||!pos(a){return Err("quote");}
        let by_target=(1000./(fill*LOT)+1e-10).floor();
        let by_pm=(10./0.01/(fill*LOT)+1e-10).floor();
        let contracts=if self.portfolio{by_target.min(by_pm)}else{by_target}.min(b.floor()).min(a.floor());
        if contracts<1.{return Ok(());}
        let qty=contracts*LOT;let notional=qty*fill;let margin=notional/100.;let fee=notional*FEE;
        if self.wallet<margin+fee{return Ok(());}
        let risk=if self.profile==Profile::Legacy{n(&s["stop_distance_points"])?}else{TICK.max((3.*n(&s["atr14"])?/TICK).round_ties_even()*TICK)};
        if !pos(risk){return Err("atr_risk");}
        let atr=quantize(fill-d*risk,sign);
        let liq=if self.portfolio{portfolio_proxy(fill,qty,sign,self.wallet,1.)?}else{
            let maint=self.maintenance/100.;if !(0.<maint&&maint<0.01){return Err("maintenance_tier");}
            Some(if sign==1{fill*(1.-0.01)/(1.-maint)}else{fill*(1.+0.01)/(1.+maint)})
        };
        let pre=stop_proxy(fill,liq,sign)?;
        let stop=pre.map_or(atr,|x|if sign==1{atr.max(x)}else{atr.min(x)});
        let stop=if d*(fill-stop)>0.{stop}else{atr};
        let mut p=json!({"asset":"ETH","symbol":"ETHUSD","strategy_profile":self.profile.id(),"side":s["side"],"size":(contracts as i64)*i64::from(sign),"contracts":contracts as u64,"qty":qty,"entry":fill,"notional_usd":notional,"margin_usd":margin,"market_data_source":"india_production_public","entry_fee_gst_usd":fee,"entry_time":t,"signal_bar_ts":s["bar_ts"],"initial_stop":stop,"preliq_stop":pre,"preliq_buffer":0.2,"stop":stop,"best":fill,"liq_proxy":liq,"trail_active":false});
        if self.profile==Profile::Legacy{
            p["strategy_atr_stop"]=json!(atr);
            p["activation_points"]=json!(TICK.max((fill*(150./80000.)/TICK).round_ties_even()*TICK));
            p["distance_points"]=json!(TICK.max((fill*(50./80000.)/TICK).round_ties_even()*TICK));
        }else{
            p["risk"]=json!(risk);p["target"]=json!(quantize(fill+d*2.*risk,sign));p["protected"]=false.into();
        }
        self.wallet-=fee;self.position=p;Ok(())
    }
    fn close(&mut self,reason:&str,mark:f64,q:&Value,t:f64)->R<()>{
        if self.position.is_null(){return Ok(());}
        let p=&self.position;let d=d(p)?;
        let price=n(&q[if d==1.{"bid"}else{"ask"}])?;
        let depth=n(&q[if d==1.{"bid_size"}else{"ask_size"}])?;
        let contracts=n(&p["contracts"])?;
        if self.profile!=Profile::Legacy&&depth<contracts{self.position["pending_exit"]=reason.into();return Ok(());}
        let qty=n(&p["qty"])?;let entry=n(&p["entry"])?;let held=(t-n(&p["entry_time"])?)/60.;
        let eligible=reason!="liquidation_proxy"&&held<=30.;
        let fee=if eligible||reason=="liquidation_proxy"{0.}else{qty*price*FEE};
        let penalty=if reason=="liquidation_proxy"{qty*price*FEE}else{0.};
        let gross=(price-entry)*qty*d;
        let realized=if reason=="liquidation_proxy"{let cap=if self.portfolio{self.wallet}else{n(&p["margin_usd"])?};(gross-penalty).max(-cap)}else{gross-fee};
        let new=(self.wallet+realized).max(0.);let entry_fee=n(&p["entry_fee_gst_usd"])?;let net=new-self.wallet-entry_fee;
        let total=entry_fee+fee+penalty;
        self.trades.push(json!({"side":p["side"],"contracts":p["contracts"],"qty":qty,"entry_price":entry,"exit_price":price,"gross_pnl_usd":gross,"net_pnl_usd":net,"commissions_usd":total/1.18,"gst_usd":total*0.18/1.18,"assumed_scalper_offer":eligible,"reason":reason,"underlying_exit_mark":mark,"trigger_stop":p["stop"],"signal_bar_ts":p["signal_bar_ts"],"trail_active_at_exit":p["trail_active"]}));
        self.wallet=new;self.position=Value::Null;Ok(())
    }
    pub fn observe(&mut self,mark:f64,q:&Value,t:f64)->R<()>{
        if self.position.is_null(){return Ok(());}
        if n(&q["timestamp"])?<n(&self.position["entry_time"])?{return Ok(());}
        if !pos(mark){return Err("mark");}
        let mut p=self.position.clone();let d=d(&p)?;
        let result=if self.profile==Profile::Legacy{
            if p["liq_proxy"].as_f64().is_some_and(|x|d*(mark-x)<=0.){Some("liquidation_proxy")}
            else{
                if d*(mark-n(&p["entry"])?)>=n(&p["activation_points"])?{p["trail_active"]=true.into();}
                if p["trail_active"]==true{
                    let best=if d==1.{mark.max(n(&p["best"])?)}else{mark.min(n(&p["best"])?)};let stop=best-d*n(&p["distance_points"])?;
                    p["best"]=json!(best);p["stop"]=json!(if d==1.{stop.max(n(&p["stop"])?)}else{stop.min(n(&p["stop"])?)}); 
                }
                if d*(mark-n(&p["stop"])?)<=0.{
                    let stop=n(&p["stop"])?;
                    if p["preliq_stop"].as_f64().is_some_and(|x|if d==1.{stop<=x+TICK/2.}else{stop>=x-TICK/2.}){Some("pre_liquidation_stop")}
                    else if p["trail_active"]==true{Some("underlying_trail")}else{Some("underlying_atr")}
                }else{None}
            }
        }else{
            let mut x=eth_exit::Position{side:side(&p)?,entry:n(&p["entry"])?,risk:n(&p["risk"])?,stop:n(&p["stop"])?,target:n(&p["target"])?,best:n(&p["best"])?,liq_proxy:p["liq_proxy"].as_f64(),preliq_stop:p["preliq_stop"].as_f64(),protected:p["protected"]==true,trail_active:p["trail_active"]==true};
            let r=eth_exit::decision(&mut x,mark,TICK,if self.profile==Profile::Fixed{Variant::Fixed2R}else{Variant::Protect})?.map(reason);
            p["stop"]=json!(x.stop);p["best"]=json!(x.best);p["protected"]=json!(x.protected);p["trail_active"]=json!(x.trail_active);r
        };
        let why=if result!=Some("liquidation_proxy")&&self.profile!=Profile::Legacy{p["pending_exit"].as_str().map(str::to_owned).or(result.map(str::to_owned))}else{result.map(str::to_owned)};
        self.position=p;if let Some(why)=why{self.close(&why,mark,q,t)?;}Ok(())
    }
    pub fn on_bar(&mut self,bar:i64,signal:&Value,prior:i8,direction:i8,last:f64,mark:f64,q:&Value,t:f64)->R<()>{
        let previous=self.bar; if previous.is_some_and(|x|bar<=x){return Ok(());}self.bar=Some(bar);
        if previous.is_none(){return Ok(());}
        if !self.position.is_null(){
            let sign=side(&self.position)?;
            if (sign==1&&prior==-1&&direction==1)||(sign==-1&&prior==1&&direction==-1){self.close("underlying_supertrend_flip",mark,q,t)?;}
        }else if !signal.is_null(){self.open(signal,last,mark,q,t)?;}Ok(())
    }
}
pub fn fixture(v:&Value)->R<Value>{
    let profile=match v["profile"].as_str(){Some("legacy")=>Profile::Legacy,Some("fixed")=>Profile::Fixed,Some("protect")=>Profile::Protect,_=>return Err("profile")};
    let mut e=Engine::new(profile,v["portfolio"]==true,0.25,100.)?;
    for x in v["events"].as_array().ok_or("events")?{
        let t=n(&x["time"])?;let mark=n(&x["mark"])?;let q=&x["quote"];
        if x["kind"]=="bar"{e.on_bar(x["bar"].as_i64().ok_or("bar")?,&x["signal"],x["prior"].as_i64().ok_or("prior")? as i8,x["direction"].as_i64().ok_or("direction")? as i8,n(&x["last"])?,mark,q,t)?;}else{e.observe(mark,q,t)?;}
    }
    Ok(json!({"wallet":e.wallet,"position":e.position,"bar":e.bar,"trades":e.trades}))
}
#[cfg(test)]mod tests{use super::*;#[test]fn synthetic_portfolio_threshold_is_account_wide(){
    assert_eq!(portfolio_proxy(100.,1.,1,200.,1.).unwrap(),None);
    assert!(portfolio_proxy(100.,1.,-1,100.,1.).unwrap().unwrap()>100.);
}}
