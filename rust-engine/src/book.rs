//! Verified Delta L2 book. Invalid delta invalidates the entire book.
use std::collections::BTreeMap;
use std::cmp::Ordering;
#[derive(Clone,Copy,Debug)]
struct Price(f64);
impl PartialEq for Price{fn eq(&self,o:&Self)->bool{self.0==o.0}}
impl Eq for Price{}
impl PartialOrd for Price{fn partial_cmp(&self,o:&Self)->Option<Ordering>{Some(self.cmp(o))}}
impl Ord for Price{fn cmp(&self,o:&Self)->Ordering{self.0.total_cmp(&o.0)}}
#[derive(Debug,PartialEq,Eq)]
pub enum Error { Symbol, Sequence, Level, Empty, Crossed, Checksum, Capacity }
#[derive(Clone,Debug)]
pub struct Level { pub price:String,pub size:String }
#[derive(Clone,Copy,Debug)]
pub enum Kind { Snapshot, Update }
pub struct Book {
    symbol:String, sequence:Option<u64>, asks:BTreeMap<Price,Level>, bids:BTreeMap<Price,Level>, max_levels:usize
}
impl Book {
    pub fn new(symbol:&str,max_levels:usize)->Self{Self{symbol:symbol.into(),sequence:None,asks:BTreeMap::new(),bids:BTreeMap::new(),max_levels}}
    pub fn invalidate(&mut self){self.sequence=None;self.asks.clear();self.bids.clear();}
    pub fn sequence(&self)->Option<u64>{self.sequence}
    fn apply(side:&mut BTreeMap<Price,Level>,changes:&[Level],max:usize)->Result<(),Error>{
        if changes.len()>max{return Err(Error::Capacity);}
        for l in changes {
            let p=l.price.parse::<f64>().map_err(|_|Error::Level)?;
            let q=l.size.parse::<f64>().map_err(|_|Error::Level)?;
            if !p.is_finite()||p<=0.0||!q.is_finite()||q<0.0{return Err(Error::Level);}
            let key=Price(p);
            // Reject alternate representations of an existing price rather than
            // silently changing exchange checksum semantics.
            if side.get(&key).is_some_and(|v|v.price!=l.price){return Err(Error::Level);}
            if q==0.0{side.remove(&key);}else{side.insert(key,l.clone());}
            if side.len()>max{return Err(Error::Capacity);}
        }
        Ok(())
    }
    fn checksum(&self)->u32{
        let mut crc=crc32fast::Hasher::new();
        for (i,l) in self.asks.values().take(10).enumerate(){
            if i>0{crc.update(b",");}crc.update(l.price.as_bytes());crc.update(b":");crc.update(l.size.as_bytes());
        }
        crc.update(b"|");
        for (i,l) in self.bids.values().rev().take(10).enumerate(){
            if i>0{crc.update(b",");}crc.update(l.price.as_bytes());crc.update(b":");crc.update(l.size.as_bytes());
        }
        crc.finalize()
    }
    pub fn update(&mut self,symbol:&str,kind:Kind,seq:u64,expected:u32,asks:&[Level],bids:&[Level])->Result<(),Error>{
        let result=(||{
            if symbol!=self.symbol{return Err(Error::Symbol);}
            match kind{Kind::Snapshot=>self.invalidate(),Kind::Update=>if self.sequence.and_then(|x|x.checked_add(1))!=Some(seq){return Err(Error::Sequence);}}
            Self::apply(&mut self.asks,asks,self.max_levels)?;
            Self::apply(&mut self.bids,bids,self.max_levels)?;
            let a=self.asks.first_key_value().ok_or(Error::Empty)?.0;
            let b=self.bids.last_key_value().ok_or(Error::Empty)?.0;
            if b>=a{return Err(Error::Crossed);}
            if self.checksum()!=expected{return Err(Error::Checksum);}
            self.sequence=Some(seq);Ok(())
        })();
        if result.is_err(){self.invalidate();}
        result
    }
    /// All verified levels in executable price order. No stale depth after gap.
    pub fn levels(&self)->Option<(Vec<(f64,f64)>,Vec<(f64,f64)>)>{
        self.sequence?;
        let b=self.bids.iter().rev().map(|(p,l)|Some((p.0,l.size.parse().ok()?))).collect::<Option<Vec<_>>>()?;
        let a=self.asks.iter().map(|(p,l)|Some((p.0,l.size.parse().ok()?))).collect::<Option<Vec<_>>>()?;
        Some((b,a))
    }
    pub fn bbo(&self)->Option<(f64,f64,f64,f64)>{
        self.sequence?;
        let (b,bs)=self.bids.last_key_value()?;
        let (a,asize)=self.asks.first_key_value()?;
        Some((b.0,a.0,bs.size.parse().ok()?,asize.size.parse().ok()?))
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    fn l(p:&str,q:&str)->Level{Level{price:p.into(),size:q.into()}}
    #[test]fn snapshot_gap_recovery(){
        let mut b=Book::new("XAUTUSD",100);
        let crc=crc32fast::hash(b"100.10:3|100.00:2");
        assert_eq!(b.update("XAUTUSD",Kind::Snapshot,1,crc,&[l("100.10","3")],&[l("100.00","2")]),Ok(()));
        assert_eq!(b.bbo(),Some((100.,100.1,2.,3.)));
        assert_eq!(b.update("XAUTUSD",Kind::Update,3,crc,&[],&[]),Err(Error::Sequence));
        assert!(b.bbo().is_none());
        assert_eq!(b.update("XAUTUSD",Kind::Update,4,crc,&[],&[]),Err(Error::Sequence));
        assert_eq!(b.update("XAUTUSD",Kind::Snapshot,5,crc,&[l("100.10","3")],&[l("100.00","2")]),Ok(()));
        assert_eq!(b.update("XAUTUSD",Kind::Update,6,0,&[],&[]),Err(Error::Checksum));
        assert!(b.bbo().is_none());
    }
}
