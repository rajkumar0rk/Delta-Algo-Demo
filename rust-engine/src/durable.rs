//! Separate shadow SQLite journal. Exclusive account/product lock, durable intent
//! before any simulated submission, no automatic retries or position adoption.
use crate::{Action,Intent,Inventory,OrderGate};
use fs2::FileExt;
use rusqlite::{Connection,params};
use std::{fs::{File,OpenOptions},path::Path};
#[derive(Debug)]
pub enum Error{Io(std::io::Error),Sql(rusqlite::Error),State,Gate(crate::Reject)}
impl From<std::io::Error> for Error{fn from(e:std::io::Error)->Self{Self::Io(e)}}
impl From<rusqlite::Error> for Error{fn from(e:rusqlite::Error)->Self{Self::Sql(e)}}
impl From<crate::Reject> for Error{fn from(e:crate::Reject)->Self{Self::Gate(e)}}
pub struct Journal{db:Connection,_lock:File,gate:OrderGate}
impl Journal{
    /// Caller supplies a dedicated shadow directory. Never open Python live DB.
    pub fn open(dir:&Path,account:&str,product:&str,lots:u32)->Result<Self,Error>{
        if lots==0||account.is_empty()||product.is_empty()||![account,product].iter().all(|s|s.len()<=64&&s.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'||b==b'_')){return Err(Error::State);}
        std::fs::create_dir_all(dir)?;
        let name=format!("shadow-{account}-{product}");
        let lock=OpenOptions::new().read(true).write(true).create(true).truncate(false).open(dir.join(format!("{name}.lock")))?;
        lock.try_lock_exclusive()?;
        let db=Connection::open(dir.join(format!("{name}.sqlite3")))?;
        db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS identity(id INTEGER PRIMARY KEY CHECK(id=1),account TEXT,product TEXT,lots INTEGER);
            CREATE TABLE IF NOT EXISTS intent(seq INTEGER PRIMARY KEY,side INTEGER,lots INTEGER,reduce_only INTEGER,filled INTEGER,position INTEGER);
            CREATE TABLE IF NOT EXISTS diagnostic(id INTEGER PRIMARY KEY,at_ms INTEGER,reason TEXT);")?;
        db.execute("INSERT OR IGNORE INTO identity VALUES(1,?,?,?)",params![account,product,lots])?;
        let identity:(String,String,u32)=db.query_row("SELECT account,product,lots FROM identity WHERE id=1",[],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?;
        if identity!=(account.into(),product.into(),lots){return Err(Error::State);}
        let mut gate=OrderGate::new(lots).ok_or(Error::State)?;
        {
            let mut stmt=db.prepare("SELECT seq,side,lots,reduce_only,filled,position FROM intent ORDER BY seq")?;
            let mut rows=stmt.query([])?;
            while let Some(r)=rows.next()?{
                let p=Intent{sequence:r.get(0)?,side:r.get(1)?,lots:r.get(2)?,reduce_only:r.get(3)?};
                let a=match(p.side,p.reduce_only){(1,false)=>Action::OpenLong,(-1,false)=>Action::OpenShort,(-1,true)=>Action::CloseLong,(1,true)=>Action::CloseShort,_=>return Err(Error::State)};
                gate.record(a,p,true)?;
                let fill:Option<u32>=r.get(4)?;let pos:Option<i64>=r.get(5)?;
                match(fill,pos){(Some(f),Some(p))=>gate.reconcile(r.get(0)?,f,p)?,(None,None)=>{},_=>return Err(Error::State)}
            }
        }
        Ok(Self{db,_lock:lock,gate})
    }
    pub fn inventory(&self)->Inventory{self.gate.inventory()}
    pub fn pending(&self)->Option<Intent>{self.gate.pending()}
    pub fn prepare(&mut self,a:Action,seq:u64)->Result<Intent,Error>{
        let p=self.gate.prepare(a,seq)?;
        self.db.execute("INSERT INTO intent VALUES(?,?,?,?,NULL,NULL)",params![p.sequence,p.side,p.lots,p.reduce_only])?;
        self.gate.record(a,p,true)?;
        Ok(p)
    }
    /// Local replay proof only. Real authenticated terminal order and exact fill
    /// ownership validation must be implemented before this can drive orders.
    pub fn reconcile_simulated(&mut self,seq:u64,fill:u32,pos:i64)->Result<(),Error>{
        let p=self.gate.pending().ok_or(Error::State)?;
        let before=match self.gate.inventory(){Inventory::Flat=>0,Inventory::Long=>i64::from(p.lots),Inventory::Short=>-i64::from(p.lots)};
        if p.sequence!=seq||(fill!=0&&fill!=p.lots)||pos!=before+i64::from(p.side)*i64::from(fill){return Err(Error::State);}
        if self.db.execute("UPDATE intent SET filled=?,position=? WHERE seq=? AND filled IS NULL",params![fill,pos,seq])?!=1{return Err(Error::State);}
        self.gate.reconcile(seq,fill,pos)?;Ok(())
    }
    pub fn diagnostic(&self,at_ms:u64,reason:&str)->Result<(),Error>{
        if reason.len()>80||!reason.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'_'){return Err(Error::State);}
        self.db.execute("INSERT INTO diagnostic(at_ms,reason) VALUES(?,?)",params![at_ms,reason])?;
        self.db.execute("DELETE FROM diagnostic WHERE id <= (SELECT max(id)-20000 FROM diagnostic)",[])?;
        Ok(())
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn restart_pending_and_history(){
        let dir=std::env::temp_dir().join(format!("delta-rust-journal-{}",std::process::id()));
        let _=std::fs::remove_dir_all(&dir);
        {
            let mut j=Journal::open(&dir,"demo1","XAUTUSD",1).unwrap();
            assert!(Journal::open(&dir,"demo1","XAUTUSD",1).is_err());
            j.prepare(Action::OpenLong,1).unwrap();
        }
        {
            let mut j=Journal::open(&dir,"demo1","XAUTUSD",1).unwrap();
            assert!(j.pending().is_some());
            assert!(j.prepare(Action::OpenLong,2).is_err());
            assert!(j.reconcile_simulated(1,1,0).is_err());
            j.reconcile_simulated(1,1,1).unwrap();
            assert!(j.prepare(Action::CloseLong,2).unwrap().reduce_only);
            j.reconcile_simulated(2,1,0).unwrap();
        }
        {
            let j=Journal::open(&dir,"demo1","XAUTUSD",1).unwrap();
            assert_eq!(j.inventory(),Inventory::Flat);assert!(j.pending().is_none());
        }
        std::fs::remove_dir_all(dir).unwrap();
    }
}
