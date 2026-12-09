//! Native consumer for the existing protected Unix datagram BBO protocol.
//! Only bind after the service owner lock has been obtained and the Python
//! consumer has stopped. Shadow runs must not bind this single-consumer socket.
use serde_json::{Value,json};
use std::{collections::HashMap,io::{self,IoSliceMut},os::{fd::AsRawFd,unix::{fs::{FileTypeExt,MetadataExt,PermissionsExt},net::UnixDatagram}},path::{Path,PathBuf},time::Duration};
use nix::{sys::socket::{self,ControlMessageOwned,MsgFlags,sockopt},unistd::Uid};
#[derive(Clone,Copy,Debug,PartialEq,Eq,Hash)]pub enum Instrument{Btc,Eth}
impl Instrument{fn from(v:&Value)->Option<Self>{match v.as_str()?{"BTC"=>Some(Self::Btc),"ETH"=>Some(Self::Eth),_=>None}}}
fn n(v:&Value)->Option<f64>{v.as_f64().filter(|x|x.is_finite())}
fn age(x:f64,max:f64)->bool{(0.0..=max).contains(&x)}
fn close(a:f64,b:f64)->bool{(a-b).abs()<=1e-9_f64.max(1e-8*a.abs().max(b.abs()))}
pub fn validate(p:&Value,now:f64)->Option<Instrument>{
    if p["v"].as_u64()!=Some(1)||p["seq"].as_u64().filter(|s|*s>0).is_none()||p["epoch"].as_str()?.len()!=32{return None;}
    let asset=Instrument::from(&p["asset"])?;
    let published=n(&p["published_at"])?;let evaluated=n(&p["evaluated_at"])?;
    if !age(now-published,0.75)||!age(published-evaluated,0.75){return None;}
    let live=p.get("live")?;
    if live.is_null(){return Some(asset);}
    if p["connected"]["binance_book"]!=true||p["connected"]["delta"]!=true||live["mode"]!="synchronized_l1"{return None;}
    let b=n(&p["binance_at"])?;let d=n(&p["delta_at"])?;
    let bb=n(&live["binance_bid"])?;let ba=n(&live["binance_ask"])?;let db=n(&live["delta_bid"])?;let da=n(&live["delta_ask"])?;
    let long=n(&live["long_spread"])?;let short=n(&live["short_spread"])?;let skew=n(&live["skew_s"])?;let observed=n(&live["signal_observed_at"])?;
    if !(bb>0.&&bb<=ba&&db>0.&&db<=da&&age(evaluated-b,2.)&&age(evaluated-d,2.)&&age(now-b,2.)&&age(now-d,2.)&&age(now-observed,2.)&&b.max(d)<=observed&&observed<=evaluated&&age(skew,1.)&&(skew-(b-d).abs()).abs()<=1e-6){return None;}
    let(l,s)=if asset==Instrument::Btc{(bb-da,ba-db)}else{((bb-da)/da,(ba-db)/db)};
    if !close(l,long)||!close(s,short){return None;}
    Some(asset)
}
#[derive(Default)]pub struct Cache{latest:HashMap<Instrument,Value>,gaps:HashMap<Instrument,u64>,received:HashMap<Instrument,u64>,pub invalid:u64}
impl Cache{
    pub fn accept(&mut self,p:Value,now:f64)->Option<Instrument>{
        let Some(asset)=validate(&p,now)else{self.invalid+=1;return None;};
        if let Some(old)=self.latest.get(&asset){
            if n(&p["published_at"])?<n(&old["published_at"])?||(p["epoch"]==old["epoch"]&&p["seq"].as_u64()?<=old["seq"].as_u64()?){self.invalid+=1;return None;}
            if p["epoch"]==old["epoch"]{let gap=p["seq"].as_u64()?.saturating_sub(old["seq"].as_u64()?).saturating_sub(1);*self.gaps.entry(asset).or_default()+=gap;}
        }
        self.latest.insert(asset,p);*self.received.entry(asset).or_default()+=1;Some(asset)
    }
    pub fn health(&self,a:Instrument,now:f64)->Value{
        let Some(p)=self.latest.get(&a)else{return json!({"latest_live":null});};
        if validate(p,now).is_none()||p["live"].is_null(){return json!({"latest_live":null});}
        json!({"latest_live":p["live"],"connected":p["connected"],"loop_age_s":now-n(&p["evaluated_at"]).unwrap(),"binance_book_age_s":now-n(&p["binance_at"]).unwrap(),"market":{"quote_age_s":now-n(&p["delta_at"]).unwrap()}})
    }
    pub fn metrics(&self,a:Instrument)->(u64,u64){(*self.received.get(&a).unwrap_or(&0),*self.gaps.get(&a).unwrap_or(&0))}
}
pub struct Receiver{socket:UnixDatagram,path:PathBuf,inode:u64}
impl Receiver{
    /// Caller must already hold the existing exclusive runner lock.
    pub fn bind(path:&Path)->io::Result<Self>{
        let err=||io::Error::new(io::ErrorKind::PermissionDenied,"unsafe_signal_path");
        let parent=path.parent().ok_or_else(err)?;
        let m=std::fs::symlink_metadata(parent)?;
        let uid=Uid::current().as_raw();
        if !m.is_dir()||m.uid()!=uid||m.permissions().mode()&0o077!=0{return Err(err());}
        // Do not unlink an existing socket blindly. The cutover must confirm
        // the old owner exited and remove only its known stale socket.
        if std::fs::symlink_metadata(path).is_ok(){return Err(io::Error::new(io::ErrorKind::AddrInUse,"signal_socket_exists"));}
        let socket=UnixDatagram::bind(path)?;
        let inode=std::fs::symlink_metadata(path)?.ino();
        let r=Self{socket,path:path.to_path_buf(),inode};
        std::fs::set_permissions(path,std::fs::Permissions::from_mode(0o600))?;
        socket::setsockopt(&r.socket,sockopt::PassCred,&true).map_err(io::Error::from)?;
        socket::setsockopt(&r.socket,sockopt::RcvBuf,&65536).map_err(io::Error::from)?;
        r.socket.set_read_timeout(Some(Duration::from_millis(200)))?;
        Ok(r)
    }
    pub fn receive(&self)->io::Result<Option<Value>>{
        let mut bytes=[0u8;8192];let mut iov=[IoSliceMut::new(&mut bytes)];
        let mut ancillary=nix::cmsg_space!(libc_cred::Credential);
        let msg=socket::recvmsg::<()>(self.socket.as_raw_fd(),&mut iov,Some(&mut ancillary),MsgFlags::empty()).map_err(io::Error::from)?;
        if msg.flags.intersects(MsgFlags::MSG_TRUNC|MsgFlags::MSG_CTRUNC){return Ok(None);}
        let uid=Uid::current().as_raw();
        let authorized=msg.cmsgs().map_err(io::Error::from)?.any(|c|match c{ControlMessageOwned::ScmCredentials(c)=>c.uid()==uid,_=>false});
        let count=msg.bytes;
        if !authorized{return Ok(None);}
        Ok(serde_json::from_slice(&bytes[..count]).ok())
    }
}
mod libc_cred{pub type Credential=nix::libc::ucred;}
impl Drop for Receiver{fn drop(&mut self){if std::fs::symlink_metadata(&self.path).ok().is_some_and(|m|m.file_type().is_socket()&&m.ino()==self.inode){let _=std::fs::remove_file(&self.path);}}}
#[cfg(test)]mod tests{
    use super::*;
    fn packet(seq:u64)->Value{json!({"v":1,"asset":"BTC","epoch":"0123456789abcdef0123456789abcdef","seq":seq,"published_at":100.,"evaluated_at":99.9,"binance_at":99.8,"delta_at":99.8,"connected":{"binance_book":true,"delta":true},"live":{"mode":"synchronized_l1","binance_bid":80101.,"binance_ask":80102.,"delta_bid":80000.,"delta_ask":80001.,"long_spread":100.,"short_spread":102.,"skew_s":0.,"signal_observed_at":99.8}})}
    #[test]fn stale_replay_and_corrupt_spread(){
        let mut c=Cache::default();assert_eq!(c.accept(packet(1),100.),Some(Instrument::Btc));assert_eq!(c.accept(packet(1),100.),None);
        assert_eq!(c.accept(packet(4),100.),Some(Instrument::Btc));assert_eq!(c.metrics(Instrument::Btc),(2,2));
        assert!(c.health(Instrument::Btc,101.)["latest_live"].is_null());
        let mut p=packet(5);p["live"]["long_spread"]=999.into();assert_eq!(c.accept(p,100.),None);
    }
    #[test]fn unix_peer_authenticated(){
        let dir=std::env::temp_dir().join(format!("rust-signal-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&dir).unwrap();std::fs::set_permissions(&dir,std::fs::Permissions::from_mode(0o700)).unwrap();
        {let path=dir.join("signal.sock");let r=Receiver::bind(&path).unwrap();let s=UnixDatagram::unbound().unwrap();s.send_to(packet(1).to_string().as_bytes(),&path).unwrap();assert_eq!(r.receive().unwrap(),Some(packet(1)));}
        std::fs::remove_dir_all(dir).unwrap();
    }
}
