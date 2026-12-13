//! Streaming EMA20, Wilder ATR10/14 and Supertrend 10x3. Closed bars only.
#[derive(Clone,Copy,Debug)]
pub struct Bar{pub high:f64,pub low:f64,pub close:f64,pub volume:f64}
#[derive(Clone,Copy,Debug,Default)]
pub struct Output{pub ema:f64,pub atr14:Option<f64>,pub st:Option<f64>,pub direction:i8,pub atr_ratio:Option<f64>,pub volume_ratio:Option<f64>}
struct Rma{n:usize,count:usize,sum:f64,value:Option<f64>}
impl Rma{fn new(n:usize)->Self{Self{n,count:0,sum:0.,value:None}}fn push(&mut self,x:f64)->Option<f64>{if let Some(v)=self.value{self.value=Some((v*(self.n-1) as f64+x)/self.n as f64);}else{self.sum+=x;self.count+=1;if self.count==self.n{self.value=Some(self.sum/self.n as f64);}}self.value}}
pub struct Indicators{ema:Option<f64>,previous:Option<f64>,atr10:Rma,atr14:Rma,bands:Option<(f64,f64,i8)>,atr_history:std::collections::VecDeque<f64>,vol_history:std::collections::VecDeque<f64>}
impl Default for Indicators{fn default()->Self{Self{ema:None,previous:None,atr10:Rma::new(10),atr14:Rma::new(14),bands:None,atr_history:std::collections::VecDeque::with_capacity(20),vol_history:std::collections::VecDeque::with_capacity(20)}}}
impl Indicators{
    pub fn push(&mut self,b:Bar)->Option<Output>{
        if ![b.high,b.low,b.close,b.volume].iter().all(|x|x.is_finite())||b.low<=0.||b.low>b.close||b.close>b.high||b.volume<0.{return None;}
        let tr=self.previous.map_or(b.high-b.low,|p|(b.high-b.low).max((b.high-p).abs()).max((b.low-p).abs()));
        let ema=self.ema.map_or(b.close,|p|(2./21.)*b.close+(1.-2./21.)*p);
        let a10=self.atr10.push(tr);let a14=self.atr14.push(tr);
        let avg=|v:&std::collections::VecDeque<f64>|if v.len()==20{let a=v.iter().sum::<f64>()/20.;if a>0.{Some(a)}else{None}}else{None};
        let atr_ratio=a14.zip(avg(&self.atr_history)).map(|(x,y)|x/y);
        let volume_ratio=avg(&self.vol_history).map(|a|b.volume/a);
        if let Some(a)=a14{if self.atr_history.len()==20{self.atr_history.pop_front();}self.atr_history.push_back(a);}
        if self.vol_history.len()==20{self.vol_history.pop_front();}self.vol_history.push_back(b.volume);
        if let Some(a)=a10{
            let mid=(b.high+b.low)/2.;let(up,lo)=(mid+3.*a,mid-3.*a);
            self.bands=Some(match self.bands{
                None=>(up,lo,1),
                Some((pu,pl,d))=>{
                    let prev=self.previous.expect("prior bar");
                    let u=if up<pu||prev>pu{up}else{pu};
                    let l=if lo>pl||prev<pl{lo}else{pl};
                    let dir=if d==1{if b.close>u{-1}else{1}}else if b.close<l{1}else{-1};
                    (u,l,dir)
                }
            });
        }
        self.ema=Some(ema);self.previous=Some(b.close);
        let (st,direction)=self.bands.map_or((None,0),|(u,l,d)|(Some(if d==-1{l}else{u}),d));
        Some(Output{ema,atr14:a14,st,direction,atr_ratio,volume_ratio})
    }
}
pub fn reclaim(current:Output,prior:Output,bar:Bar,legacy_filter:bool)->i8{
    if current.atr14.is_none(){return 0;}
    if legacy_filter&&(!current.atr_ratio.is_some_and(|x|x>=1.)||!current.volume_ratio.is_some_and(|x|x>=1.5)){return 0;}
    if current.direction==-1&&prior.direction==-1&&bar.low<=current.ema&&bar.close>current.ema{1}
    else if current.direction==1&&prior.direction==1&&bar.high>=current.ema&&bar.close<current.ema{-1}else{0}
}
#[cfg(test)]mod tests{use super::*;#[test]fn wilder_seed(){let mut i=Indicators::default();for k in 0..40{let o=i.push(Bar{high:101.,low:99.,close:100.,volume:10.}).unwrap();assert_eq!(o.ema,100.);if k>=13{assert_eq!(o.atr14,Some(2.));}if k>=33{assert_eq!(o.atr_ratio,Some(1.));}}}}
