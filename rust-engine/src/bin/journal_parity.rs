//! Compare logical SQLite contents of two quiesced offline copies. No journal mutation.
#![forbid(unsafe_code)]
use rusqlite::{Connection,OpenFlags,types::ValueRef};
use sha2::{Digest,Sha256};
use std::{path::Path, time::Duration};
type R<T>=Result<T,String>;
const ROW_LIMIT:usize=2_000_000;
fn err<T>(v:rusqlite::Result<T>)->R<T>{v.map_err(|_|"sqlite_read_failed".into())}
fn open(p:&Path)->R<Connection>{
    if !p.is_file(){return Err("database_missing".into());}
    // Refuse a live WAL or rollback journal; callers must make SQLite backup snapshots.
    for suffix in ["-wal","-shm","-journal"]{let mut x=p.as_os_str().to_os_string();x.push(suffix);if Path::new(&x).exists(){return Err("database_not_quiesced".into());}}
    let c=err(Connection::open_with_flags(p,OpenFlags::SQLITE_OPEN_READ_ONLY))?;
    err(c.busy_timeout(Duration::from_secs(5)))?;
    err(c.execute_batch("PRAGMA query_only=ON; BEGIN"))?;
    let mut s=err(c.prepare("PRAGMA integrity_check"))?;let mut rows=err(s.query([]))?;
    let first=err(rows.next())?.ok_or("integrity_missing")?;
    if err(first.get::<_,String>(0))?!="ok"||err(rows.next())?.is_some(){return Err("database_integrity_failed".into());}
    drop(rows);drop(s);Ok(c)
}
fn add(h:&mut Sha256,b:&[u8]){h.update((b.len() as u64).to_le_bytes());h.update(b);}
fn quoted(s:&str)->String{format!("\"{}\"",s.replace('"',"\"\""))}
fn schema(c:&Connection)->R<Vec<(String,String,String,String)>>{
    let mut s=err(c.prepare("SELECT type,name,tbl_name,coalesce(sql,'') FROM sqlite_schema ORDER BY type,name,tbl_name"))?;
    let rows=err(s.query_map([],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?))))?;
    err(rows.collect::<rusqlite::Result<Vec<_>>>())
}
fn table(c:&Connection,name:&str)->R<Vec<[u8;32]>>{
    let mut s=err(c.prepare(&format!("SELECT * FROM {}",quoted(name))))?;
    let n=s.column_count();let mut rows=err(s.query([]))?;let mut hashes=Vec::new();
    while let Some(r)=err(rows.next())?{
        if hashes.len()==ROW_LIMIT{return Err("row_limit_exceeded".into());}
        let mut h=Sha256::new();
        for i in 0..n{match err(r.get_ref(i))?{
            ValueRef::Null=>h.update([0]),
            ValueRef::Integer(x)=>{h.update([1]);add(&mut h,&x.to_le_bytes());},
            ValueRef::Real(x)=>{h.update([2]);add(&mut h,&x.to_bits().to_le_bytes());},
            ValueRef::Text(x)=>{h.update([3]);add(&mut h,x);},
            ValueRef::Blob(x)=>{h.update([4]);add(&mut h,x);},
        }}
        hashes.push(h.finalize().into());
    } hashes.sort_unstable();Ok(hashes)
}
fn compare(a:&Path,b:&Path)->R<(usize,usize)>{
    if a.canonicalize().map_err(|_|"path")?==b.canonicalize().map_err(|_|"path")?{return Err("distinct_snapshots_required".into());}
    let a=open(a)?;let b=open(b)?;let sa=schema(&a)?;let sb=schema(&b)?;
    if sa!=sb{return Err("schema_mismatch".into());}
    let mut tables=0;let mut rows=0;
    for (kind,name,_,sql) in sa{if kind=="table"{
        if sql.to_ascii_uppercase().starts_with("CREATE VIRTUAL TABLE"){return Err("virtual_table_requires_specific_validation".into());}
        let x=table(&a,&name)?;let y=table(&b,&name)?;
        if x!=y{return Err("table_content_mismatch".into());} tables+=1;rows+=x.len();
    }}
    if tables==0{return Err("empty_schema".into());}
    for pragma in ["user_version","application_id"]{let query=format!("PRAGMA {pragma}");let x:i64=err(a.query_row(&query,[],|r|r.get(0)))?;let y:i64=err(b.query_row(&query,[],|r|r.get(0)))?;if x!=y{return Err("metadata_mismatch".into());}}
    Ok((tables,rows))
}
fn main(){let args:Vec<_>=std::env::args_os().skip(1).collect();if args.len()!=3||args[0]!="--offline-copies"{eprintln!("usage: journal_parity --offline-copies BEFORE.sqlite3 AFTER.sqlite3");std::process::exit(2);}
    match compare(Path::new(&args[1]),Path::new(&args[2])){Ok((t,r))=>println!("SQLITE_LOGICAL_PARITY_PASS tables={t} rows={r}"),Err(e)=>{eprintln!("SQLITE_PARITY_FAILED {e}");std::process::exit(1);}}}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn exact_typed_rows_and_read_only(){let root=std::env::temp_dir().join(format!("journal-parity-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&root).unwrap();
        let a=root.join("a.sqlite3");let b=root.join("b.sqlite3");
        for (p,rows) in [(&a,"(1,'x',NULL),(2,x'78',1.25),(2,x'78',1.25)"),(&b,"(2,x'78',1.25),(1,'x',NULL),(2,x'78',1.25)")]{let db=Connection::open(p).unwrap();db.execute_batch(&format!("CREATE TABLE ledger(a,b,c); INSERT INTO ledger VALUES {rows};")).unwrap();}
        let before=std::fs::read(&a).unwrap();assert_eq!(compare(&a,&b).unwrap(),(1,3));assert_eq!(std::fs::read(&a).unwrap(),before);assert!(compare(&a,&a).is_err());
        let db=Connection::open(&b).unwrap();db.execute("UPDATE ledger SET b='x' WHERE a=2",[]).unwrap();drop(db);assert!(compare(&a,&b).is_err());
        std::fs::remove_dir_all(root).unwrap();}
}
