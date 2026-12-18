//! PCS protocol v2. Pure values, a strict proto3 envelope and framing limits.
#![forbid(unsafe_code)]

include!("pcs.plugin.v2.rs");

use bytes::{BufMut, Bytes, BytesMut};
pub use envelope::Body;
use prost::Message;

pub const API: u32 = 2;
pub const CONTROL_LIMIT: usize = 16 * 1024;
pub const DATA_LIMIT: usize = 1024 * 1024;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Lane {
    Control,
    Data,
}

impl Lane {
    pub fn limit(self) -> usize {
        match self {
            Self::Control => CONTROL_LIMIT,
            Self::Data => DATA_LIMIT,
        }
    }

    /// Only used *after* the transport has consumed Hello on each lane.
    pub fn accepts(self, from_host: bool, body: &Body) -> bool {
        use Body::*;
        match (self, from_host) {
            (Self::Control, true) => matches!(
                body,
                Activate(_) | Start(_) | Stop(_) | Revoke(_) | Grant(_)
            ),
            (Self::Control, false) => matches!(body, Activated(_) | Renew(_) | Boundary(_)),
            (Self::Data, true) => matches!(body, Execute(_) | Project(_) | Reply(_) | Port(_)),
            (Self::Data, false) => matches!(
                body,
                Observe(_) | Load(_) | Save(_) | Result(_) | Report(_) | Usage(_) | Port(_)
            ),
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct InvalidFrame;

impl Port {
    /// This checks shape only. Both endpoints must check the negotiated grant.
    pub fn valid(&self) -> bool {
        matches!(
            self.channel.as_str(),
            "interaction.v1" | "endpoint.v1" | "media.v1"
        ) && !self.json.is_empty()
            && self.json.len() <= 64 * 1024
    }
}

impl Envelope {
    pub fn wrap(generation: &str, body: Body) -> Self {
        Self {
            generation: generation.into(),
            body: Some(body),
        }
    }

    pub fn frame_size(&self, lane: Lane) -> Result<u32, InvalidFrame> {
        let n = self.encoded_len();
        if n > lane.limit() || self.body.is_none() || self.generation.is_empty() {
            return Err(InvalidFrame);
        }
        Ok(n as u32)
    }

    pub fn write_frame(&self, lane: Lane, buf: &mut BytesMut) -> Result<(), InvalidFrame> {
        let size = self.frame_size(lane)?;
        buf.clear();
        buf.reserve(4 + size as usize);
        buf.put_u32(size);
        self.encode(buf).map_err(|_| InvalidFrame)
    }

    /// Decode the payload after stripping its big-endian length prefix. v2 is
    /// closed: producers omit implicit proto3 defaults and unknown fields.
    /// Prost would otherwise ignore unknown messages or merge multiple bodies.
    pub fn read_payload(lane: Lane, generation: &str, bytes: Bytes) -> Result<Body, InvalidFrame> {
        let n = bytes.len();
        if n == 0 || n > lane.limit() {
            return Err(InvalidFrame);
        }
        let frame = Self::decode(bytes).map_err(|_| InvalidFrame)?;
        if frame.generation != generation || frame.generation.is_empty() || frame.encoded_len() != n
        {
            return Err(InvalidFrame);
        }
        let body = frame.body.ok_or(InvalidFrame)?;
        match &body {
            Body::Port(p) if !p.valid() => Err(InvalidFrame),
            Body::Observe(o) if o.attachments.len() > 16 => Err(InvalidFrame),
            Body::Grant(g)
                if !matches!(g.phase(), Phase::Running | Phase::Blocked | Phase::Yielding) =>
            {
                Err(InvalidFrame)
            }
            Body::Report(r) if r.evidence() == Evidence::Unknown => Err(InvalidFrame),
            _ => Ok(body),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn interop_hello() {
        let hello = Body::Hello(Hello {
            api: API,
            token: "t".into(),
            control: true,
        });
        let mut encoded = BytesMut::new();
        Envelope::wrap("a", hello.clone())
            .write_frame(Lane::Control, &mut encoded)
            .expect("encode");
        assert_eq!(
            &encoded[..],
            b"\0\0\0\x0c\x0a\x01a\x12\x07\x08\x02\x12\x01t\x18\x01"
        );
        let parsed = Envelope::read_payload(Lane::Control, "a", encoded.freeze().slice(4..))
            .expect("decode");
        assert_eq!(parsed, hello);
    }

    #[test]
    fn no_arbitrary_methods_or_smuggled_authority() {
        for payload in [
            b"\x0a\x01a\xaa\x01\x0eexecutive.plan".as_slice(), // unknown field 21
            b"\x0a\x01a\x62\x00\xa2\x01\x0cllm.complete",
            b"\x0a\x01a\x62\x02\x30\x01", // Observe with an extra authority flag
            b"\x0a\x01a\x22\x00\x2a\x00", // multiple oneof tags
            b"\x0a\x01a",                 // no operation
        ] {
            assert!(
                Envelope::read_payload(Lane::Data, "a", Bytes::copy_from_slice(payload)).is_err()
            );
        }
        assert!(!Lane::Control.accepts(false, &Body::Grant(Grant::default())));
        assert!(!Lane::Data.accepts(false, &Body::Execute(Execute::default())));
        assert!(!Lane::Data.accepts(true, &Body::Revoke(Revoke::default())));
    }
}
