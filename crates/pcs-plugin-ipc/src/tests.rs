use super::*;
use std::time::Duration;
use tokio::time::timeout;
use wire::{Empty, Reply, Revoke};

#[tokio::test]
async fn denied_if_one_bootstrap_value_differs() -> io::Result<()> {
    let server = Server::bind("test".into())?;
    let mut bootstrap = server.bootstrap().clone();
    bootstrap.token = Uuid::new_v4().to_string();
    let (host, client) = tokio::join!(server.accept(), Connection::connect(bootstrap));
    assert!(host.is_err());
    // An auth rejection may close one lane while the other Hello is in flight.
    if let Ok(conn) = client {
        timeout(Duration::from_secs(2), conn.control.closed()).await?;
    }
    Ok(())
}

#[tokio::test]
async fn congested_control_fails_closed_without_blocking() -> io::Result<()> {
    let (a, _b) = tokio::io::duplex(1);
    let (c, _d) = tokio::io::duplex(1);
    let host = Connection::open(a, c, "a".into(), true);
    let revoke = Body::Revoke(Revoke { task: "a".into() });
    for _ in 0..16 {
        host.control.try_send(revoke.clone())?;
    }
    assert!(host.control.try_send(revoke).is_err());
    assert!(host.data.sender().is_closed());
    Ok(())
}

#[tokio::test]
async fn control_can_revoke_over_saturated_data_and_disconnect() -> io::Result<()> {
    let server = Server::bind("generation".into())?;
    let bootstrap = server.bootstrap().clone();
    let (mut host, mut client) = tokio::try_join!(server.accept(), Connection::connect(bootstrap))?;
    client.control.send(Body::Activated(Empty {})).await?;
    assert!(matches!(host.control.recv().await?, Body::Activated(_)));
    let page = bytes::Bytes::from(vec![0; 400_000]);
    let mut count = 0;
    while host
        .data
        .try_send(Body::Reply(Reply {
            id: 1,
            ok: true,
            value_json: page.clone(),
            ..Default::default()
        }))
        .is_ok()
    {
        count += 1
    }
    assert!(count > 0 && count < 16);
    let msg = Body::Revoke(Revoke {
        task: "call".into(),
    });
    host.control.send(msg.clone()).await?;
    assert_eq!(
        timeout(Duration::from_secs(2), client.control.recv()).await??,
        msg
    );
    assert!(client.data.try_send(Body::Activated(Empty {})).is_err());
    drop(host);
    timeout(Duration::from_secs(2), client.control.closed()).await?;
    Ok(())
}

#[tokio::test]
async fn malformed_frames_close_both_channels() -> io::Result<()> {
    for bytes in [
        &[0x00, 0x10, 0x00, 0x01][..],
        &[0, 0, 0, 1, 255],
        &[0, 0, 0, 5, 10, 1, b'b', 106, 0], // wrong generation
        &[0, 0, 0, 5, 10, 1, b'a', 34, 0],  // control on data
    ] {
        let (a, _b) = tokio::io::duplex(32);
        let (c, mut d) = tokio::io::duplex(32);
        let host = Connection::open(a, c, "a".into(), true);
        d.write_all(bytes).await?;
        timeout(Duration::from_secs(1), host.control.closed()).await?;
    }
    Ok(())
}
