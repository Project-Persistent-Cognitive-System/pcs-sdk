use crate::{
    services::Services,
    session::{Active, BoundaryRequest},
    Plugin, PluginContext, Result,
};
use pcs_plugin_ipc::{
    wire::{self, Body, Empty},
    Bootstrap, Connection, Sender,
};
use serde_json::Value;
use std::{
    sync::{atomic::Ordering, Arc},
    time::Duration,
};
use tokio::{
    sync::mpsc,
    task::JoinSet,
    time::{sleep_until, timeout},
};

pub struct Runtime;

enum Done {
    Activation(Result<()>),
    Sensor(Result<()>),
    Execution(Result<Value>),
}

impl Runtime {
    pub async fn run(plugin: impl Plugin) -> Result<()> {
        let bootstrap = Bootstrap::read(tokio::io::stdin()).await?;
        Self::connect(plugin, bootstrap).await
    }
    /// For embedders and integration tests supplying a private bootstrap.
    pub async fn connect(plugin: impl Plugin, bootstrap: Bootstrap) -> Result<()> {
        let generation = bootstrap.generation().to_owned();
        let mut conn = Connection::connect(bootstrap).await?;
        let Body::Activate(init) = conn.control.recv().await? else {
            return Err("activation expected".into());
        };
        let services = Services::new(conn.data.sender());
        let ctx = services.context(generation, init)?;
        let plugin = Arc::new(plugin);
        let result = dispatch(plugin.clone(), conn, ctx, services.clone()).await;
        services.started.store(false, Ordering::Release);
        let shutdown = timeout(Duration::from_millis(750), plugin.stop()).await;
        result?;
        shutdown?
    }
}

struct Driver {
    ctx: PluginContext,
    data: Sender,
    control: Sender,
    boundaries: mpsc::Sender<BoundaryRequest>,
    active: Option<Active>,
    previous: String,
    revoked: Option<String>,
}

impl Driver {
    fn execute(
        &mut self,
        req: wire::Execute,
        plugin: Arc<impl Plugin>,
        jobs: &mut JoinSet<Done>,
    ) -> Result<()> {
        if self.active.is_some()
            || req.task.is_empty()
            || req.task == self.previous
            || !self.ctx.actions.contains(&req.action)
            || req.continuous != (req.revision > 0)
        {
            return Err("unexpected execution".into());
        }
        let (mut run, session) = Active::open(
            self.ctx.clone(),
            req,
            self.data.clone(),
            self.boundaries.clone(),
        )?;
        if self.revoked.as_deref().is_some_and(|id| id != run.task()) {
            return Err("execute did not match pending revoke".into());
        }
        if self.revoked.as_deref() == Some(run.task()) || !session.check() {
            self.revoked = None;
            run.revoke();
            return self.complete(run, Err("revoked before dispatch".into()));
        }
        self.active = Some(run);
        jobs.spawn(async move {
            if !session.check() {
                return Done::Execution(Err("revoked before execution".into()));
            }
            let lease = session.clone();
            let work = plugin.execute(session);
            tokio::pin!(work);
            let result = tokio::select! {biased;
                _=lease.cancelled()=>{
                    // Allow bounded cleanup (e.g. dropping queued local media).
                    let _=timeout(Duration::from_millis(75),&mut work).await;
                    Err("revoked".into())
                }
                value=&mut work=>value,
            };
            Done::Execution(result)
        });
        Ok(())
    }

    fn complete(&mut self, run: Active, result: Result<Value>) -> Result<()> {
        let outcome = run.finish(result)?;
        self.previous.clone_from(&outcome.task);
        self.data.try_send(Body::Result(outcome))?;
        Ok(())
    }

    fn revoke(&mut self, task: String) -> Result<()> {
        if task.is_empty() {
            return Err("unbound revoke".into());
        }
        if self.previous == task {
            return Ok(());
        }
        if let Some(active) = self.active.as_mut() {
            if task != active.task() {
                return Err("wrong revoke".into());
            }
            active.revoke();
        } else {
            // A fast revoke may beat Execute across independent channels.
            if self.revoked.as_ref().is_some_and(|id| id != &task) {
                return Err("orphan revoke".into());
            }
            self.revoked = Some(task);
        }
        Ok(())
    }
}

