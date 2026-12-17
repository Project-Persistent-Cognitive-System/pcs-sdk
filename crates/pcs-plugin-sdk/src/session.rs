use crate::{ContextView, Evidence, Observation, Phase, PluginContext, Result};
use pcs_plugin_ipc::{
    expires_ms,
    wire::{self, Body},
    Sender,
};
use serde_json::Value;
use std::{
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Arc, Mutex,
    },
    time::Duration,
};
use tokio::{
    sync::{mpsc, oneshot, watch},
    time::Instant,
};
use tokio_util::sync::CancellationToken;

pub struct Effect {
    pub start: u64,
    pub end: u64,
    pub evidence: Evidence,
    pub text: String,
    pub estimated: bool,
}

struct Authority {
    start: Instant,
    valid_until: AtomicU64,
    revision: AtomicU64,
    running: AtomicBool,
    cancelled: CancellationToken,
}

impl Authority {
    fn valid(&self) -> bool {
        self.start.elapsed().as_nanos() < u128::from(self.valid_until.load(Ordering::Acquire))
            && !self.cancelled.is_cancelled()
    }
    fn check(&self) -> bool {
        self.running.load(Ordering::Acquire) && self.valid()
    }
    fn cancel(&self) {
        self.running.store(false, Ordering::Release);
        self.cancelled.cancel();
    }
}

#[derive(Default)]
struct Prefix {
    seq: u64,
    generated: u64,
    executed: u64,
    committed: u64,
    limited: bool,
    closed: bool,
}

#[derive(Clone)]
pub struct EffectReporter {
    task: String,
    authority: Arc<Authority>,
    data: Sender,
    prefix: Arc<Mutex<Prefix>>,
}

impl EffectReporter {
    /// Two independent, contiguous watermarks. Neither evidence grade is
    /// converted into a trusted delivery or a claim that a goal was achieved.
    pub async fn report(&self, effect: Effect) -> Result<()> {
        let mut progress = self.prefix.lock().map_err(|_| "effect state")?;
        let seq = progress
            .seq
            .checked_add(1)
            .ok_or("effect sequence exhausted")?;
        let restricted = progress.limited || !self.authority.valid() || self.data.is_closed();
        if progress.closed
            || restricted && effect.end > progress.committed
            || effect.text.len() > 4096
            || effect.start >= effect.end
        {
            return Err("invalid effect".into());
        }
        let head = match effect.evidence {
            Evidence::Generated => &mut progress.generated,
            Evidence::Executed => &mut progress.executed,
            _ => return Err("unknown evidence".into()),
        };
        if *head != effect.start {
            return Err("effect gap".into());
        }
        self.data.try_send(Body::Report(wire::Report {
            task: self.task.clone(),
            revision: self.authority.revision.load(Ordering::Acquire),
            seq,
            start: effect.start,
            end: effect.end,
            evidence: effect.evidence as i32,
            text: effect.text,
            estimated: effect.estimated,
        }))?;
        *head = effect.end;
        progress.seq = seq;
        Ok(())
    }
}

pub(crate) struct BoundaryRequest {
    pub message: wire::Boundary,
    pub done: oneshot::Sender<Phase>,
}

#[derive(Clone)]
pub struct ActionSession {
    pub ctx: PluginContext,
    pub task: String,
    pub action: String,
    pub args: Value,
    pub continuous: bool,
    view: watch::Receiver<ContextView>,
    reporter: EffectReporter,
    requests: mpsc::Sender<BoundaryRequest>,
}

