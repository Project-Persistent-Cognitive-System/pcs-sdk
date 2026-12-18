use super::*;
use pcs_plugin_ipc::{
    expires_ms,
    wire::{self, Body, Empty},
    Connection, Server,
};
use serde_json::{json, Value};
use std::time::Duration;
use tokio::{sync::mpsc, task::JoinHandle, time::timeout};

struct Controller {
    sessions: mpsc::Sender<ActionSession>,
}
impl Plugin for Controller {
    async fn execute(&self, session: ActionSession) -> Result<Value> {
        self.sessions.try_send(session.clone())?;
        if session.task == "yield" {
            if session.boundary(8, false).await? != Phase::Yielding {
                return Err("expected handoff".into());
            }
            assert!(!session.check());
            session
                .report(Effect {
                    start: 0,
                    end: 8,
                    evidence: Evidence::Executed,
                    text: "prefix".into(),
                    estimated: true,
                })
                .await?;
        } else {
            session.cancelled().await;
        }
        Ok(json!({"done":true}))
    }
}

fn execute(id: &str, ms: u64) -> Body {
    Body::Execute(wire::Execute {
        task: id.into(),
        action: "run".into(),
        args_json: b"{}".as_slice().into(),
        continuous: true,
        revision: 1,
        expires_ms: expires_ms(Duration::from_millis(ms)),
        context: Some(ContextView {
            version: 1,
            intent: "first".into(),
            ..Default::default()
        }),
    })
}
fn grant(id: &str, revision: u64, phase: Phase, renewal: bool) -> Body {
    Body::Grant(wire::Grant {
        task: id.into(),
        revision,
        phase: phase as i32,
        instruction: "second".into(),
        renewal,
        expires_ms: expires_ms(Duration::from_secs(3)),
    })
}
fn revoke(id: &str) -> Body {
    Body::Revoke(wire::Revoke { task: id.into() })
}
fn project(id: &str, revision: u64, version: u64) -> Body {
    Body::Project(wire::Project {
        task: id.into(),
        revision,
        context: Some(ContextView {
            version,
            intent: "second".into(),
            memories: vec!["released".into()],
            ..Default::default()
        }),
    })
}
async fn start(plugin: impl Plugin) -> Result<(Connection, JoinHandle<Result<()>>)> {
    start_with(plugin, vec![]).await
}
async fn start_with(
    plugin: impl Plugin,
    features: Vec<String>,
) -> Result<(Connection, JoinHandle<Result<()>>)> {
    let server = Server::bind("epoch".into())?;
    let job = tokio::spawn(Runtime::connect(plugin, server.bootstrap().clone()));
    let conn = server.accept().await?;
    conn.control
        .send(Body::Activate(wire::Activate {
            features,
            id: "fixture".into(),
            instance: "fixture".into(),
            actions: vec!["run".into()],
            offline: true,
            observe: true,
            storage: true,
            settings_json: b"{}".as_slice().into(),
            ..Default::default()
        }))
        .await?;
    Ok((conn, job))
}
async fn controller() -> Result<(
    Connection,
    JoinHandle<Result<()>>,
    mpsc::Receiver<ActionSession>,
)> {
    let (sessions, rx) = mpsc::channel(2);
    let (mut host, job) = start(Controller { sessions }).await?;
    assert!(matches!(host.control.recv().await?, Body::Activated(_)));
    host.control.send(Body::Start(Empty {})).await?;
    Ok((host, job, rx))
}

#[tokio::test]
async fn renewal_keeps_grant_boundary_adopts_projection_and_revoke_cannot_be_reversed() -> Result<()>
{
    timeout(Duration::from_secs(6), async {
        let (mut host, job, mut rx) = controller().await?;
        host.data.send(execute("a", 600)).await?;
        let mut session = rx.recv().await.ok_or("missing session")?;
        assert!(matches!(host.control.recv().await?,Body::Renew(r) if r.revision==1));
        assert!(session.check());
        host.control
            .send(grant("a", 1, Phase::Running, true))
            .await?;
        let s = session.clone();
        let waiting = tokio::spawn(async move { s.boundary(0, false).await });
        assert!(matches!(host.control.recv().await?, Body::Boundary(_)));
        assert!(!session.check());
        assert_eq!(session.context().intent, "first");
        host.data.send(project("a", 2, 2)).await?;
        host.control
            .send(grant("a", 2, Phase::Running, false))
            .await?;
        assert_eq!(waiting.await??, Phase::Running);
        while session.context().version < 2 {
            session.changed().await?;
        }
        assert_eq!(session.context().memories, ["released"]);
        assert_eq!(session.revision(), 2);
        assert!(session.check());
        host.control.send(revoke("a")).await?;
        session.cancelled().await;
        host.data.send(project("a", 2, 3)).await?;
        host.control
            .send(grant("a", 2, Phase::Running, true))
            .await?;
        assert!(matches!(host.data.recv().await?,Body::Result(r) if !r.ok));
        assert!(!session.check());
        assert!(session.boundary(1, false).await.is_err());
        host.control.send(Body::Stop(Empty {})).await?;
        job.await??;
        Ok(())
    })
    .await?
}

