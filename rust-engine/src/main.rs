use delta_rust_engine::{lead_lag,r19,r6,Action,Asset,Quote,Sample,Oi};
use std::{hint::black_box,io::{self,BufRead},time::Instant};
fn quote(v:&[f64])->Quote{Quote{at:v[0],observed:v[1],bid:v[2],ask:v[3],bid_size:v[4],ask_size:v[5]}}
fn main(){
    match std::env::args().nth(1).as_deref(){
        Some("native-options-paper")=>{
            let mut a=std::env::args().skip(2);let dir=std::path::PathBuf::from(a.next().expect("existing journal directory"));let asset=a.next().expect("BTC or ETH");let timeframe=a.next().expect("1h or 15m");
            if a.next().as_deref()!=Some("--paper-only"){eprintln!("explicit paper-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::native_options::run(&dir,&asset,&timeframe){eprintln!("NATIVE_OPTIONS_FAILED {e}");std::process::exit(1);}
        },
        Some("native-dashboard")=>{
            let mut a=std::env::args().skip(2);
            let root=std::path::PathBuf::from(a.next().expect("root"));
            let ui=std::path::PathBuf::from(a.next().expect("UI root"));
            let port:u16=a.next().expect("port").parse().expect("port");
            if a.next().as_deref()!=Some("--read-only"){eprintln!("explicit read-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::native_dashboard::run(&root,&ui,port){eprintln!("NATIVE_DASHBOARD_FAILED {e}");std::process::exit(1);}
        },
        Some("native-execution-ledger")=>{
            let mut a=std::env::args().skip(2);
            let source=std::path::PathBuf::from(a.next().expect("source root"));
            let ledger=std::path::PathBuf::from(a.next().expect("ledger db"));
            let port:u16=a.next().expect("port").parse().expect("port");
            let positions:usize=a.next().expect("max positions").parse().expect("max positions");
            let margin:f64=a.next().expect("max margin").parse().expect("max margin");
            if a.next().as_deref()!=Some("--paper-only"){eprintln!("paper-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::lead_paper_runtime::run_execution_ledger(&source,&ledger,port,positions,margin){eprintln!("NATIVE_EXECUTION_LEDGER_FAILED {e}");std::process::exit(1);}
        },
        Some("native-observer")=>{
            let mut a=std::env::args().skip(2);let port:u16=a.next().expect("port").parse().expect("port number");
            if a.next().as_deref()!=Some("--read-only"){eprintln!("explicit read-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::native_observer::run(port){eprintln!("NATIVE_OBSERVER_FAILED {e}");std::process::exit(1);}
        },
        Some("native-public-hub")=>{
            let mut a=std::env::args().skip(2);
            let port:u16=a.next().expect("port").parse().expect("port number");
            let role=a.next().expect("primary or resilient");
            if a.next().as_deref()!=Some("--public-only"){eprintln!("explicit public only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::native_public_hub::run(port,&role){eprintln!("NATIVE_PUBLIC_HUB_FAILED {e}");std::process::exit(1);}
        },
        Some("native-l2-relay")=>{
            let mut a=std::env::args().skip(2);
            let port:u16=a.next().expect("port").parse().expect("port number");
            if a.next().as_deref()!=Some("--public-only"){eprintln!("explicit public only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::native_l2_relay::run(port){eprintln!("NATIVE_L2_RELAY_FAILED {e}");std::process::exit(1);}
        },
        Some("xaut-closed-audit")=>{
            let root=std::path::PathBuf::from(std::env::args().nth(2).expect("root"));
            if let Err(e)=delta_rust_engine::xaut_runtime::closed_trade_audit(&root){eprintln!("XAUT_CLOSED_AUDIT_FAILED {e}");std::process::exit(1);}
        },
        Some("xaut-shadow")|Some("xaut-demo")=>{
            let mut a=std::env::args().skip(1);let mode=a.next().unwrap();let root=std::path::PathBuf::from(a.next().expect("root"));
            let result=if mode=="xaut-shadow"{delta_rust_engine::xaut_runtime::shadow(&root)}else{
                if a.next().as_deref()!=Some("--enable-demo-orders"){eprintln!("explicit demo flag required");std::process::exit(2);}
                delta_rust_engine::xaut_runtime::run(&root)
            };
            if let Err(e)=result{eprintln!("XAUT_RUNTIME_FAILURE {e}");std::process::exit(1);}
        },
        Some("lead-demo-run")=>{
            let mut a=std::env::args().skip(2);let root=std::path::PathBuf::from(a.next().expect("application root"));
            if a.next().as_deref()!=Some("--enable-demo-orders"){eprintln!("explicit Demo-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::lead_lag_native::run(&root){eprintln!("LEAD_NATIVE_RUNTIME_FAILED {e}");std::process::exit(1);}
        },
        Some("lead-shadow-fill-audit")=>{
            let mut a=std::env::args().skip(2);let root=std::path::PathBuf::from(a.next().expect("root"));let out=std::path::PathBuf::from(a.next().expect("scratch"));
            if a.next().as_deref()!=Some("--read-only-exchange")||a.next().is_some(){std::process::exit(2);}
            if let Err(e)=delta_rust_engine::lead_lag_native::shadow_fill_audit(&root,&out){eprintln!("LEAD_SHADOW_AUDIT_FAILED {e}");std::process::exit(1);}
        },
        Some("lead-publish-fill-audit")=>{
            let mut a=std::env::args().skip(2);let root=std::path::PathBuf::from(a.next().expect("root"));
            if a.next().as_deref()!=Some("--read-only-exchange"){eprintln!("explicit read-only audit flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::lead_lag_native::publish_fill_audit(&root){eprintln!("LEAD_AUDIT_FAILED {e}");std::process::exit(1);}
        },
        Some("lead-native-fill-audit")=>{
            let root=std::path::PathBuf::from(std::env::args().nth(2).expect("root"));
            if let Err(e)=delta_rust_engine::lead_lag_native::native_fill_audit(&root){eprintln!("NATIVE_FILL_AUDIT_FAILED {e}");std::process::exit(1);}
        },
        Some("lead-native-shadow")=>{
            let root=std::path::PathBuf::from(std::env::args().nth(2).expect("root"));
            if let Err(e)=delta_rust_engine::lead_lag_native::shadow(&root){eprintln!("LEAD_NATIVE_SHADOW_FAILED {e}");std::process::exit(1);}
        },
        Some("eth-paper-run")=>{
            let mut a=std::env::args().skip(2);let root=std::path::PathBuf::from(a.next().expect("application root"));
            if a.next().as_deref()!=Some("--enable-paper-only"){eprintln!("explicit paper-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::eth_runtime::run(&root){eprintln!("ETH_PAPER_RUNTIME_FAILED {e}");std::process::exit(1);}
        },
        Some("lead-paper-run")=>{
            let mut a=std::env::args().skip(2);let asset=a.next().expect("BTC or ETH");let dir=std::path::PathBuf::from(a.next().expect("state directory"));
            let root=std::path::PathBuf::from(a.next().expect("application root"));
            if a.next().as_deref()!=Some("--enable-paper-only"){eprintln!("explicit paper-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::lead_paper_runtime::run(&dir,&root,&asset){eprintln!("LEAD_PAPER_RUNTIME_FAILED {e}");std::process::exit(1);}
        },
        Some("oi-paper-run")=>{
            let mut a=std::env::args().skip(2);let asset=a.next().expect("BTC or XAUT");let root=std::path::PathBuf::from(a.next().expect("root"));
            if a.next().as_deref()!=Some("--enable-paper-only"){eprintln!("explicit paper-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::oi_runtime::run(&root,&asset){eprintln!("OI_PAPER_RUNTIME_FAILED {e}");std::process::exit(1);}
        },
        Some("xaut-paper-run")=>{
            let mut a=std::env::args().skip(2);let root=std::path::PathBuf::from(a.next().expect("root"));
            if a.next().as_deref()!=Some("--enable-paper-only"){eprintln!("explicit paper-only flag required");std::process::exit(2);}
            if let Err(e)=delta_rust_engine::paper_runtime::run(&root){eprintln!("XAUT_PAPER_RUNTIME_FAILED {e}");std::process::exit(1);}
        },
        Some("xaut-paper-shadow")=>{
            let mut a=std::env::args().skip(2);let root=std::path::PathBuf::from(a.next().expect("root"));
            let seconds:u64=a.next().expect("seconds").parse().expect("number");
            if let Err(e)=delta_rust_engine::paper_runtime::shadow(&root,seconds){eprintln!("XAUT_PAPER_SHADOW_FAILED {e}");std::process::exit(1);}
        },
        Some("production-ws-shadow-capture")=>{
            let mut a=std::env::args().skip(2);let seconds:u64=a.next().expect("seconds").parse().expect("number");
            let trace=std::path::PathBuf::from(a.next().expect("fresh scratch trace path"));
            if let Err(e)=delta_rust_engine::production_ws::shadow_capture(seconds,Some(&trace)){eprintln!("PRODUCTION_WS_SHADOW_FAILED {e}");std::process::exit(1);}
        },
        Some("production-ws-shadow")=>{
            let seconds:u64=std::env::args().nth(2).expect("seconds").parse().expect("number");
            if let Err(e)=delta_rust_engine::production_ws::shadow(seconds){eprintln!("PRODUCTION_WS_SHADOW_FAILED {e}");std::process::exit(1);}
        },
        Some("demo-ws-shadow")=>{
            let mut a=std::env::args().skip(2);let root=std::path::PathBuf::from(a.next().expect("root"));
            let seconds:u64=a.next().expect("seconds").parse().expect("number");
            if let Err(e)=delta_rust_engine::demo_ws::shadow(&root,seconds){eprintln!("DEMO_WS_SHADOW_FAILED {e}");std::process::exit(1);}
        },
        Some("demo-read-preflight")=>{
            let mut a=std::env::args().skip(2);
            let root=std::path::PathBuf::from(a.next().expect("root directory"));
            match delta_rust_engine::demo_read::preflight(&root){Ok(())=>{},Err(e)=>{eprintln!("DEMO_READ_PREFLIGHT_FAILED {e}");std::process::exit(1);}}
        },
        Some("relay-shadow")=>{
            let mut a=std::env::args().skip(2);
            let asset=a.next().expect("BTCUSD or ETHUSD");
            let seconds:u64=a.next().expect("seconds").parse().expect("number");
            match delta_rust_engine::relay::observe(&asset,seconds){Ok(())=>{},Err(e)=>{eprintln!("SHADOW_RELAY_FAILURE {e}");std::process::exit(1);}}
        },
        Some("eth-paper-parity")=>{
            for line in io::stdin().lock().lines(){
                let value:serde_json::Value=serde_json::from_str(&line.expect("stdin")).expect("fixture");
                match delta_rust_engine::eth_paper::fixture(&value){Ok(v)=>println!("{v}"),Err(e)=>{eprintln!("ETH_PAPER_FIXTURE {e}");std::process::exit(1);}}
            }
        },
        Some("lead-paper-parity")=>{
            for line in io::stdin().lock().lines(){
                let value:serde_json::Value=serde_json::from_str(&line.expect("stdin")).expect("fixture");
                match delta_rust_engine::lead_lag_paper::fixture(&value){Ok(v)=>println!("{v}"),Err(e)=>{eprintln!("LEAD_PAPER_FIXTURE {e}");std::process::exit(1);}}
            }
        },
        Some("oi-paper-parity")=>{
            for line in io::stdin().lock().lines(){
                let value:serde_json::Value=serde_json::from_str(&line.expect("stdin")).expect("fixture");
                match delta_rust_engine::oi_paper::fixture(&value){Ok(v)=>println!("{v}"),Err(e)=>{eprintln!("OI_PAPER_FIXTURE {e}");std::process::exit(1);}}
            }
        },
        Some("r19-paper-parity")=>{
            for line in io::stdin().lock().lines(){
                let value:serde_json::Value=serde_json::from_str(&line.expect("stdin")).expect("fixture");
                match delta_rust_engine::r19_paper::fixture(&value){Ok(v)=>println!("{v}"),Err(e)=>{eprintln!("R19_PAPER_FIXTURE {e}");std::process::exit(1);}}
            }
        },
        Some("runtime-contract-parity")=>{
            for line in io::stdin().lock().lines(){
                let v:serde_json::Value=serde_json::from_str(&line.expect("stdin")).expect("fixture");
                let out=match v["kind"].as_str(){
                    Some("auth")=>delta_rust_engine::demo_read::auth_fixture(&v),
                    Some("sign")=>serde_json::json!(delta_rust_engine::signing::signature(v["secret"].as_str().expect("secret").as_bytes(),v["method"].as_str().expect("method"),v["timestamp"].as_u64().expect("timestamp"),v["path"].as_str().expect("path"),v["query"].as_str().expect("query"),v["body"].as_str().expect("body"))),
                    Some("pair")=>delta_rust_engine::lead_recovery::fixture(&v),
                    Some("fill")=>delta_rust_engine::lead_reconcile::audit_fixture(&v["fill"]),
                    _=>serde_json::Value::Null
                };println!("{out}");
            }
        },
        Some("execution-parity")=>{
            for line in io::stdin().lock().lines(){
                let value:serde_json::Value=serde_json::from_str(&line.expect("stdin")).expect("fixture");
                println!("{}",delta_rust_engine::lead_lag_execution::fixture(&value));
            }
        },
        Some("parity")=>{
            for line in io::stdin().lock().lines(){
                let line=line.expect("stdin");
                let mut fields=line.split_whitespace();
                let kind=fields.next().expect("kind");
                let v:Vec<f64>=fields.map(|x|x.parse().expect("number")).collect();
                match kind{
                    "BTC"|"ETH"=>println!("{}",lead_lag(if kind=="BTC"{Asset::Btc}else{Asset::Eth},v[0] as i8,quote(&v[2..8]),quote(&v[8..14]),v[1]).name()),
                    "R19"=>{
                        let rows:Vec<_>=v[2..].chunks_exact(3).map(|r|Sample{at:r[0] as u64,mid:r[1],signed:r[2]}).collect();
                        let f=r19(&rows,v[0],v[1]);println!("{} {}",u8::from(f.ready),f.side);
                    },
                    "R6"=>{
                        let n=v[1] as usize;let end=2+3*n;
                        let rows:Vec<_>=v[2..end].chunks_exact(3).map(|r|Sample{at:r[0] as u64,mid:r[1],signed:r[2]}).collect();
                        let oi:Vec<_>=v[end..].chunks_exact(2).map(|r|Oi{at:r[0] as u64,value:r[1]}).collect();
                        println!("{}",r6(&rows,&oi,v[0] as u64));
                    },
                    _=>panic!("unknown fixture")
                }
            }
        },
        Some("depth-bench")=>println!("{}",delta_rust_engine::book::Book::benchmark_depth()),
        Some("bench")=>{
            let q=Quote{at:99.,observed:99.1,bid:80000.,ask:80001.,bid_size:5.,ask_size:5.};
            let b=Quote{bid:80101.,ask:80102.,..q};
            let n=2_000_000;
            let start=Instant::now();let mut count=0;
            for _ in 0..n {count+=u64::from(black_box(lead_lag(Asset::Btc,0,black_box(b),black_box(q),black_box(100.)))==Action::OpenLong);}
            println!("lead_lag_mean_ns={:.2} iterations={} checksum={}",start.elapsed().as_nanos() as f64/n as f64,n,count);
            let mut rows=[Sample::default();261];
            for (i,r) in rows.iter_mut().enumerate(){*r=Sample{at:(i as u64+1)*15_000_000_000,mid:100.+i as f64*0.001,signed:if i%2==0{10.}else{-1.}};}
            let n=100_000;let start=Instant::now();let mut ready=0;
            for _ in 0..n{ready+=u64::from(black_box(r19(black_box(&rows),100.25,100.26)).ready);}
            println!("r19_mean_ns={:.2} iterations={} checksum={}",start.elapsed().as_nanos() as f64/n as f64,n,ready);
            println!("SCOPE=in-memory kernels only; excludes feeds, signing, persistence, networking and exchange fills");
        },
        _=>{eprintln!("Shadow-only engine. Commands: parity | bench | relay-shadow BTCUSD|ETHUSD seconds | demo-read-preflight ROOT");std::process::exit(2);}
    }
}
