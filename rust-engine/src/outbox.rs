//! Durable shadow execution outbox. Separates request preparation, attempted
//! transmission and verified terminal evidence. No actual HTTP writes here.
//! Restart never makes an attempted transmission eligible for automatic retry.
use crate::reconcile::{Expected,Fill,Terminal,Proof,verify};
use rusqlite::{params,Connection,OptionalExtension};
use fs2::FileExt;
use std::{fs::{File,OpenOptions},path::Path};
#[derive(Debug)]pub enum Error{Io(std::io::Error),Db(rusqlite::Error),Invalid,Pending,Proof}
impl From<std::io::Error> for Error{fn from(e:std::io::Error)->Self{Self::Io(e)}}
impl From<rusqlite::Error> for Error{fn from(e:rusqlite::Error)->Self{Self::Db(e)}}
#[derive(Debug,PartialEq,Eq)]pub struct Request{pub client_id:String,pub product:u64,pub side:i8,pub lots:u32,pub before:i64,pub reduce_only:bool}
#[derive(Debug,PartialEq,Eq)]pub enum State{Prepared,Attempted}
pub struct Outbox{db:Connection,_lock:File,product:u64}
impl Outbox{
    pub fn open(dir:&Path,account:&str,product:u64)->Result<Self,Error>{
        if product==0||product>i64::MAX as u64||account.is_empty()||account.len()>64||!account.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'||b==b'_'){return Err(Error::Invalid);}
        std::fs::create_dir_all(dir)?;
        let stem=format!("rust-shadow-outbox-{account}-{product}");
        let lock=OpenOptions::new().create(true).read(true).write(true).truncate(false).open(dir.join(format!("{stem}.lock")))?;
        lock.try_lock_exclusive()?;
        let db=Connection::open(dir.join(format!("{stem}.sqlite3")))?;
        db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS owner(id INTEGER PRIMARY KEY CHECK(id=1),account TEXT NOT NULL,product INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS outbox(client_id TEXT PRIMARY KEY,product INTEGER NOT NULL,side INTEGER NOT NULL,lots INTEGER NOT NULL,before_size INTEGER NOT NULL,reduce_only INTEGER NOT NULL,status TEXT NOT NULL,filled INTEGER,position INTEGER,average REAL,commission REAL);
            CREATE UNIQUE INDEX IF NOT EXISTS single_unresolved ON outbox((1)) WHERE status IN ('prepared','attempted');")?;
        db.execute("INSERT OR IGNORE INTO owner VALUES(1,?,?)",params![account,product])?;
        let owner:(String,u64)=db.query_row("SELECT account,product FROM owner WHERE id=1",[],|r|Ok((r.get(0)?,r.get(1)?)))?;
        if owner!=(account.to_owned(),product){return Err(Error::Invalid);}
        Ok(Self{db,_lock:lock,product})
    }
    pub fn pending(&self)->Result<Option<(Request,State)>,Error>{
        let row=self.db.query_row("SELECT client_id,product,side,lots,before_size,reduce_only,status FROM outbox WHERE status IN ('prepared','attempted')",[],|r|Ok((Request{client_id:r.get(0)?,product:r.get(1)?,side:r.get(2)?,lots:r.get(3)?,before:r.get(4)?,reduce_only:r.get(5)?},r.get::<_,String>(6)?))).optional()?;
        match row{None=>Ok(None),Some((r,s))=>Ok(Some((r,match s.as_str(){"prepared"=>State::Prepared,"attempted"=>State::Attempted,_=>return Err(Error::Invalid)})))}
    }
    pub fn prepare(&self,r:&Request)->Result<(),Error>{
        if r.product!=self.product||r.lots==0||![-1,1].contains(&r.side)||r.client_id.is_empty()||r.client_id.len()>32||!r.client_id.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'){return Err(Error::Invalid);}
        if r.reduce_only{
            if r.before==0||r.before.signum()==i64::from(r.side)||r.before.unsigned_abs()<u64::from(r.lots){return Err(Error::Invalid);}
        }else if r.before!=0{return Err(Error::Invalid);}
        if self.pending()?.is_some(){return Err(Error::Pending);}
        self.db.execute("INSERT INTO outbox(client_id,product,side,lots,before_size,reduce_only,status) VALUES(?,?,?,?,?,?,'prepared')",params![r.client_id,r.product,r.side,r.lots,r.before,r.reduce_only])?;
        Ok(())
    }
    /// Must be committed before invoking any future transport. The caller gets
    /// exactly one successful transition. A crash here leaves a reconcile-only intent.
    pub fn mark_attempted(&self,client_id:&str)->Result<(),Error>{
        if self.db.execute("UPDATE outbox SET status='attempted' WHERE client_id=? AND status='prepared'",params![client_id])?!=1{return Err(Error::Pending);}
        Ok(())
    }
    pub fn settle(&self,o:Terminal<'_>,fills:&[Fill<'_>],position:i64)->Result<Proof,Error>{
        let (r,state)=self.pending()?.ok_or(Error::Pending)?;
        if state!=State::Attempted{return Err(Error::Invalid);}
        let p=verify(Expected{client_id:&r.client_id,product:r.product,side:r.side,lots:r.lots,before:r.before},o,fills,position).ok_or(Error::Proof)?;
        if self.db.execute("UPDATE outbox SET status='verified',filled=?,position=?,average=?,commission=? WHERE client_id=? AND status='attempted'",params![p.filled,p.position,p.average,p.commission,r.client_id])?!=1{return Err(Error::Proof);}
        Ok(p)
    }
}
#[cfg(test)]mod tests{use super::*;
#[test]fn ambiguous_send_never_retries_and_partial_fill_is_verified(){
    let dir=std::env::temp_dir().join(format!("delta-rust-outbox-{}",std::process::id()));let _=std::fs::remove_dir_all(&dir);
    let r=Request{client_id:"rust-shadow-1".into(),product:7,side:1,lots:5,before:0,reduce_only:false};
    {let o=Outbox::open(&dir,"sub1",7).unwrap();o.prepare(&r).unwrap();o.mark_attempted(&r.client_id).unwrap();}
    {let o=Outbox::open(&dir,"sub1",7).unwrap();assert_eq!(o.pending().unwrap(),Some((r,State::Attempted)));assert!(o.mark_attempted("rust-shadow-1").is_err());
        let terminal=Terminal{client_id:"rust-shadow-1",order_id:"x",product:7,side:1,size:5,unfilled:3,terminal:true};
        assert!(o.settle(terminal.clone(),&[],2).is_err());
        let f=Fill{id:"a",order_id:"x",product:7,side:1,size:2,price:100.,commission:0.1,normal:true};
        assert_eq!(o.settle(terminal,&[f],2).unwrap().filled,2);assert!(o.pending().unwrap().is_none());
    }std::fs::remove_dir_all(dir).unwrap();
}}