async fn dispatch<P: Plugin>(
    plugin: Arc<P>,
    mut conn: Connection,
    ctx: PluginContext,
    services: Arc<Services>,
) -> Result<()> {
    let (boundaries, mut rx) = mpsc::channel(1);
    let mut driver = Driver {
        ctx: ctx.clone(),
        data: conn.data.sender(),
        control: conn.control.sender(),
        boundaries,
        active: None,
        previous: String::new(),
        revoked: None,
    };
    let mut jobs = JoinSet::new();
    let p = plugin.clone();
    jobs.spawn(async move { Done::Activation(p.activate(ctx).await) });
    let mut activated = false;
    let mut started = false;
    let mut early: Option<wire::Execute> = None;
    let mut early_ports = Vec::new();
    loop {
        let timer = driver.active.as_ref().and_then(Active::next_timer);
        tokio::select! {biased;
            control=conn.control.recv()=>match control? {
                Body::Stop(_)=>break,
                Body::Start(_) if activated && !started=>{
                    started=true;
                    services.started.store(true,Ordering::Release);
                    for port in early_ports.drain(..) {driver.ctx.ports.accept(port)?}
                    let p=plugin.clone();
                    let ctx=driver.ctx.clone();
                    jobs.spawn(async move{Done::Sensor(p.sense(ctx).await)});
                    if let Some(req)=early.take(){driver.execute(req,plugin.clone(),&mut jobs)?}
                }
                Body::Revoke(r) if started=>driver.revoke(r.task)?,
                Body::Grant(g) if started=>{
                    if g.task!=driver.previous {
                        driver.active.as_mut().ok_or("unbound grant")?.grant(g)?;
                    }
                }
                _=>return Err("invalid control message".into()),
            },
            _=async {if let Some(t)=timer{sleep_until(t).await}else{std::future::pending::<()>().await}}=>{
                if let Some(run)=driver.active.as_mut(){run.tick(&driver.control)?}
            }
            request=rx.recv()=>{
                if let (Some(b),Some(run))=(request,driver.active.as_mut()) {
                    run.boundary(b,&driver.control)?;
                }
            }
            job=jobs.join_next(),if !jobs.is_empty()=>match job.ok_or("task missing")?? {
                Done::Activation(result)=>{
                    result?;
                    activated=true;
                    driver.control.try_send(Body::Activated(Empty{}))?;
                }
                Done::Sensor(result)=>result?,
                Done::Execution(result)=>{
                    let run=driver.active.take().ok_or("unbound completion")?;
                    driver.complete(run,result)?;
                }
            },
            data=conn.data.recv()=>match data? {
                Body::Reply(reply)=>services.reply(reply)?,
                Body::Port(port) if started=>driver.ctx.ports.accept(port)?,
                Body::Port(port) if activated && early_ports.len()<16=>early_ports.push(port),
                Body::Execute(req) if started=>driver.execute(req,plugin.clone(),&mut jobs)?,
                Body::Execute(req) if activated && early.is_none()=>early=Some(req),
                // A first snapshot may follow Execute before Start reaches
                // the control reader. Keep only its newest full replacement.
                Body::Project(p) if !started && activated=>{
                    let req=early.as_mut().ok_or("unbound projection")?;
                    if req.task!=p.task || req.revision!=p.revision {
                        return Err("invalid early projection".into());
                    }
                    let view=p.context.ok_or("empty projection")?;
                    if req.context.as_ref().map_or(true,|v|v.version<view.version) {
                        req.context=Some(view);
                    }
                }
                Body::Project(p) if started && p.task==driver.previous=>(),
                Body::Project(p) if started=>driver.active.as_mut().ok_or("unbound projection")?.project(p)?,
                _=>return Err("invalid data message".into()),
            }
        }
    }
    if let Some(run) = driver.active.as_mut() {
        run.revoke()
    }
    services.started.store(false, Ordering::Release);
    jobs.shutdown().await;
    Ok(())
}
