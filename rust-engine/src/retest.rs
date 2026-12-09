use crate::NS;
#[derive(Default)]pub struct Retest{setup:Option<(i8,f64,u64,bool)>}
impl Retest{
    pub fn reset(&mut self){self.setup=None;}
    pub fn step(&mut self,t:u64,d:i8,mid:f64,high:f64,low:f64)->i8{
        if ![-1,0,1].contains(&d)||![mid,high,low].iter().all(|x|x.is_finite()&&*x>0.)||high<low{self.reset();return 0;}
        if let Some((direction,level,created,touched))=self.setup{
            if t<created||t-created>300*NS||(d!=0&&d!=direction){self.reset();}
            else if !touched&&f64::from(direction)*(mid-level)<=0.{self.setup=Some((direction,level,created,true));return 0;}
            else if touched&&f64::from(direction)*(mid-level)>=level*0.0005{self.reset();return direction;}
            else{return 0;}
        }
        if d!=0{self.setup=Some((d,if d==1{high}else{low},t,false));}0
    }
}
#[cfg(test)]mod tests{use super::*;#[test]fn three_stages(){let mut r=Retest::default();assert_eq!(r.step(NS,1,101.,100.,99.),0);assert_eq!(r.step(2*NS,0,100.,100.,99.),0);assert_eq!(r.step(3*NS,0,101.,100.,99.),1);}}
