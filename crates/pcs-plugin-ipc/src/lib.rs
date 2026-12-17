//! Authenticated dual-lane local IPC. The child reads a single private
//! bootstrap line on stdin. Neither stdio nor TCP carries runtime messages.
mod channel;
mod platform;
#[cfg(test)]
mod tests;

pub use channel::{Channel, Sender};
pub use pcs_plugin_protocol as wire;
use platform::Endpoint;
use serde::{Deserialize, Serialize};
use std::{
    io,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio_util::sync::CancellationToken;
use uuid::Uuid;
use wire::{Body, Envelope, Hello, Lane};

fn invalid() -> io::Error {
    io::ErrorKind::InvalidData.into()
}
fn closed() -> io::Error {
    io::ErrorKind::BrokenPipe.into()
}

pub fn expires_ms(ttl: Duration) -> u64 {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    u64::try_from(now.saturating_add(ttl).as_millis()).unwrap_or(u64::MAX)
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub struct Bootstrap {
    control: String,
    data: String,
    generation: String,
    token: String,
}

impl Bootstrap {
    pub fn generation(&self) -> &str {
        &self.generation
    }
    pub async fn write(&self, mut to: impl AsyncWrite + Unpin) -> io::Result<()> {
        let mut line = serde_json::to_vec(self)?;
        line.push(b'\n');
        to.write_all(&line).await?;
        to.flush().await
    }
    pub async fn read(from: impl AsyncRead + Unpin) -> io::Result<Self> {
        use tokio::io::{AsyncBufReadExt, BufReader};
        let mut line = Vec::new();
        BufReader::new(from.take(8192))
            .read_until(b'\n', &mut line)
            .await?;
        if line.last() != Some(&b'\n') {
            return Err(invalid());
        }
        let bootstrap: Self = serde_json::from_slice(&line)?;
        if bootstrap.generation.is_empty()
            || bootstrap.token.len() < 32
            || bootstrap.control == bootstrap.data
        {
            return Err(invalid());
        }
        Ok(bootstrap)
    }

    fn hello(&self, lane: Lane) -> Body {
        Body::Hello(Hello {
            api: wire::API,
            token: self.token.clone(),
            control: lane == Lane::Control,
        })
    }
}

pub struct Server {
    control: Endpoint,
    data: Endpoint,
    bootstrap: Bootstrap,
}

impl Server {
    pub fn bind(generation: String) -> io::Result<Self> {
        if generation.is_empty() || generation.len() > 128 {
            return Err(invalid());
        }
        let (control, c) = Endpoint::bind()?;
        let (data, d) = Endpoint::bind()?;
        Ok(Self {
            control,
            data,
            bootstrap: Bootstrap {
                control: c,
                data: d,
                generation,
                token: Uuid::new_v4().to_string(),
            },
        })
    }

    pub fn bootstrap(&self) -> &Bootstrap {
        &self.bootstrap
    }

    /// Consumes this rendezvous. On auth failure there is no second attempt.
    /// The supervisor owns the startup timeout and child process.
    pub async fn accept(self) -> io::Result<Connection> {
        let (mut control, mut data) = tokio::try_join!(self.control.accept(), self.data.accept())?;
        tokio::try_join!(
            authenticate(&mut control, Lane::Control, &self.bootstrap),
            authenticate(&mut data, Lane::Data, &self.bootstrap)
        )?;
        Ok(Connection::open(
            control,
            data,
            self.bootstrap.generation,
            true,
        ))
    }
}

async fn authenticate(
    stream: &mut (impl AsyncRead + Unpin),
    lane: Lane,
    bootstrap: &Bootstrap,
) -> io::Result<()> {
    // No prefetch: data after Hello belongs to the framed reader.
    let size = stream.read_u32().await? as usize;
    if size == 0 || size > 512 {
        return Err(invalid());
    }
    let mut frame = vec![0; size];
    stream.read_exact(&mut frame).await?;
    let body =
        Envelope::read_payload(lane, &bootstrap.generation, frame.into()).map_err(|_| invalid())?;
    if body != bootstrap.hello(lane) {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok(())
}

async fn greet(
    stream: &mut (impl AsyncWrite + Unpin),
    lane: Lane,
    bootstrap: &Bootstrap,
) -> io::Result<()> {
    let mut buf = bytes::BytesMut::new();
    Envelope::wrap(&bootstrap.generation, bootstrap.hello(lane))
        .write_frame(lane, &mut buf)
        .map_err(|_| invalid())?;
    stream.write_all(&buf).await
}

pub struct Connection {
    pub control: Channel,
    pub data: Channel,
}

impl Connection {
    pub async fn connect(bootstrap: Bootstrap) -> io::Result<Self> {
        let (mut control, mut data) = tokio::try_join!(
            platform::connect(&bootstrap.control),
            platform::connect(&bootstrap.data)
        )?;
        tokio::try_join!(
            greet(&mut control, Lane::Control, &bootstrap),
            greet(&mut data, Lane::Data, &bootstrap)
        )?;
        Ok(Self::open(control, data, bootstrap.generation, false))
    }

    fn open<T: AsyncRead + AsyncWrite + Unpin + Send + 'static>(
        control: T,
        data: T,
        generation: String,
        host: bool,
    ) -> Self {
        let close = CancellationToken::new();
        let generation: std::sync::Arc<str> = generation.into();
        Self {
            control: Channel::new(
                control,
                Lane::Control,
                generation.clone(),
                host,
                close.clone(),
            ),
            data: Channel::new(data, Lane::Data, generation, host, close),
        }
    }
}
