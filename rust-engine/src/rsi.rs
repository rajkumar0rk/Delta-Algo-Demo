//! Streaming indicator primitives for paused RSI lanes. No activation.
#[derive(Default)]pub struct WilderRsi{last:Option<f64>,up:f64,down:f64,n:u32}
impl WilderRsi{pub fn update(&mut self,c:f64)->Option<f64>{
    if !c.is_finite()||c<=0.{return None;}
    let Some(last)=self.last.replace(c) else{return None;};
    let d=c-last;let u=d.max(0.);let v=(-d).max(0.);
    if self.n<14{self.n+=1;self.up+=u/14.;self.down+=v/14.;}else{self.up=(self.up*13.+u)/14.;self.down=(self.down*13.+v)/14.;}
    if self.n<14{None}else if self.down==0.{Some(if self.up==0.{50.}else{100.})}else{Some(100.-100./(1.+self.up/self.down))}
}}
#[derive(Default)]pub struct Ema50{value:Option<f64>,n:u32}
impl Ema50{pub fn update(&mut self,c:f64)->Option<f64>{if !c.is_finite()||c<=0.{return None;}self.n=self.n.saturating_add(1);self.value=Some(self.value.map_or(c,|v|v+2./51.*(c-v)));if self.n>=50{self.value}else{None}}}
#[cfg(test)]mod tests{use super::*;#[test]fn warmup(){let mut r=WilderRsi::default();for n in 1..15{assert!(r.update(n as f64).is_none());}assert_eq!(r.update(15.),Some(100.));let mut e=Ema50::default();for _ in 0..49{assert!(e.update(10.).is_none());}assert_eq!(e.update(10.),Some(10.));}}
