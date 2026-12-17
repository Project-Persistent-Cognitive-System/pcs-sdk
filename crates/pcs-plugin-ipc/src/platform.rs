//! A single local rendezvous per lane. The kernel ACL is in place before we
//! disclose either randomly named endpoint to the child.
use std::io;
#[cfg(windows)]
use uuid::Uuid;

#[cfg(unix)]
pub(crate) use unix::*;
#[cfg(unix)]
mod unix {
    use super::*;
    use std::{fs, os::unix::fs::PermissionsExt};
    use tokio::net::{UnixListener, UnixStream};

    pub struct Endpoint {
        listener: UnixListener,
        _dir: tempfile::TempDir,
    }

    impl Endpoint {
        pub fn bind() -> io::Result<(Self, String)> {
            let dir = tempfile::Builder::new()
                .prefix("pcs-")
                .permissions(fs::Permissions::from_mode(0o700))
                .tempdir()?;
            let path = dir.path().join("ipc");
            let listener = UnixListener::bind(&path)?;
            let name = path
                .into_os_string()
                .into_string()
                .map_err(|_| io::ErrorKind::InvalidInput)?;
            Ok((
                Self {
                    listener,
                    _dir: dir,
                },
                name,
            ))
        }
        pub async fn accept(self) -> io::Result<UnixStream> {
            Ok(self.listener.accept().await?.0)
        }
    }

    pub async fn connect(name: &str) -> io::Result<UnixStream> {
        UnixStream::connect(name).await
    }
}

#[cfg(windows)]
pub(crate) use windows::*;
#[cfg(windows)]
mod windows {
    use super::*;
    use tokio::net::windows::named_pipe::{
        ClientOptions, NamedPipeClient, NamedPipeServer, ServerOptions,
    };
    use windows_sys::Win32::{
        Foundation::LocalFree,
        Security::{
            Authorization::{
                ConvertStringSecurityDescriptorToSecurityDescriptorW, SDDL_REVISION_1,
            },
            SECURITY_ATTRIBUTES,
        },
    };

    pub struct Endpoint(NamedPipeServer);
    impl Endpoint {
        pub fn bind() -> io::Result<(Self, String)> {
            let name = format!(r"\\.\pipe\pcs-{}", Uuid::new_v4());
            let mut sd = std::ptr::null_mut();
            // Protected DACL, owner rights only. No inherited grants or remote clients.
            let sddl = windows_sys::w!("D:P(A;;GA;;;OW)");
            // SAFETY: sddl is a static NUL-terminated UTF-16 string. The API
            // initializes sd only on success and allocates it with LocalAlloc.
            if unsafe {
                ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    sddl,
                    SDDL_REVISION_1,
                    &mut sd,
                    std::ptr::null_mut(),
                )
            } == 0
            {
                return Err(io::Error::last_os_error());
            }
            let mut attrs = SECURITY_ATTRIBUTES {
                nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
                lpSecurityDescriptor: sd,
                bInheritHandle: 0,
            };
            // SAFETY: attrs and its descriptor outlive synchronous creation;
            // the kernel copies the descriptor. Free exactly once on both paths.
            let pipe = unsafe {
                let result = ServerOptions::new()
                    .first_pipe_instance(true)
                    .max_instances(1)
                    .reject_remote_clients(true)
                    .create_with_security_attributes_raw(
                        &name,
                        std::ptr::addr_of_mut!(attrs).cast(),
                    );
                LocalFree(sd);
                result?
            };
            Ok((Self(pipe), name))
        }

        pub async fn accept(self) -> io::Result<NamedPipeServer> {
            self.0.connect().await?;
            Ok(self.0)
        }
    }

    pub async fn connect(name: &str) -> io::Result<NamedPipeClient> {
        if !name.starts_with(r"\\.\pipe\pcs-") {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        ClientOptions::new().open(name)
    }
}
