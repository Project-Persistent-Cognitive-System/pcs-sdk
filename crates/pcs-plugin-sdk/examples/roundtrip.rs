//! Release-only, same-machine child-process SDK latency harness. No PCS model or database.
use pcs_plugin_ipc::{
    expires_ms,
    wire::{self, Body},
    Server,
};
use pcs_plugin_sdk::{ActionSession, Observation, Plugin, PluginContext, Result, Runtime};
use serde_json::{json, Value};
use std::{
    process::Stdio,
    sync::{Arc, Mutex, PoisonError},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tokio::{process::Command, sync::Barrier, task::JoinSet};

const WARM: usize = 300;
const SAMPLES: usize = 2000;
const REVOKES: usize = 100;

#[derive(Default)]
struct Probe {
    samples: Mutex<Vec<u64>>,
    stops: Mutex<Vec<[u64; 3]>>,
}
fn now() -> Result<u64> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)?
        .as_nanos()
        .try_into()?)
}

impl Plugin for Probe {
    async fn sense(&self, ctx: PluginContext) -> Result<()> {
        let mut samples = Vec::with_capacity(SAMPLES);
        for i in 0..(WARM + SAMPLES) {
            let o = Observation::text("x".repeat(256));
            let start = Instant::now();
            ctx.observer.observe(o).await?;
            if i >= WARM {
                samples.push(start.elapsed().as_nanos() as u64);
            }
        }
        *self.samples.lock().unwrap_or_else(PoisonError::into_inner) = samples;
        Ok(())
    }
    async fn execute(&self, session: ActionSession) -> Result<Value> {
        // Simulated local playback buffer, with no physical device or PCM over IPC.
        let mut buffered = vec![1u8; 3200];
        std::hint::black_box(&buffered);
        session.usage(1).await?;
        session.cancelled().await;
        let notification = now()?;
        if session.check() {
            return Err("grant still usable".into());
        }
        let stopped = now()?;
        buffered.fill(0);
        std::hint::black_box(&buffered);
        let drained = now()?;
        self.stops
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push([notification, stopped, drained]);
        Ok(Value::Null)
    }
    async fn stop(&self) -> Result<()> {
        let samples = self.samples.lock().unwrap_or_else(PoisonError::into_inner);
        let stops = self.stops.lock().unwrap_or_else(PoisonError::into_inner);
        println!("{}", serde_json::to_string(&(&*samples, &*stops))?);
        Ok(())
    }
}

struct Measurements {
    rtt: Vec<u64>,
    stops: Vec<[u64; 3]>,
    elapsed: f64,
    pressure: usize,
}

