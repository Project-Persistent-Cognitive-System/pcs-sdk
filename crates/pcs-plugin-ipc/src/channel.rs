use super::{closed, invalid, Body, Envelope, Lane};
use bytes::BytesMut;
use futures_util::StreamExt;
use std::{io, sync::Arc};
use tokio::{
    io::{AsyncRead, AsyncWrite, AsyncWriteExt},
    sync::{mpsc, OwnedSemaphorePermit, Semaphore},
};
use tokio_util::{
    codec::{FramedRead, LengthDelimitedCodec},
    sync::CancellationToken,
};

struct Queued<T> {
    value: T,
    _budget: OwnedSemaphorePermit,
}

#[derive(Clone)]
pub struct Sender {
    tx: mpsc::Sender<Queued<Envelope>>,
    budget: Arc<Semaphore>,
    lane: Lane,
    generation: Arc<str>,
    host: bool,
    close: CancellationToken,
}

impl Sender {
    pub async fn closed(&self) {
        self.close.cancelled().await
    }
    pub fn is_closed(&self) -> bool {
        self.close.is_cancelled()
    }

    fn prepare(&self, body: Body) -> io::Result<(Envelope, u32)> {
        if self.is_closed() {
            return Err(closed());
        }
        if !self.lane.accepts(self.host, &body) {
            return Err(invalid());
        }
        let value = Envelope::wrap(&self.generation, body);
        let n = value.frame_size(self.lane).map_err(|_| invalid())?;
        Ok((value, n))
    }
    /// Backpressure applies to data only. If control messages cannot be
    /// accepted immediately we close both lanes, invalidating outstanding grants.
    pub async fn send(&self, body: Body) -> io::Result<()> {
        if self.lane == Lane::Control {
            return self.try_send(body);
        }
        let (value, n) = self.prepare(body)?;
        tokio::select! {
            biased;
            _=self.closed()=>Err(closed()),
            result=async {
                let permit=self.budget.clone().acquire_many_owned(n).await.map_err(|_|closed())?;
                self.tx.send(Queued{value,_budget:permit}).await.map_err(|_|closed())
            }=>result,
        }
    }
    pub fn try_send(&self, body: Body) -> io::Result<()> {
        let (value, n) = self.prepare(body)?;
        let result = self
            .budget
            .clone()
            .try_acquire_many_owned(n)
            .map_err(|_| io::Error::from(io::ErrorKind::WouldBlock))
            .and_then(|permit| {
                self.tx
                    .try_send(Queued {
                        value,
                        _budget: permit,
                    })
                    .map_err(|err| match err {
                        mpsc::error::TrySendError::Closed(_) => closed(),
                        mpsc::error::TrySendError::Full(_) => io::ErrorKind::WouldBlock.into(),
                    })
            });
        if result.is_err() && self.lane == Lane::Control {
            self.close.cancel()
        }
        result
    }
}

pub struct Channel {
    writer: Sender,
    inbox: mpsc::Receiver<Queued<Body>>,
}

impl Channel {
    pub fn sender(&self) -> Sender {
        self.writer.clone()
    }
    pub async fn send(&self, body: Body) -> io::Result<()> {
        self.writer.send(body).await
    }
    pub fn try_send(&self, body: Body) -> io::Result<()> {
        self.writer.try_send(body)
    }
    pub async fn closed(&self) {
        self.writer.closed().await
    }
    /// Cancellation-safe even across partial length prefixes.
    pub async fn recv(&mut self) -> io::Result<Body> {
        tokio::select! {biased;
            _=self.writer.closed()=>Err(closed()),
            item=self.inbox.recv()=>item.map(|q|q.value).ok_or_else(closed)
        }
    }

    pub(crate) fn new<T: AsyncRead + AsyncWrite + Unpin + Send + 'static>(
        stream: T,
        lane: Lane,
        generation: Arc<str>,
        host: bool,
        close: CancellationToken,
    ) -> Self {
        let bytes = if lane == Lane::Control {
            4 * lane.limit()
        } else {
            2 * lane.limit()
        };
        let (send, inbox) = mpsc::channel(16);
        let (tx, mut outgoing) = mpsc::channel::<Queued<Envelope>>(16);
        let sender = Sender {
            tx,
            budget: Arc::new(Semaphore::new(bytes)),
            lane,
            generation: generation.clone(),
            host,
            close: close.clone(),
        };
        let (read, mut write) = tokio::io::split(stream);
        let closed_read = close.clone();
        tokio::spawn(async move {
            let _close = closed_read.clone().drop_guard();
            let codec = LengthDelimitedCodec::builder()
                .big_endian()
                .length_field_length(4)
                .max_frame_length(lane.limit())
                .new_codec();
            let mut reader = FramedRead::new(read, codec);
            let budget = Arc::new(Semaphore::new(bytes));
            tokio::select! {
                _=closed_read.cancelled()=>(),
                _=async {
                    while let Some(Ok(buf))=reader.next().await {
                        let n=buf.len() as u32;
                        let Ok(value)=Envelope::read_payload(lane,&generation,buf.freeze()) else {break};
                        if !lane.accepts(!host,&value){break}
                        let Ok(permit)=budget.clone().acquire_many_owned(n).await else {break};
                        if send.send(Queued{value,_budget:permit}).await.is_err(){break}
                    }
                }=>()
            }
        });
        tokio::spawn(async move {
            let _close = close.clone().drop_guard();
            let mut buf = BytesMut::with_capacity(4096);
            tokio::select! {
                _=close.cancelled()=>(),
                _=async {
                    while let Some(frame)=outgoing.recv().await {
                        if frame.value.write_frame(lane,&mut buf).is_err() || write.write_all(&buf).await.is_err() { break }
                    }
                }=>()
            }
        });
        Self {
            writer: sender,
            inbox,
        }
    }
}

impl Drop for Channel {
    fn drop(&mut self) {
        self.writer.close.cancel()
    }
}
