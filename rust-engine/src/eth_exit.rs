//! Pure ETH 15-minute paper exit-variant decisions. No order I/O.
#[derive(Clone,Copy,Debug,PartialEq,Eq)]pub enum Variant{Fixed2R,Protect}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]pub enum Exit{LiquidationProxy,TakeProfit,ProfitProtection,PreLiquidationStop,UnderlyingAtr}
#[derive(Clone,Copy,Debug)]pub struct Position{pub side:i8,pub entry:f64,pub risk:f64,pub stop:f64,pub target:f64,pub best:f64,pub liq_proxy:Option<f64>,pub preliq_stop:Option<f64>,pub protected:bool,pub trail_active:bool}
fn quantize(price:f64,tick:f64,side:i8)->f64{if side==1{((price-1e-9)/tick).ceil()*tick}else{((price+1e-9)/tick).floor()*tick}}
pub fn decision(p:&mut Position,mark:f64,tick:f64,variant:Variant)->Result<Option<Exit>,&'static str>{
    if ![-1,1].contains(&p.side)||![p.entry,p.risk,p.stop,p.target,p.best,mark,tick].iter().all(|x|x.is_finite()&&*x>0.)||[p.liq_proxy,p.preliq_stop].iter().flatten().any(|x|!x.is_finite()||*x<=0.){return Err("invalid_position_or_mark");}
    let d=f64::from(p.side);
    if p.liq_proxy.is_some_and(|x|d*(mark-x)<=0.){return Ok(Some(Exit::LiquidationProxy));}
    if variant==Variant::Fixed2R&&d*(mark-p.target)>=0.{return Ok(Some(Exit::TakeProfit));}
    if variant==Variant::Protect{
        if !p.protected&&d*(mark-p.target)>=0.{
            p.protected=true;p.trail_active=true;
            let floor=quantize(p.entry+d*1.75*p.risk,tick,-p.side);
            if d*(floor-p.stop)>0.{p.stop=floor;}
        }
        if p.protected{
            if d*(mark-p.best)>0.{p.best=mark;}
            let stop=quantize(p.best-d*1.5*p.risk,tick,-p.side);
            if d*(stop-p.stop)>0.{p.stop=stop;}
        }
    }
    if d*(mark-p.stop)<=0.{return Ok(Some(if p.protected{Exit::ProfitProtection}else if p.preliq_stop.is_some_and(|x|(p.stop-x).abs()<=tick/2.){Exit::PreLiquidationStop}else{Exit::UnderlyingAtr}));}
    Ok(None)
}
#[cfg(test)]mod tests{use super::*;#[test]fn protects_monotonically(){let mut p=Position{side:1,entry:100.,risk:10.,stop:90.,target:120.,best:100.,liq_proxy:Some(80.),preliq_stop:None,protected:false,trail_active:false};assert_eq!(decision(&mut p,120.,0.5,Variant::Protect),Ok(None));assert_eq!(p.stop,117.5);assert_eq!(decision(&mut p,140.,0.5,Variant::Protect),Ok(None));assert_eq!(p.stop,125.);assert_eq!(decision(&mut p,124.,0.5,Variant::Protect),Ok(Some(Exit::ProfitProtection)));}}
