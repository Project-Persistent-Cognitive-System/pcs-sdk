//! Rust plugin API. Tokio takes care of the two local connections, renewals,
//! request IDs and cancellation. An observation receipt promises no response.
#![forbid(unsafe_code)]

mod runtime;
mod services;
mod session;
#[cfg(test)]
mod tests;

pub use pcs_plugin_protocol::{Attachment, ContextView, Evidence, Phase, Port};
pub use runtime::Runtime;
pub use services::{Observation, Observer, PluginContext, Ports, Snapshot, Storage};
pub use session::{ActionSession, Effect, EffectReporter};

use serde_json::Value;
use std::future::Future;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
pub type ActionResult = Value;

/// All callbacks run outside the IPC readers. Implementations must yield and
/// keep blocking work off async executor threads. Activation permits storage
/// only. The host starts sensors after it commits the instance to its catalog.
pub trait Plugin: Send + Sync + 'static {
    fn activate(&self, _ctx: PluginContext) -> impl Future<Output = Result<()>> + Send {
        std::future::ready(Ok(()))
    }
    fn sense(&self, _ctx: PluginContext) -> impl Future<Output = Result<()>> + Send {
        std::future::ready(Ok(()))
    }
    fn execute(
        &self,
        _session: ActionSession,
    ) -> impl Future<Output = Result<ActionResult>> + Send {
        std::future::ready(Err("unsupported action".into()))
    }
    fn stop(&self) -> impl Future<Output = Result<()>> + Send {
        std::future::ready(Ok(()))
    }
}

/// Minimal interface for action-only plugins. Use Plugin instead if lifecycle
/// hooks or observation services are needed outside an action.
pub trait ActionHandler: Send + Sync + 'static {
    fn handle(&self, session: ActionSession) -> impl Future<Output = Result<ActionResult>> + Send;
}

impl<H: ActionHandler> Plugin for H {
    fn execute(&self, session: ActionSession) -> impl Future<Output = Result<ActionResult>> + Send {
        self.handle(session)
    }
}
