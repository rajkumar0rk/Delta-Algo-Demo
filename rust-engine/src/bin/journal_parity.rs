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
    open_read(p)
}
fn open_read(p:&Path)->R<Connection>{
    if !p.is_file(){return Err("database_missing".into());}
    let c=err(Connection::open_with_flags(p,OpenFlags::SQLITE_OPEN_READ_ONLY))?;
    err(c.busy_timeout(Duration::from_secs(3)))?;
    err(c.execute_batch("PRAGMA query_only=ON; BEGIN"))?;
    integrity(&c)?;Ok(c)
}
fn integrity(c:&Connection)->R<()>{
    let mut s=err(c.prepare("PRAGMA integrity_check"))?;let mut rows=err(s.query([]))?;
    let first=err(rows.next())?.ok_or("integrity_missing")?;
    if err(first.get::<_,String>(0))?!="ok"||err(rows.next())?.is_some(){return Err("database_integrity_failed".into());}
    Ok(())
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
    let a=open(a)?;let b=open(b)?;compare_connections(&a,&b)
}
fn compare_connections(a:&Connection,b:&Connection)->R<(usize,usize)>{let sa=schema(a)?;let sb=schema(b)?;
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
// Pin a read transaction, copy it with the SQLite backup API, and compare
// against that exact snapshot. No database bytes or paths are exported.
fn snapshot_to(p:&Path,output:Option<&Path>)->R<(usize,usize)>{
    let src=open_read(p)?;
    let pages:u64=err(src.query_row("PRAGMA page_count",[],|r|r.get(0)))?;
    let size:u64=err(src.query_row("PRAGMA page_size",[],|r|r.get(0)))?;
    if pages.saturating_mul(size)>128*1024*1024{return Err("snapshot_size_limit".into());}
    let mut dst=match output{Some(path)=>{use std::os::unix::fs::OpenOptionsExt;std::fs::OpenOptions::new().create_new(true).write(true).mode(0o600).open(path).map_err(|_|"snapshot_destination_exists_or_unavailable")?;err(Connection::open(path))?},None=>err(Connection::open_in_memory())?};
    {
        let copy=err(rusqlite::backup::Backup::new(&src,&mut dst))?;
        let start=std::time::Instant::now();
        loop{if start.elapsed()>Duration::from_secs(10){return Err("snapshot_timeout".into());}
            match err(copy.step(128))?{
                rusqlite::backup::StepResult::Done=>break,
                rusqlite::backup::StepResult::More=>{},
                _=>std::thread::sleep(Duration::from_millis(20)),
            }
        }
    }
    integrity(&dst)?;compare_connections(&src,&dst)
}
fn snapshot(p:&Path)->R<(usize,usize)>{snapshot_to(p,None)}
fn inventory(root:&Path,depth:usize,paths:&mut Vec<std::path::PathBuf>)->R<()>{
    if depth>16{return Err("inventory_depth_limit".into());}
    for e in std::fs::read_dir(root).map_err(|_|"inventory_read")?{
        let e=e.map_err(|_|"inventory_read")?;let ty=e.file_type().map_err(|_|"inventory_read")?;
        let p=e.path();
        if ty.is_symlink(){if p.extension().is_some_and(|e|matches!(e.to_str(),Some("db"|"sqlite"|"sqlite3"))){return Err("symlink_database_denied".into());}continue;}
        if ty.is_dir(){inventory(&p,depth+1,paths)?;}
        else if ty.is_file()&&p.extension().is_some_and(|e|matches!(e.to_str(),Some("db"|"sqlite"|"sqlite3"))){if paths.len()>=512{return Err("inventory_limit".into());}paths.push(p);}
    }Ok(())
}
fn audit(root:&Path)->R<()>{
    let mut paths=Vec::new();inventory(root,0,&mut paths)?;paths.sort();
    if paths.is_empty(){return Err("no_databases".into());}
    let(mut tables,mut rows,mut failed)=(0,0,0);
    for (i,p) in paths.iter().enumerate(){match snapshot(p){Ok((t,r))=>{tables+=t;rows+=r;},Err(e)=>{failed+=1;eprintln!("SNAPSHOT_FAILED index={} category={e}",i+1);}}}
    println!("SQLITE_SNAPSHOT_AUDIT databases={} passed={} failed={failed} tables={tables} rows={rows} scope=source_to_consistent_memory_copy",paths.len(),paths.len()-failed);
    if failed!=0{return Err("snapshot_audit_incomplete".into());}Ok(())
}
fn options_flat(p:&Path,asset:&str)->R<()>{
    if !matches!(asset,"BTC"|"ETH"){return Err("asset".into());}
    let c=open_read(p)?;
    let get=|k:&str|->R<serde_json::Value>{let mut s=err(c.prepare("SELECT value FROM kv WHERE key=?"))?;let mut r=err(s.query([k]))?;let Some(row)=err(r.next())? else{return Ok(serde_json::Value::Null);};let v:String=err(row.get(0))?;serde_json::from_str(&v).map_err(|_|"options_state_json".into())};
    if get("lane_identity")?!=serde_json::json!({"asset":asset,"market":"options","mode":"demo","execution":"options_paper"})||get("options_timeframe")?!="1h"||get("paper_wallet")?.as_f64().is_none(){return Err("options_identity".into());}
    for k in ["paper_position","paper_exit_pending","pending","exit_pending"]{let v=get(k)?;if !v.is_null()&&v!=false{return Err("options_not_flat".into());}}
    println!("OPTIONS_JOURNAL_FLAT_VERIFIED");Ok(())
}
fn epoch()->R<u64>{std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|v|v.as_secs()).map_err(|_|"clock".into())}
fn options_health(p:&Path,asset:&str,started:u64)->R<()>{
    let c=open_read(p)?;
    let get=|k:&str|->R<serde_json::Value>{let v:String=err(c.query_row("SELECT value FROM kv WHERE key=?",[k],|r|r.get(0)))?;serde_json::from_str(&v).map_err(|_|"options_state_json".into())};
    let h=get("heartbeat")?;
    let now=epoch()? as f64;
    if h["runtime"]!="rust"||h["asset"]!=asset||h["market"]!="options"||h["mode"]!="demo"||h["paper"]!=true||h["trading_enabled"]!=false||h["options_timeframe"]!="1h"||h["market_data_status"]!="healthy"||!h["now"].as_f64().is_some_and(|t|t>=started as f64&&t<=now+1.&&now-t<=30.){return Err("options_heartbeat_unverified".into());}
    println!("OPTIONS_HEALTH_PASS");Ok(())
}
fn collector_health(p:&Path,pid:u64,started:u64)->R<()>{
    let f=std::fs::File::open(p).map_err(|_|"collector_status_read")?;
    if f.metadata().map_err(|_|"collector_status_read")?.len()>1024*1024{return Err("collector_status_size".into());}
    let h:serde_json::Value=serde_json::from_reader(f).map_err(|_|"collector_status_json")?;
    let t=h["timestamp_ns"].as_u64().ok_or("collector_timestamp")?/1_000_000_000;
    let n=epoch()?;
    if h["pid"].as_u64()!=Some(pid)||t<started||t>n||n-t>45||h["dual_delta"]!=true||h["eth_enabled"]!=true||h["live_only"]!=true{return Err("collector_identity_or_heartbeat".into());}
    for key in ["coverage","eth_coverage"]{let d=&h[key];let lane=d["selected"].as_str().ok_or("collector_coverage_unverified")?;if d["lanes"][lane]["fresh"]!=true||d["lanes"][lane]["connected"]!=true{return Err("collector_coverage_unverified".into());}}
    println!("COLLECTOR_HEALTH_PASS");Ok(())
}
fn ledger_flat(p:&Path)->R<()>{
    let c=open_read(p)?;let mut s=err(c.prepare("SELECT state FROM lanes"))?;let mut rows=err(s.query([]))?;let mut count=0;
    while let Some(r)=err(rows.next())?{let raw:String=err(r.get(0))?;let v:serde_json::Value=serde_json::from_str(&raw).map_err(|_|"ledger_state_json")?;if v.get("position").is_none()||!v["position"].is_null(){return Err("ledger_position_not_flat".into());}count+=1;}
    if count!=8{return Err("ledger_lane_count".into());}println!("LEDGER_FLAT_VERIFIED");Ok(())
}
fn main(){let args:Vec<_>=std::env::args_os().skip(1).collect();
    let result=match args.first().and_then(|x|x.to_str()){
        Some("--offline-copies") if args.len()==3=>compare(Path::new(&args[1]),Path::new(&args[2])).map(|(t,r)|println!("SQLITE_LOGICAL_PARITY_PASS tables={t} rows={r}")),
        Some("--snapshot-audit") if args.len()==2=>audit(Path::new(&args[1])),
        Some("--copy-snapshot") if args.len()==3=>snapshot_to(Path::new(&args[1]),Some(Path::new(&args[2]))).map(|(t,r)|println!("SQLITE_SCRATCH_COPY_PASS tables={t} rows={r}")),
        Some("--ledger-flat") if args.len()==2=>ledger_flat(Path::new(&args[1])),
        Some("--options-flat") if args.len()==3=>options_flat(Path::new(&args[1]),args[2].to_str().unwrap_or("")),
        Some("--options-health") if args.len()==4=>args[3].to_str().unwrap_or("").parse().map_err(|_|"invalid_start".to_owned()).and_then(|t|options_health(Path::new(&args[1]),args[2].to_str().unwrap_or(""),t)),
        Some("--collector-health") if args.len()==4=>args[2].to_str().unwrap_or("").parse::<u64>().map_err(|_|"invalid_pid".to_owned()).and_then(|pid|args[3].to_str().unwrap_or("").parse().map_err(|_|"invalid_start".to_owned()).and_then(|t|collector_health(Path::new(&args[1]),pid,t))),
        _=>{eprintln!("usage: journal_parity --offline-copies A B | --snapshot-audit ROOT | --options-flat DB ASSET");std::process::exit(2);}
    };
    if let Err(e)=result{eprintln!("SQLITE_PARITY_FAILED {e}");std::process::exit(1);}
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn exact_typed_rows_and_read_only(){let root=std::env::temp_dir().join(format!("journal-parity-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&root).unwrap();
        let a=root.join("a.sqlite3");let b=root.join("b.sqlite3");
        for (p,rows) in [(&a,"(1,'x',NULL),(2,x'78',1.25),(2,x'78',1.25)"),(&b,"(2,x'78',1.25),(1,'x',NULL),(2,x'78',1.25)")]{let db=Connection::open(p).unwrap();db.execute_batch(&format!("CREATE TABLE ledger(a,b,c); INSERT INTO ledger VALUES {rows};")).unwrap();}
        assert_eq!(snapshot(&a).unwrap(),(1,3));let copy=root.join("copy.sqlite3");assert_eq!(snapshot_to(&a,Some(&copy)).unwrap(),(1,3));assert_eq!(compare(&a,&copy).unwrap(),(1,3));assert!(snapshot_to(&a,Some(&copy)).is_err());let before=std::fs::read(&a).unwrap();assert_eq!(compare(&a,&b).unwrap(),(1,3));assert_eq!(std::fs::read(&a).unwrap(),before);assert!(compare(&a,&a).is_err());
        let db=Connection::open(&b).unwrap();db.execute("UPDATE ledger SET b='x' WHERE a=2",[]).unwrap();drop(db);assert!(compare(&a,&b).is_err());
        std::fs::remove_dir_all(root).unwrap();}
}
