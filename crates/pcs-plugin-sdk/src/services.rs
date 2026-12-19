use crate::{Attachment, Result};
use pcs_plugin_ipc::{
    wire::{self, Body},
    Sender,
};
use serde_json::Value;
use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    time::Duration,
};
use tokio::sync::{broadcast, oneshot};

#[derive(Clone)]
pub struct PluginContext {
    pub id: String,
    pub instance: String,
    pub version: String,
    pub generation: String,
    pub arena: String,
    pub settings: Value,
    pub offline: bool,
    pub actions: Vec<String>,
    pub observer: Observer,
    pub storage: Storage,
    pub ports: Ports,
}

/// Optional generation-scoped ports. Subscribe during activation to receive
/// the first packet. Lagged receivers must invalidate any partial media state.
#[derive(Clone)]
pub struct Ports {
    channels: Arc<[String]>,
    incoming: broadcast::Sender<wire::Port>,
    services: Arc<Services>,
}

impl Ports {
    pub fn enabled(&self, channel: &str) -> bool {
        channel != "native.v1" && self.channels.iter().any(|item| item == channel)
    }

    pub fn subscribe(&self) -> broadcast::Receiver<wire::Port> {
        self.incoming.subscribe()
    }

    /// Events use ID zero. For responses, echo the host's ID and channel.
    pub fn try_send(&self, frame: wire::Port) -> Result<()> {
        if !self.services.started.load(Ordering::Acquire)
            || !self.enabled(&frame.channel)
            || !frame.valid()
        {
            return Err("port unavailable".into());
        }
        self.services.data.try_send(Body::Port(frame))?;
        Ok(())
    }

    pub(crate) fn accept(&self, frame: wire::Port) -> Result<()> {
        if !self.enabled(&frame.channel) {
            return Err("unnegotiated port".into());
        }
        let _ = self.incoming.send(frame);
        Ok(())
    }
}

pub struct Observation {
    pub content: String,
    pub attachments: Vec<Attachment>,
    pub uncertainty: bool,
}

impl Observation {
    pub fn text(s: impl Into<String>) -> Self {
        Self {
            content: s.into(),
            attachments: Vec::new(),
            uncertainty: false,
        }
    }
    pub fn uncertainty(s: impl Into<String>) -> Self {
        Self {
            uncertainty: true,
            ..Self::text(s)
        }
    }
}

#[derive(Clone)]
pub struct Observer {
    services: Arc<Services>,
    enabled: bool,
}

impl Observer {
    pub fn enabled(&self) -> bool {
        self.enabled && self.services.started.load(Ordering::Acquire)
    }
    pub async fn observe(&self, obs: Observation) -> Result<u64> {
        self.submit("", obs).await
    }
    pub(crate) async fn submit(&self, task: &str, obs: Observation) -> Result<u64> {
        if !self.enabled() {
            return Err("observation denied".into());
        }
        let result = self
            .services
            .request(|id| {
                Body::Observe(wire::Observe {
                    id,
                    task: task.to_owned(),
                    content: obs.content,
                    attachments: obs.attachments,
                    uncertainty: obs.uncertainty,
                })
            })
            .await?;
        result
            .as_u64()
            .ok_or_else(|| "invalid observation receipt".into())
    }
}

#[derive(Clone)]
pub struct Storage {
    services: Arc<Services>,
    enabled: bool,
}

pub struct Snapshot {
    pub revision: u64,
    pub value: Value,
}

impl Storage {
    pub fn enabled(&self) -> bool {
        self.enabled
    }
    pub async fn load(&self) -> Result<Snapshot> {
        self.snapshot(|id| Body::Load(wire::Load { id })).await
    }
    /// JSON null clears the value while retaining the monotone revision.
    pub async fn compare_exchange(&self, expected: u64, value: Value) -> Result<Snapshot> {
        let value_json = serde_json::to_vec(&value)?.into();
        self.snapshot(|id| {
            Body::Save(wire::Save {
                id,
                expected,
                value_json,
            })
        })
        .await
    }
    async fn snapshot(&self, op: impl FnOnce(u64) -> Body) -> Result<Snapshot> {
        if !self.enabled {
            return Err("storage denied".into());
        }
        let mut data = self.services.request(op).await?;
        let revision = data["revision"]
            .as_u64()
            .ok_or("invalid storage revision")?;
        let value = data.get_mut("value").ok_or("missing storage value")?.take();
        Ok(Snapshot { revision, value })
    }
}

#[derive(Default)]
struct Requests {
    last: u64,
    pending: HashMap<u64, oneshot::Sender<wire::Reply>>,
}

pub(crate) struct Services {
    data: Sender,
    requests: Mutex<Requests>,
    pub started: AtomicBool,
}

impl Services {
    pub fn new(data: Sender) -> Arc<Self> {
        Arc::new(Self {
            data,
            requests: Mutex::default(),
            started: AtomicBool::new(false),
        })
    }
    pub fn context(
        self: &Arc<Self>,
        generation: String,
        a: wire::Activate,
    ) -> Result<PluginContext> {
        if a.features.iter().enumerate().any(|(i, f)| {
            !matches!(f.as_str(), "endpoint.v1" | "interaction.v1" | "media.v1")
                || a.features[..i].contains(f)
        }) {
            return Err("invalid native plugin features".into());
        }
        Ok(PluginContext {
            ports: Ports {
                channels: a.features.into(),
                incoming: broadcast::channel(16).0,
                services: self.clone(),
            },
            id: a.id,
            instance: a.instance,
            version: a.version,
            arena: a.arena,
            generation,
            settings: serde_json::from_slice(&a.settings_json)?,
            offline: a.offline,
            actions: a.actions,
            observer: Observer {
                enabled: a.observe,
                services: self.clone(),
            },
            storage: Storage {
                enabled: a.storage,
                services: self.clone(),
            },
        })
    }
    pub fn reply(&self, reply: wire::Reply) -> Result<()> {
        let tx = self
            .requests
            .lock()
            .map_err(|_| "request state")?
            .pending
            .remove(&reply.id)
            .ok_or("unbound reply")?;
        // The requester may have been cancelled while the response was in flight.
        let _ = tx.send(reply);
        Ok(())
    }
    async fn request(&self, op: impl FnOnce(u64) -> Body) -> Result<Value> {
        let rx = {
            let mut requests = self.requests.lock().map_err(|_| "request state")?;
            if requests.pending.len() >= 8 {
                return Err("too many pending requests".into());
            }
            let id = requests.last.checked_add(1).ok_or("request id exhausted")?;
            let (tx, rx) = oneshot::channel();
            // ID assignment and enqueue share a short synchronous section.
            self.data.try_send(op(id))?;
            requests.last = id;
            requests.pending.insert(id, tx);
            rx
        };
        let reply = tokio::select! {
            _=self.data.closed()=>return Err("disconnected".into()),
            response=tokio::time::timeout(Duration::from_secs(8),rx)=>response??,
        };
        if !reply.ok {
            return Err(reply.error.into());
        }
        Ok(serde_json::from_slice(&reply.value_json)?)
    }
}