#[tokio::test]
async fn expiry_and_early_revoke_do_not_start_effects() -> Result<()> {
    timeout(Duration::from_secs(5), async {
        let (mut host, job, mut rx) = controller().await?;
        host.data.send(execute("stale", 0)).await?;
        assert!(matches!(host.data.recv().await?,Body::Result(r) if !r.ok));
        assert!(rx.try_recv().is_err());
        host.control.send(revoke("blocked")).await?;
        // Give the control reader the whole interval before submitting data.
        tokio::time::sleep(Duration::from_millis(40)).await;
        host.data.send(execute("blocked", 5000)).await?;
        assert!(matches!(host.data.recv().await?,Body::Result(r) if !r.ok));
        assert!(rx.try_recv().is_err());
        host.data.send(execute("expires", 200)).await?;
        let session = rx.recv().await.ok_or("missing session")?;
        assert!(matches!(host.control.recv().await?, Body::Renew(_)));
        session.cancelled().await;
        assert!(!session.check());
        assert!(matches!(host.data.recv().await?,Body::Result(r) if !r.ok));
        host.control.send(Body::Stop(Empty {})).await?;
        job.await??;
        Ok(())
    })
    .await?
}

#[tokio::test]
async fn handoff_accepts_final_prefix_only_and_drop_cancels_clones() -> Result<()> {
    timeout(Duration::from_secs(5), async {
        let (mut host, job, mut rx) = controller().await?;
        host.data.send(execute("yield", 5000)).await?;
        let session = rx.recv().await.ok_or("missing session")?;
        assert!(matches!(host.control.recv().await?,Body::Boundary(b) if b.committed==8));
        host.control
            .send(grant("yield", 2, Phase::Yielding, false))
            .await?;
        assert!(matches!(host.data.recv().await?,Body::Report(r) if r.end==8 && r.seq==1));
        assert!(matches!(host.data.recv().await?,Body::Result(r) if r.ok && r.revision==2));
        assert!(!session.check());
        assert!(session
            .report(Effect {
                start: 8,
                end: 9,
                evidence: Evidence::Executed,
                text: "after".into(),
                estimated: false
            })
            .await
            .is_err());
        host.data.send(execute("lost", 5000)).await?;
        let other = rx.recv().await.ok_or("missing session")?;
        drop(host);
        other.cancelled().await;
        assert!(!other.check());
        assert!(job.await?.is_err());
        Ok(())
    })
    .await?
}

struct Sensor;
impl Plugin for Sensor {
    async fn activate(&self, ctx: PluginContext) -> Result<()> {
        assert!(!ctx.observer.enabled());
        let snapshot = ctx.storage.load().await?;
        assert_eq!(snapshot.revision, 7);
        assert_eq!(snapshot.value, "private");
        Ok(())
    }
    async fn sense(&self, ctx: PluginContext) -> Result<()> {
        assert!(ctx.observer.enabled());
        assert_eq!(
            ctx.observer
                .observe(Observation::uncertainty("something changed"))
                .await?,
            42
        );
        Ok(())
    }
}

#[tokio::test]
async fn activation_permits_storage_before_observation_and_receipt_is_only_sequence() -> Result<()>
{
    timeout(Duration::from_secs(5),async{
        let (mut host,job)=start(Sensor).await?;
        assert!(matches!(host.data.recv().await?,Body::Load(r) if r.id==1));
        host.data.send(Body::Reply(wire::Reply{id:1,ok:true,value_json:br#"{"revision":7,"value":"private"}"#.as_slice().into(),..Default::default()})).await?;
        assert!(matches!(host.control.recv().await?,Body::Activated(_)));
        host.control.send(Body::Start(Empty{})).await?;
        assert!(matches!(host.data.recv().await?,Body::Observe(o) if o.uncertainty && o.id==2 && o.task.is_empty()));
        host.data.send(Body::Reply(wire::Reply{id:2,ok:true,value_json:b"42".as_slice().into(),..Default::default()})).await?;
        host.control.send(Body::Stop(Empty{})).await?;
        job.await??;
        Ok(())
    }).await?
}

#[tokio::test]
async fn ports_require_start_and_matching_grant_and_stop_invalidates_clones() -> Result<()> {
    struct Bridge(mpsc::Sender<Ports>);
    impl Plugin for Bridge {
        async fn activate(&self, ctx: PluginContext) -> Result<()> {
            self.0.try_send(ctx.ports)?;
            Ok(())
        }
    }
    timeout(Duration::from_secs(5), async {
        let (sender, mut receiver) = mpsc::channel(1);
        let (mut host, job) = start_with(Bridge(sender), vec!["media.v1".into()]).await?;
        assert!(matches!(host.control.recv().await?, Body::Activated(_)));
        let ports = receiver.recv().await.ok_or("missing ports")?;
        let mut incoming = ports.subscribe();
        let frame = Port {
            channel: "media.v1".into(),
            id: u64::MAX,
            json: b"{}".as_slice().into(),
            data: vec![42; 640].into(),
        };
        assert!(ports.enabled("media.v1"));
        assert!(!ports.enabled("endpoint.v1"));
        assert!(ports.try_send(frame.clone()).is_err());
        host.data.send(Body::Port(frame.clone())).await?;
        assert!(timeout(Duration::from_millis(25), incoming.recv())
            .await
            .is_err());
        host.control.send(Body::Start(Empty {})).await?;
        assert_eq!(incoming.recv().await?, frame);
        let mut denied = frame.clone();
        denied.channel = "endpoint.v1".into();
        assert!(ports.try_send(denied.clone()).is_err());
        ports.try_send(frame.clone())?;
        assert!(matches!(host.data.recv().await?, Body::Port(p) if p == frame));
        host.data.send(Body::Port(denied)).await?;
        assert!(job.await?.is_err());
        assert!(ports.try_send(frame).is_err());
        Ok(())
    })
    .await?
}
