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
#[derive(Clone,Debug)]
struct Stored { price:String,size:String,quantity:f64 }
pub struct Book {
    symbol:String, sequence:Option<u64>, asks:BTreeMap<Price,Stored>, bids:BTreeMap<Price,Stored>, max_levels:usize
}
impl Book {
    pub fn new(symbol:&str,max_levels:usize)->Self{Self{symbol:symbol.into(),sequence:None,asks:BTreeMap::new(),bids:BTreeMap::new(),max_levels}}
    pub fn invalidate(&mut self){self.sequence=None;self.asks.clear();self.bids.clear();}
    pub fn sequence(&self)->Option<u64>{self.sequence}
    /// Relay snapshots preserve exact exchange checksum text and complete depth.
    pub(crate) fn wire_snapshot(&self,ts:&serde_json::Value)->Option<serde_json::Value>{
        let seq=self.sequence?;
        let a:Vec<_>=self.asks.values().map(|l|[l.price.clone(),l.size.clone()]).collect();
        let b:Vec<_>=self.bids.values().rev().map(|l|[l.price.clone(),l.size.clone()]).collect();
        Some(serde_json::json!({"type":"ob_updates","sy":self.symbol,"action":"snapshot","seq":seq,"cs":self.checksum(),"a":a,"b":b,"ts":ts}))
    }
    fn apply(side:&mut BTreeMap<Price,Stored>,changes:&[Level],max:usize)->Result<(),Error>{
        if changes.len()>max{return Err(Error::Capacity);}
        for l in changes {
            let p=l.price.parse::<f64>().map_err(|_|Error::Level)?;
            let q=l.size.parse::<f64>().map_err(|_|Error::Level)?;
            if !p.is_finite()||p<=0.0||!q.is_finite()||q<0.0{return Err(Error::Level);}
            let key=Price(p);
            // Reject alternate representations of an existing price rather than
            // silently changing exchange checksum semantics.
            if side.get(&key).is_some_and(|v|v.price!=l.price){return Err(Error::Level);}
            if q==0.0{side.remove(&key);}else{side.insert(key,Stored{price:l.price.clone(),size:l.size.clone(),quantity:q});}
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
    /// Caller-owned scratch buffers reuse capacity without truncating depth.
    /// On a gap clear BOTH buffers, so stale depth cannot be used.
    pub fn levels_into(&self,b:&mut Vec<(f64,f64)>,a:&mut Vec<(f64,f64)>)->Option<()>{
        b.clear();a.clear();self.sequence?;
        b.extend(self.bids.iter().rev().map(|(p,l)|(p.0,l.quantity)));
        a.extend(self.asks.iter().map(|(p,l)|(p.0,l.quantity)));
        Some(())
    }
    pub fn levels(&self)->Option<(Vec<(f64,f64)>,Vec<(f64,f64)>)>{
        let(mut b,mut a)=(Vec::new(),Vec::new());self.levels_into(&mut b,&mut a)?;Some((b,a))
    }
    pub fn bbo(&self)->Option<(f64,f64,f64,f64)>{
        self.sequence?;
        let (b,bs)=self.bids.last_key_value()?;
        let (a,asize)=self.asks.first_key_value()?;
        Some((b.0,a.0,bs.quantity,asize.quantity))
    }
    /// Before/after measurement on the identical verified book. Baseline
    /// intentionally reproduces the previous parse-and-allocate implementation.
    pub fn benchmark_depth()->serde_json::Value{
        use std::{hint::black_box,time::Instant};
        let mut book=Self::new("fixture",20000);
        for i in 0..1000{
            let q=format!("{}.125",i+1);
            let a=format!("{:.2}",10000.0+i as f64/100.);
            let b=format!("{:.2}",9999.0-i as f64/100.);
            Self::apply(&mut book.asks,&[Level{price:a,size:q.clone()}],20000).unwrap();
            Self::apply(&mut book.bids,&[Level{price:b,size:q}],20000).unwrap();
        }
        book.sequence=Some(1);
        let old=||{
            let b=book.bids.iter().rev().map(|(p,l)|Some((p.0,l.size.parse::<f64>().ok()?))).collect::<Option<Vec<_>>>().unwrap();
            let a=book.asks.iter().map(|(p,l)|Some((p.0,l.size.parse::<f64>().ok()?))).collect::<Option<Vec<_>>>().unwrap();
            (b,a)
        };
        let(mut bids,mut asks)=(Vec::new(),Vec::new());book.levels_into(&mut bids,&mut asks).unwrap();
        assert_eq!(old(),(bids.clone(),asks.clone()));
        for _ in 0..200{black_box(old());book.levels_into(&mut bids,&mut asks).unwrap();black_box((&bids,&asks));}
        let(mut before,mut after)=(Vec::with_capacity(2000),Vec::with_capacity(2000));
        for i in 0..2000{
            let mut baseline=||{let t=Instant::now();black_box(old());before.push(t.elapsed().as_nanos() as u64);};
            let mut optimized=||{let t=Instant::now();book.levels_into(&mut bids,&mut asks).unwrap();black_box((&bids,&asks));after.push(t.elapsed().as_nanos() as u64);};
            if i%2==0{baseline();optimized();}else{optimized();baseline();}
        }
        fn stats(v:&mut[u64])->serde_json::Value{v.sort_unstable();let q=|p:f64|v[((v.len()-1) as f64*p).ceil() as usize];serde_json::json!({"samples":v.len(),"p50_ns":q(0.5),"p95_ns":q(0.95),"p99_ns":q(0.99),"p999_ns":q(0.999)})}
        let before=stats(&mut before);let after=stats(&mut after);
        serde_json::json!({"event":"rust_depth_benchmark","levels_per_side":1000,"baseline":before,"optimized":after,"equal_output":true,"scope":"local_depth_materialization_only"})
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    fn l(p:&str,q:&str)->Level{Level{price:p.into(),size:q.into()}}
    #[test]fn reusable_depth_is_exact_and_never_stale(){
        let mut book=Book::new("XAUTUSD",100);let(mut b,mut a)=(Vec::new(),Vec::new());
        let crc=crc32fast::hash(b"100.10:3.125,100.20:4|100.00:2");
        book.update("XAUTUSD",Kind::Snapshot,1,crc,&[l("100.10","3.125"),l("100.20","4")],&[l("100.00","2")]).unwrap();
        book.levels_into(&mut b,&mut a).unwrap();assert_eq!(a,vec![(100.1,3.125),(100.2,4.)]);let capacity=a.capacity();
        let crc=crc32fast::hash(b"100.10:5.25|100.00:2");
        book.update("XAUTUSD",Kind::Update,2,crc,&[l("100.10","5.25"),l("100.20","0")],&[]).unwrap();
        book.levels_into(&mut b,&mut a).unwrap();assert_eq!(a,vec![(100.1,5.25)]);assert_eq!(a.capacity(),capacity);
        assert_eq!(book.bbo(),Some((100.,100.1,2.,5.25)));
        assert!(book.update("XAUTUSD",Kind::Update,4,crc,&[],&[]).is_err());
        assert!(book.levels_into(&mut b,&mut a).is_none());assert!(b.is_empty()&&a.is_empty());
    }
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