async fn client(index: usize, barrier: Arc<Barrier>) -> Result<Measurements> {
    let server = Server::bind(format!("bench-{}-{index}", std::process::id()))?;
    let mut cmd = Command::new(std::env::current_exe()?);
    #[cfg(windows)]
    cmd.creation_flags(0x08000000);
    let mut child = cmd
        .arg("worker")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .kill_on_drop(true)
        .spawn()?;
    server
        .bootstrap()
        .write(child.stdin.take().ok_or("stdin")?)
        .await?;
    let mut conn = server.accept().await?;
    conn.control.try_send(Body::Activate(wire::Activate {
        actions: vec!["run".into()],
        observe: true,
        settings_json: b"{}".as_slice().into(),
        ..Default::default()
    }))?;
    if !matches!(conn.control.recv().await?, Body::Activated(_)) {
        return Err("activation".into());
    }
    barrier.wait().await;
    conn.control.try_send(Body::Start(wire::Empty {}))?;
    let mut start = Instant::now();
    for i in 0..(WARM + SAMPLES) {
        let Body::Observe(o) = conn.data.recv().await? else {
            return Err("observe".into());
        };
        if i == WARM {
            start = Instant::now();
        }
        conn.data
            .send(Body::Reply(wire::Reply {
                id: o.id,
                ok: true,
                value_json: b"1".as_slice().into(),
                ..Default::default()
            }))
            .await?;
    }
    let elapsed = start.elapsed().as_secs_f64();
    barrier.wait().await;
    let mut sent = Vec::new();
    let mut pressure = 0;
    for i in 0..REVOKES * 2 {
        if i == REVOKES {
            barrier.wait().await;
        }
        let task = i.to_string();
        conn.data
            .send(Body::Execute(wire::Execute {
                task: task.clone(),
                action: "run".into(),
                continuous: true,
                revision: 1,
                args_json: b"{}".as_slice().into(),
                expires_ms: expires_ms(Duration::from_secs(10)),
                ..Default::default()
            }))
            .await?;
        if !matches!(conn.data.recv().await?, Body::Usage(_)) {
            return Err("missing execution".into());
        }
        if i >= REVOKES {
            // Fill the outbound lane. The writer must not block revocation.
            for version in 1..=48 {
                let frame = Body::Project(wire::Project {
                    task: task.clone(),
                    revision: 1,
                    context: Some(wire::ContextView {
                        version,
                        style: "b".repeat(16384),
                        ..Default::default()
                    }),
                });
                if let Err(e) = conn.data.try_send(frame) {
                    if e.kind() != std::io::ErrorKind::WouldBlock {
                        return Err(e.into());
                    }
                    pressure += 1;
                    break;
                }
            }
        }
        sent.push(now()?);
        conn.control
            .try_send(Body::Revoke(wire::Revoke { task: task.clone() }))?;
        if !matches!(conn.data.recv().await?,Body::Result(r) if !r.ok && r.task==task) {
            return Err("revoke".into());
        }
    }
    conn.control.try_send(Body::Stop(wire::Empty {}))?;
    let output = child.wait_with_output().await?;
    if !output.status.success() {
        return Err("failed worker".into());
    }
    let (rtt, mut stops): (Vec<u64>, Vec<[u64; 3]>) = serde_json::from_slice(&output.stdout)?;
    if stops.len() != sent.len() || rtt.len() != SAMPLES {
        return Err("lost samples".into());
    }
    for (at, points) in sent.into_iter().zip(&mut stops) {
        for point in points {
            *point = point.checked_sub(at).ok_or("system clock regression")?;
        }
    }
    Ok(Measurements {
        rtt,
        stops,
        elapsed,
        pressure,
    })
}

fn stats(mut v: Vec<u64>) -> Value {
    v.sort_unstable();
    let q = |percent: usize| v[(v.len() * percent).div_ceil(100) - 1] as f64 / 1000.;
    json!({"samples":v.len(),"p50":q(50),"p95":q(95),"p99":q(99),"max":q(100)})
}

async fn run(n: usize) -> Result<()> {
    let barrier = Arc::new(Barrier::new(n));
    let mut jobs = JoinSet::new();
    for i in 0..n {
        jobs.spawn(client(i, barrier.clone()));
    }
    let mut rtt = Vec::new();
    let mut normal = Vec::new();
    let mut loaded = Vec::new();
    let mut pressure = 0;
    let mut elapsed = 0f64;
    while let Some(job) = jobs.join_next().await {
        let item = job??;
        elapsed = elapsed.max(item.elapsed);
        rtt.extend(item.rtt);
        normal.extend_from_slice(&item.stops[..REVOKES]);
        loaded.extend_from_slice(&item.stops[REVOKES..]);
        pressure += item.pressure;
    }
    let summarize = |v: Vec<[u64; 3]>| {
        (0..3)
            .map(|i| stats(v.iter().map(|a| a[i]).collect()))
            .collect::<Vec<_>>()
    };
    println!(
        "{}",
        json!({"instances":n,"payload_bytes":256,"unit":"us","failed":0,"pressure_hits":pressure,
        "rtt_per_s":rtt.len() as f64/elapsed,"rtt":stats(rtt),"normal":summarize(normal),"loaded":summarize(loaded)})
    );
    Ok(())
}

fn main() -> Result<()> {
    let arg = std::env::args().nth(1).ok_or("expected 1, 8 or 32")?;
    if arg == "worker" {
        tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()?
            .block_on(Runtime::run(Probe::default()))
    } else {
        let n = arg.parse()?;
        if !matches!(n, 1 | 8 | 32) {
            return Err("unsupported instance count".into());
        }
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(n.min(8))
            .enable_all()
            .build()?
            .block_on(async { tokio::time::timeout(Duration::from_secs(120), run(n)).await? })
    }
}