impl ActionSession {
    /// Hot path before each local effect. No RPC, allocation or async wait.
    pub fn check(&self) -> bool {
        self.reporter.authority.check() && !self.reporter.data.is_closed()
    }
    pub fn revision(&self) -> u64 {
        self.reporter.authority.revision.load(Ordering::Acquire)
    }
    pub async fn cancelled(&self) {
        tokio::select! {
            _=self.reporter.authority.cancelled.cancelled()=>(),
            _=self.reporter.data.closed()=>(),
        }
    }
    pub fn context(&self) -> ContextView {
        self.view.borrow().clone()
    }
    pub async fn changed(&mut self) -> Result<ContextView> {
        tokio::select! {biased;
            _=self.reporter.authority.cancelled.cancelled()=>Err("revoked".into()),
            r=self.view.changed()=>{r?; Ok(self.view.borrow_and_update().clone())}
        }
    }
    pub async fn observe(&self, obs: Observation) -> Result<u64> {
        if !self.reporter.authority.valid() {
            return Err("revoked".into());
        }
        self.ctx.observer.submit(&self.reporter.task, obs).await
    }
    pub fn reporter(&self) -> Result<EffectReporter> {
        if !self.continuous {
            return Err("discrete action".into());
        }
        Ok(self.reporter.clone())
    }
    pub async fn report(&self, effect: Effect) -> Result<()> {
        self.reporter()?.report(effect).await
    }
    pub async fn usage(&self, units: u64) -> Result<()> {
        if !self.reporter.authority.valid() {
            return Err("revoked".into());
        }
        self.reporter.data.try_send(Body::Usage(wire::Usage {
            task: self.reporter.task.clone(),
            units,
        }))?;
        Ok(())
    }
    /// Ask the host to commit an execution prefix and apply pending intent.
    /// Effects pause at this natural boundary. Proactive renewal runs separately.
    pub async fn boundary(&self, committed: u64, blocked: bool) -> Result<Phase> {
        if !self.continuous || !self.reporter.authority.valid() {
            return Err("inactive".into());
        }
        let (done, rx) = oneshot::channel();
        self.requests
            .try_send(BoundaryRequest {
                done,
                message: wire::Boundary {
                    task: self.reporter.task.clone(),
                    revision: self.revision(),
                    committed,
                    blocked,
                },
            })
            .map_err(|_| "boundary busy")?;
        Ok(rx.await?)
    }
}

pub(crate) struct Active {
    reporter: EffectReporter,
    continuous: bool,
    deadline: Instant,
    renew_at: Option<Instant>,
    renewing: bool,
    phase: Phase,
    pending: Option<oneshot::Sender<Phase>>,
    view: watch::Sender<ContextView>,
    staged: Option<wire::Project>,
}

fn lifetime(expiry: u64) -> Duration {
    Duration::from_millis(
        expiry
            .saturating_sub(expires_ms(Duration::ZERO))
            .min(10_000),
    )
}

