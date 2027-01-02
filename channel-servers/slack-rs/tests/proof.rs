//! The built server hands its secret over as its first act, on the channel the host
//! gives it. A file of its own: it starts a process, and a fork beside the crate's
//! unit tests would hold a copy of a lock one of them has just let go.

use std::io::Read;
use std::net::TcpListener;
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::process::{Command, Stdio};
use std::time::Duration;

#[test]
fn the_server_hands_one_secret_over_and_closes_its_end() {
    let (mut ours, theirs) = UnixStream::pair().unwrap();
    let fd = theirs.as_raw_fd();
    // Accepts and never answers, so the server stays in its sign-in while it is looked at.
    let slack = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}/api", slack.local_addr().unwrap());
    let mut server = Command::new(env!("CARGO_BIN_EXE_kirocrew-channel-slack"));
    server
        .env_clear()
        .env("CHANNEL_PROOF_FD", fd.to_string())
        .env("CHANNEL_PORT", "1")
        .env("SLACK_BOT_TOKEN", "xoxb-test")
        .env("SLACK_API_BASE", base)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    // SAFETY: fcntl is async-signal-safe, on a descriptor the child inherits.
    unsafe {
        server.pre_exec(move || match libc::fcntl(fd, libc::F_SETFD, 0) {
            0 => Ok(()),
            _ => Err(std::io::Error::last_os_error()),
        });
    }
    let mut child = server.spawn().unwrap();
    drop(theirs);
    ours.set_read_timeout(Some(Duration::from_secs(60)))
        .unwrap();
    let mut got = Vec::new();
    // To the end of the stream: the server closed its copy and still runs.
    let read = ours.read_to_end(&mut got);
    let running = child.try_wait().unwrap().is_none();
    #[cfg(target_os = "linux")]
    let closed = {
        use std::os::unix::fs::MetadataExt;
        // The kernel takes a process that closed itself away from its user.
        // SAFETY: getuid has no preconditions.
        let me = unsafe { libc::getuid() };
        let owner = std::fs::metadata(format!("/proc/{}/environ", child.id())).map(|m| m.uid());
        me == 0 || owner.is_ok_and(|uid| uid != me)
    };
    let _ = child.kill();
    let _ = child.wait();
    read.unwrap();
    assert!(running, "still in its sign-in");
    assert_eq!(got.len(), 32);
    assert_ne!(got, [0; 32]);
    #[cfg(target_os = "linux")]
    assert!(closed, "closed to its user's other processes");
}
