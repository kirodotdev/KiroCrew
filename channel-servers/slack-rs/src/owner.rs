//! One server per state directory, none outliving the host that started it, and
//! state files that never follow a link (the Python `owner.py`).
//!
//! The server runs outside the agents' sandbox, and an agent can write in the data
//! home: a link it plants at a state path must not turn a read, a write or a
//! truncate onto a file it picked. Every open here passes `O_NOFOLLOW`, and a
//! replaced file is a fresh `O_EXCL` temp renamed over it.

use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

/// How often the parent is looked for.
const PARENT_CHECK: Duration = Duration::from_secs(2);

/// *path* opened with *opts*, never through a link at it, owner-only if created.
pub fn open_state(path: &Path, opts: &mut OpenOptions) -> std::io::Result<File> {
    opts.mode(0o600).custom_flags(libc::O_NOFOLLOW).open(path)
}

/// A state file's bytes, refusing a link at *path* (an error, as when missing).
pub fn read_state(path: &Path) -> std::io::Result<Vec<u8>> {
    let mut fh = open_state(path, OpenOptions::new().read(true))?;
    let mut out = Vec::new();
    fh.read_to_end(&mut out)?;
    Ok(out)
}

/// *path* opened to append, owner-only, refusing to follow a link at it.
pub fn open_append(path: &Path) -> std::io::Result<File> {
    open_state(path, OpenOptions::new().create(true).append(true))
}

/// *body* written to a fresh `O_EXCL` temp beside *path*, fsynced, renamed over it:
/// a link planted at the path or at a temp name is replaced, never written through.
pub fn atomic_write(path: &Path, body: &[u8]) -> std::io::Result<()> {
    static SERIAL: AtomicU64 = AtomicU64::new(0);
    let name = path
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_nanos())
        .unwrap_or(0);
    loop {
        let n = SERIAL.fetch_add(1, Ordering::Relaxed);
        let tmp = path.with_file_name(format!(".{name}.{}.{nanos:x}.{n}.tmp", std::process::id()));
        let mut fh = match open_state(&tmp, OpenOptions::new().write(true).create_new(true)) {
            Ok(f) => f,
            // Something is already at that name (a planted link): take another.
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        };
        let done = fh
            .write_all(body)
            .and_then(|()| fh.sync_all())
            .and_then(|()| std::fs::rename(&tmp, path));
        if done.is_err() {
            let _ = std::fs::remove_file(&tmp);
        }
        return done;
    }
}

/// Take the state directory's lock, or `Err` when another server holds it.
///
/// The returned file must stay open: closing it (or exiting) releases the lock.
pub fn hold_state_dir(state_dir: &Path) -> Result<File, String> {
    std::fs::create_dir_all(state_dir).map_err(|e| format!("{}: {e}", state_dir.display()))?;
    let fh = open_state(
        &state_dir.join("server.lock"),
        OpenOptions::new().read(true).create(true).append(true),
    )
    .map_err(|e| format!("{}: {e}", state_dir.display()))?;
    // SAFETY: flock on a descriptor this function owns.
    if unsafe { libc::flock(fh.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        return Err(format!(
            "another channel server holds {}; not starting a second",
            state_dir.display()
        ));
    }
    Ok(fh)
}

/// Exit once the process that started this one is gone.
///
/// *expected* is the host's pid (`CHANNEL_HOST_PID`): a server whose parent is
/// already someone else (the host died while it started) exits at once, before it
/// takes the state-directory lock.
pub fn exit_with_parent(expected: Option<i32>) {
    // SAFETY: getppid has no preconditions.
    let parent = unsafe { libc::getppid() };
    if expected.is_some_and(|p| p != parent) {
        std::process::exit(0);
    }
    std::thread::Builder::new()
        .name("parent-watch".into())
        .spawn(move || {
            loop {
                std::thread::sleep(PARENT_CHECK);
                // SAFETY: as above.
                if unsafe { libc::getppid() } != parent {
                    std::process::exit(0);
                }
            }
        })
        .expect("parent watch thread");
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dir(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("slrs-owner-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn state_writes_never_follow_a_planted_link() {
        let d = dir("link");
        let victim = d.join("victim");
        std::fs::write(&victim, "keep").unwrap();
        let state = d.join("inbox.json");
        std::os::unix::fs::symlink(&victim, &state).unwrap();
        assert!(read_state(&state).is_err(), "a read refuses the link");
        assert!(open_append(&state).is_err(), "an append refuses the link");
        atomic_write(&state, b"{}").unwrap();
        assert_eq!(std::fs::read_to_string(&victim).unwrap(), "keep");
        assert!(!std::fs::symlink_metadata(&state).unwrap().is_symlink());
        assert_eq!(read_state(&state).unwrap(), b"{}");
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn a_second_holder_of_one_state_dir_is_refused() {
        let d = dir("lock");
        let first = hold_state_dir(&d).unwrap();
        assert!(
            hold_state_dir(&d)
                .unwrap_err()
                .contains("another channel server")
        );
        drop(first);
        assert!(hold_state_dir(&d).is_ok());
        let _ = std::fs::remove_dir_all(d);
    }
}
