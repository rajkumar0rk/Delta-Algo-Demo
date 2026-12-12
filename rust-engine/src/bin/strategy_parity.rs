//! Replay frozen reference fixtures without importing or executing Python.
#![forbid(unsafe_code)]
use serde_json::Value;
use sha2::{Digest,Sha256};
use std::{fs,io::Write,path::Path,process::{Command,Stdio}};
type R<T>=Result<T,String>;
const MODES:[(&str,usize);7]=[("parity",3100),("execution-parity",5200),("r19-paper-parity",13),("oi-paper-parity",60),("lead-paper-parity",32),("eth-paper-parity",112),("runtime-contract-parity",1090)];
fn equal(a:&Value,b:&Value,rel:f64,abs:f64)->bool{
    match (a,b){
        (Value::Number(a),Value::Number(b))=>{if rel==0.&&abs==0.{if let (Some(a),Some(b))=(a.as_i64(),b.as_i64()){return a==b;}if let (Some(a),Some(b))=(a.as_u64(),b.as_u64()){return a==b;}}match(a.as_f64(),b.as_f64()){(Some(a),Some(b))=>(a-b).abs()<=abs.max(rel*a.abs().max(b.abs())),_=>false}},
        (Value::Array(a),Value::Array(b))=>a.len()==b.len()&&a.iter().zip(b).all(|(a,b)|equal(a,b,rel,abs)),
        (Value::Object(a),Value::Object(b))=>a.len()==b.len()&&a.iter().all(|(k,a)|b.get(k).is_some_and(|b|equal(a,b,rel,abs))),
        _=>a==b
    }
}
fn run(binary:&Path,root:&Path)->R<usize>{
    let m:Value=serde_json::from_slice(&fs::read(root.join("manifest.json")).map_err(|_|"manifest_read")?).map_err(|_|"manifest_parse")?;
    if m.as_object().map(|v|v.len())!=Some(MODES.len()){return Err("manifest_modes".into());}
    let mut total=0;
    for (mode,min) in MODES{
        let p=root.join(format!("{mode}.jsonl"));
        if fs::metadata(&p).map_err(|_|"fixture_metadata")?.len()>256*1024*1024{return Err("fixture_size".into());}
        let bytes=fs::read(p).map_err(|_|"fixture_read")?;
        if m[mode]["sha256"]!=format!("{:x}",Sha256::digest(&bytes)){return Err(format!("{mode}:fixture_checksum"));}
        let lines=std::str::from_utf8(&bytes).map_err(|_|"fixture_utf8")?;
        let mut expected=Vec::new();let mut input=Vec::new();
        for line in lines.lines(){
            let v:Value=serde_json::from_str(line).map_err(|_|"fixture_parse")?;
            if !v.is_object()||v.get("input").is_none()||v.get("expected").is_none(){return Err("fixture_shape".into());}
            if mode=="parity"{input.extend_from_slice(v["input"].as_str().ok_or("fixture_input")?.as_bytes());}else{serde_json::to_writer(&mut input,&v["input"]).map_err(|_|"fixture_input")?;}
            input.push(b'\n');expected.push(v["expected"].clone());
        }
        if expected.len()!=min||m[mode]["cases"].as_u64()!=Some(expected.len() as u64){return Err(format!("{mode}:fixture_count"));}
        let mut child=Command::new(binary).arg(mode).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().map_err(|_|"engine_spawn")?;
        let mut stdin=child.stdin.take().ok_or("engine_stdin")?;
        let writer=std::thread::spawn(move||stdin.write_all(&input));
        let result=child.wait_with_output().map_err(|_|"engine_wait")?;
        writer.join().map_err(|_|"engine_input")?.map_err(|_|"engine_input")?;
        if !result.status.success(){return Err(format!("{mode}:engine_failed"));}
        let stdout=std::str::from_utf8(&result.stdout).map_err(|_|"engine_utf8")?;
        let got:Vec<_>=stdout.lines().collect();
        if got.len()!=expected.len(){return Err(format!("{mode}:output_count"));}
        let(rel,abs)=match mode{"parity"|"runtime-contract-parity"=>(0.,0.),"execution-parity"=>(0.,1e-8),"lead-paper-parity"|"eth-paper-parity"=>(1e-10,1e-8),_=>(1e-12,1e-8)};
        for (i,(a,b)) in got.iter().zip(&expected).enumerate(){
            let ok=if mode=="parity"{b.as_str()==Some(*a)}else{let v:Value=serde_json::from_str(a).map_err(|_|"engine_json")?;equal(&v,b,rel,abs)};
            if !ok{return Err(format!("{mode}:mismatch_at_case_{i}"));}
        }
        total+=expected.len();println!("NATIVE_REFERENCE_PARITY_PASS mode={mode} cases={}",expected.len());
    }Ok(total)
}
fn main(){let args:Vec<_>=std::env::args_os().skip(1).collect();if args.len()!=2{eprintln!("usage: strategy_parity ENGINE FIXTURE_DIR");std::process::exit(2);}
    match run(Path::new(&args[0]),Path::new(&args[1])){Ok(n)=>println!("NATIVE_REFERENCE_PARITY_COMPLETE cases={n}"),Err(e)=>{eprintln!("NATIVE_REFERENCE_PARITY_FAILED {e}");std::process::exit(1);}}}
#[cfg(test)]mod tests{use super::*;use serde_json::json;
#[test]fn rejects_missing_fields_and_truncated_arrays(){assert!(!equal(&json!([1]),&json!([1,2]),1e-12,1e-8));assert!(!equal(&json!({"a":1}),&json!({"b":1}),1e-12,1e-8));assert!(equal(&json!(1.000000001),&json!(1),1e-12,1e-8));assert!(!equal(&json!(1.01),&json!(1),1e-12,1e-8));}
}