impl Active {
    pub fn open(
        ctx: PluginContext,
        req: wire::Execute,
        data: Sender,
        requests: mpsc::Sender<BoundaryRequest>,
    ) -> Result<(Self, ActionSession)> {
        let start = Instant::now();
        let authority = Arc::new(Authority {
            start,
            valid_until: AtomicU64::new(0),
            revision: AtomicU64::new(req.revision),
            running: AtomicBool::new(true),
            cancelled: CancellationToken::new(),
        });
        let reporter = EffectReporter {
            task: req.task.clone(),
            authority,
            data,
            prefix: Arc::default(),
        };
        let (view, rx) = watch::channel(req.context.unwrap_or_default());
        let session = ActionSession {
            ctx,
            task: req.task,
            action: req.action,
            args: serde_json::from_slice(&req.args_json)?,
            continuous: req.continuous,
            view: rx,
            reporter: reporter.clone(),
            requests,
        };
        let mut active = Self {
            reporter,
            continuous: req.continuous,
            deadline: start,
            renew_at: None,
            renewing: false,
            phase: Phase::Running,
            pending: None,
            view,
            staged: None,
        };
        active.extend(req.expires_ms);
        Ok((active, session))
    }
    pub fn task(&self) -> &str {
        &self.reporter.task
    }
    fn revision(&self) -> u64 {
        self.reporter.authority.revision.load(Ordering::Acquire)
    }
    pub fn revoke(&mut self) {
        self.reporter.authority.cancel();
        self.pending = None;
        self.renew_at = None;
    }
    fn extend(&mut self, expiry: u64) {
        let ttl = lifetime(expiry);
        self.deadline = Instant::now() + ttl;
        self.renew_at =
            (self.continuous && self.phase == Phase::Running && ttl > Duration::from_millis(20))
                .then(|| Instant::now() + ttl / 2);
        let authority = &self.reporter.authority;
        let nanos = self
            .deadline
            .saturating_duration_since(authority.start)
            .as_nanos();
        authority
            .valid_until
            .store(u64::try_from(nanos).unwrap_or(u64::MAX), Ordering::Release);
    }
    pub fn next_timer(&self) -> Option<Instant> {
        if self.reporter.authority.cancelled.is_cancelled() {
            None
        } else if self.pending.is_some() || self.renewing {
            Some(self.deadline)
        } else {
            Some(self.renew_at.unwrap_or(self.deadline))
        }
    }
    pub fn tick(&mut self, control: &Sender) -> Result<()> {
        if !self.reporter.authority.valid() || self.renew_at.is_none() {
            self.revoke();
            return Ok(());
        }
        control.try_send(Body::Renew(wire::Renew {
            task: self.task().to_owned(),
            revision: self.revision(),
        }))?;
        self.renewing = true;
        Ok(())
    }
    pub fn boundary(&mut self, b: BoundaryRequest, control: &Sender) -> Result<()> {
        if self.pending.is_some()
            || b.message.task != self.task()
            || b.message.revision != self.revision()
            || !self.reporter.authority.valid()
            || self.phase == Phase::Yielding
        {
            return Ok(());
        }
        {
            let mut prefix = self.reporter.prefix.lock().map_err(|_| "effect state")?;
            if b.message.committed < prefix.committed {
                return Ok(());
            }
            prefix.committed = b.message.committed;
            prefix.limited = true;
        }
        self.reporter
            .authority
            .running
            .store(false, Ordering::Release);
        control.try_send(Body::Boundary(b.message))?;
        self.pending = Some(b.done);
        Ok(())
    }
    pub fn grant(&mut self, g: wire::Grant) -> Result<()> {
        if !self.reporter.authority.valid() || lifetime(g.expires_ms).is_zero() {
            self.revoke();
            return Ok(());
        }
        if g.task != self.task() || g.revision < self.revision() || self.phase == Phase::Yielding {
            return Err("invalid grant".into());
        }
        if g.renewal {
            if !self.renewing || g.revision != self.revision() || g.phase() != self.phase {
                return Err("invalid renewal".into());
            }
            self.renewing = false;
            self.extend(g.expires_ms);
            return Ok(());
        }
        let done = self.pending.take().ok_or("unsolicited grant")?;
        self.phase = g.phase();
        self.extend(g.expires_ms);
        self.reporter
            .authority
            .revision
            .store(g.revision, Ordering::Release);
        if let Some(p) = self.staged.take() {
            if p.revision != g.revision {
                return Err("projection revision".into());
            }
            self.project(p)?;
        }
        self.view.send_if_modified(|v| {
            if v.intent == g.instruction {
                false
            } else {
                v.intent = g.instruction;
                true
            }
        });
        self.reporter
            .prefix
            .lock()
            .map_err(|_| "effect state")?
            .limited = self.phase != Phase::Running;
        self.reporter
            .authority
            .running
            .store(self.phase == Phase::Running, Ordering::Release);
        let _ = done.send(self.phase);
        Ok(())
    }
    pub fn project(&mut self, p: wire::Project) -> Result<()> {
        if p.task != self.task() {
            return Err("projection task".into());
        }
        if !self.reporter.authority.valid()
            || p.revision < self.revision()
            || self.phase == Phase::Yielding
        {
            return Ok(());
        }
        // Project can overtake the control acknowledgement on the other lane.
        if p.revision > self.revision() {
            if self.pending.is_none() {
                return Err("projection ahead of grant".into());
            }
            self.staged = Some(p);
            return Ok(());
        }
        let next = p.context.ok_or("missing projection")?;
        self.view.send_if_modified(|v| {
            if next.version > v.version {
                *v = next;
                true
            } else {
                false
            }
        });
        Ok(())
    }

    pub fn finish(mut self, result: Result<Value>) -> Result<wire::Outcome> {
        let ok = result.is_ok()
            && self.reporter.authority.valid()
            && self.pending.is_none()
            && matches!(self.phase, Phase::Running | Phase::Yielding);
        self.revoke();
        let bytes = if ok {
            serde_json::to_vec(&result.ok())?
        } else {
            Vec::new()
        };
        let ok = ok && bytes.len() <= 65536;
        Ok(wire::Outcome {
            task: self.task().to_owned(),
            revision: self.revision(),
            ok,
            value_json: if ok { bytes.into() } else { Default::default() },
        })
    }
}

impl Drop for Active {
    fn drop(&mut self) {
        self.revoke();
        if let Ok(mut progress) = self.reporter.prefix.lock() {
            progress.closed = true;
        }
    }
}
