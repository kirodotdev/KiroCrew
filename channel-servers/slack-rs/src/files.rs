//! File send and receive, as the Python `files.py`.
//!
//! * Send: Kiro Crew's file_send gate (the host's `CHANNEL_FILE_GATE` command)
//!   decides whether a file may leave and hands back the bytes it checked; only
//!   those bytes are uploaded (`files.getUploadURLExternal`, the upload,
//!   `files.completeUploadExternal`). The path is never read a second time here.
//! * Receive: `files.info`, then a GET with the bot token to Slack's file host
//!   only, redirects refused, into `<work dir>/received/`: both folders opened
//!   without following a link, the file created `O_EXCL|O_NOFOLLOW` relative to
//!   that descriptor and renamed into place there, capped in size. A file is
//!   fetched only when it is shared in a conversation the posture allows.

use std::collections::HashMap;
use std::ffi::CString;
use std::io::Write;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;

use serde_json::{Map, Value, json};
use tokio::io::AsyncWriteExt;

use crate::gate::Posture;
use crate::obj;
use crate::slack::{ApiError, Slack};
use crate::util::{clip, py_str, repr, safe_name};

pub const DEFAULT_MAX_BYTES: u64 = 20_000_000;
const MAX_FILES_PER_MESSAGE: usize = 10;
pub const SLACK_FILE_HOST: &str = "files.slack.com";
const RECEIVED: &str = "received";
const GATE_TIMEOUT: Duration = Duration::from_secs(120);
/// How long an upload waits for Slack to name the message it posted, and the gap
/// between two asks.
const SHARE_WAIT: Duration = Duration::from_secs(5);
const SHARE_POLL: Duration = Duration::from_secs(1);
const GATE_BASE_ENV: [&str; 8] = [
    "PATH",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
];

/// A refusal the bot reads as the tool's error text.
pub enum FileError {
    Refused(String),
    Slack(String),
    Io(String),
}

impl From<ApiError> for FileError {
    fn from(e: ApiError) -> Self {
        FileError::Slack(e.0)
    }
}

fn refused(msg: impl Into<String>) -> FileError {
    FileError::Refused(msg.into())
}

pub struct Gate {
    pub argv: Vec<String>,
    pub env: HashMap<String, String>,
}

/// id, name, mimetype and size of each file on a Slack message, capped.
pub fn file_rows(files: Option<&Value>) -> Vec<Value> {
    let mut out = Vec::new();
    let Some(Value::Array(list)) = files else {
        return out;
    };
    for f in list {
        let Some(o) = f.as_object() else { continue };
        let id = py_str(o.get("id"));
        if id.is_empty() || o.get("mode").and_then(Value::as_str) == Some("tombstone") {
            continue;
        }
        let name = {
            let n = py_str(o.get("name"));
            if n.is_empty() {
                py_str(o.get("title"))
            } else {
                n
            }
        };
        let size = match o.get("size") {
            Some(Value::Number(n)) => n.as_i64().unwrap_or(n.as_f64().unwrap_or(0.0) as i64),
            Some(Value::String(s)) => s.parse().unwrap_or(0),
            _ => 0,
        };
        out.push(json!({
            "id": clip(&id, 60),
            "name": clip(&name, 200),
            "mimetype": clip(&py_str(o.get("mimetype")), 100),
            "size": size,
        }));
        if out.len() == MAX_FILES_PER_MESSAGE {
            break;
        }
    }
    out
}

/// The text the model reads under the message, one line per file.
pub fn files_line(rows: &[Value]) -> String {
    rows.iter()
        .map(|r| {
            let mt = r["mimetype"].as_str().unwrap_or("");
            format!(
                "\n(file) {} {} {} {} bytes",
                r["id"].as_str().unwrap_or(""),
                safe_name(r["name"].as_str().unwrap_or("")),
                if mt.is_empty() { "?" } else { mt },
                r["size"]
            )
        })
        .collect()
}

/// `CHANNEL_WORK_DIRS`: JSON `{bot: absolute work dir}`.
pub fn work_dirs(raw: &str) -> Result<HashMap<String, PathBuf>, String> {
    let v: Value = serde_json::from_str(if raw.is_empty() { "{}" } else { raw })
        .map_err(|e| format!("CHANNEL_WORK_DIRS: {e}"))?;
    let bad = || "CHANNEL_WORK_DIRS must be a JSON object of absolute paths".to_string();
    let obj = v.as_object().ok_or_else(bad)?;
    let mut out = HashMap::new();
    for (bot, p) in obj {
        let p = PathBuf::from(py_str(Some(p)));
        if !p.is_absolute() {
            return Err(bad());
        }
        out.insert(bot.clone(), p);
    }
    Ok(out)
}

/// `CHANNEL_FILE_GATE`: JSON `{argv, env}`. `None` when unset.
pub fn file_gate(raw: &str) -> Result<Option<Gate>, String> {
    if raw.is_empty() {
        return Ok(None);
    }
    let bad = || "CHANNEL_FILE_GATE must be {argv: [absolute command, ...], env: {}}".to_string();
    let v: Value = serde_json::from_str(raw).map_err(|e| format!("CHANNEL_FILE_GATE: {e}"))?;
    let argv: Vec<String> = v
        .get("argv")
        .and_then(Value::as_array)
        .filter(|a| !a.is_empty())
        .and_then(|a| a.iter().map(|x| x.as_str().map(String::from)).collect())
        .ok_or_else(bad)?;
    if !Path::new(&argv[0]).is_absolute() {
        return Err(bad());
    }
    let env_v = v.get("env").cloned().unwrap_or(json!({}));
    let env: HashMap<String, String> = env_v
        .as_object()
        .and_then(|m| {
            m.iter()
                .map(|(k, x)| x.as_str().map(|s| (k.clone(), s.to_string())))
                .collect()
        })
        .ok_or_else(bad)?;
    Ok(Some(Gate { argv, env }))
}

/// Kiro Crew's file_send gate on *target*: the path it resolved and the bytes it checked.
async fn gated_read(
    gate: &Gate,
    bot: &str,
    target: &Path,
    max_bytes: u64,
) -> Result<(PathBuf, Vec<u8>), FileError> {
    let fname = target
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let request =
        json!({"path": target.to_string_lossy(), "filename": safe_name(&fname), "bot": bot});
    // shortcut: one gate process per upload (about 3 s of imports); keep one warm
    // gate process per server if bots upload often.
    let mut cmd = tokio::process::Command::new(&gate.argv[0]);
    cmd.args(&gate.argv[1..])
        .env_clear()
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true);
    // Only the plain process env: never a token this server may still hold.
    for k in GATE_BASE_ENV {
        if let Ok(v) = std::env::var(k) {
            cmd.env(k, v);
        }
    }
    cmd.envs(&gate.env);
    let cant = |e: &str| refused(format!("the file check could not run: {e}"));
    let mut child = cmd.spawn().map_err(|_| cant("OSError"))?;
    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(request.to_string().as_bytes()).await;
    }
    let done = match tokio::time::timeout(GATE_TIMEOUT, child.wait_with_output()).await {
        Ok(Ok(o)) => o,
        Ok(Err(_)) => return Err(cant("OSError")),
        Err(_) => return Err(cant("TimeoutExpired")),
    };
    let out = done.stdout;
    let (head, raw) = match out.iter().position(|b| *b == b'\n') {
        Some(i) => (&out[..i], out[i + 1..].to_vec()),
        None => (&out[..], Vec::new()),
    };
    let verdict: Option<Value> = if done.status.success() {
        serde_json::from_slice(head).ok().filter(Value::is_object)
    } else {
        None
    };
    let Some(verdict) = verdict else {
        return Err(refused("the file check could not run"));
    };
    if verdict.get("ok").and_then(Value::as_bool) != Some(true) {
        let none = |v: Option<&Value>| match v {
            None | Some(Value::Null) => "None".to_string(),
            some => py_str(some),
        };
        return Err(refused(format!(
            "refused by the file check: {}: {}",
            none(verdict.get("code")),
            none(verdict.get("error"))
        )));
    }
    if verdict.get("size").and_then(Value::as_u64) != Some(raw.len() as u64) {
        return Err(refused("the file check returned a short read"));
    }
    if raw.len() as u64 > max_bytes {
        return Err(refused(format!(
            "file too large: {} bytes, at most {max_bytes}",
            raw.len()
        )));
    }
    Ok((PathBuf::from(py_str(verdict.get("path"))), raw))
}

/// The id of the message that posted *file* in *conversation* (and *thread_id*).
///
/// `shares` is `{"public" | "private": {conversation: [{ts, thread_ts?}]}}`. A new
/// file's first post there is the upload's own; a later one is a person's re-share.
fn share_ts(file: &Value, conversation: &str, thread_id: &str) -> Option<String> {
    file.get("shares")?
        .as_object()?
        .values()
        .filter_map(|by_conversation| by_conversation.get(conversation)?.as_array())
        .flatten()
        .filter_map(|row| {
            let ts = py_str(row.get("ts"));
            let thread = py_str(row.get("thread_ts"));
            // A top-level post with replies carries its own ts as thread_ts.
            let top = thread.is_empty() || thread == ts;
            let ours = if thread_id.is_empty() {
                top
            } else {
                thread == thread_id
            };
            (ours && !ts.is_empty()).then_some(ts)
        })
        .min()
}

/// Ask `files.info` for the upload's message id; `None` after `SHARE_WAIT`.
///
/// Slack posts the message after `files.completeUploadExternal` has answered, so
/// `shares` comes late. The file is already up: a failure here, a 429 included, only
/// ends the wait.
async fn wait_share_ts(
    slack: &Slack,
    file_id: &str,
    conversation: &str,
    thread_id: &str,
) -> Option<String> {
    let slack = slack.no_rate_wait();
    tokio::time::timeout(SHARE_WAIT, async {
        loop {
            let r = slack
                .call("files.info", obj! {"file" => file_id})
                .await
                .ok()?;
            if let Some(ts) = share_ts(&r["file"], conversation, thread_id) {
                return Some(ts);
            }
            tokio::time::sleep(SHARE_POLL).await;
        }
    })
    .await
    .ok()
    .flatten()
}

#[allow(clippy::too_many_arguments)]
pub async fn upload(
    slack: &Slack,
    gate: &Gate,
    bot: &str,
    work_dir: &Path,
    max_bytes: u64,
    conversation: &str,
    path: &str,
    thread_id: &str,
    title: &str,
    comment: &str,
) -> Result<Value, FileError> {
    // A relative path is the bot's own work dir's; the gate decides what may leave.
    let target = work_dir.join(path);
    let (_resolved, data) = gated_read(gate, bot, &target, max_bytes).await?;
    // The name the gate checked (`gated_read` sends it), never the resolved one: a
    // link would otherwise post a name, and a type, the gate never saw.
    let name = safe_name(
        &target
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default(),
    );
    let size = data.len();
    let url_r = slack
        .call(
            "files.getUploadURLExternal",
            obj! {"filename" => name, "length" => size},
        )
        .await?;
    let upload_url = py_str(url_r.get("upload_url"));
    let file_id = py_str(url_r.get("file_id"));
    let status = slack.put_upload(&upload_url, data).await?;
    if status != 200 {
        return Err(FileError::Slack(format!(
            "upload failed (status: {status})"
        )));
    }
    let the_title = if title.is_empty() { &name } else { title };
    let mut body: Map<String, Value> = obj! {
        "files" => json!([{"id": file_id, "title": the_title}]).to_string(),
        "channel_id" => conversation,
    };
    if !comment.is_empty() {
        body.insert("initial_comment".into(), json!(comment));
    }
    if !thread_id.is_empty() {
        body.insert("thread_ts".into(), json!(thread_id));
    }
    let done = slack.call("files.completeUploadExternal", body).await?;
    let f = done
        .get("files")
        .and_then(|f| f.get(0))
        .cloned()
        .unwrap_or(json!({}));
    let got_name = py_str(f.get("name"));
    let message_id = match share_ts(&f, conversation, thread_id) {
        Some(ts) => Some(ts),
        None => wait_share_ts(slack, &file_id, conversation, thread_id).await,
    };
    Ok(json!({
        "file_id": f.get("id").cloned().unwrap_or(Value::Null),
        "message_id": message_id,
        "name": if got_name.is_empty() { name } else { got_name },
        "size": size,
        "conversation": conversation,
        "thread_id": thread_id,
    }))
}

fn is_file_id(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() >= 3
        && b.len() <= 41
        && b[0] == b'F'
        && b[1..]
            .iter()
            .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit())
}

/// `received/` under the bot's work dir, opened with neither level followed as a link.
///
/// The work dir's own path is the host's (`CHANNEL_WORK_DIRS`); the bot can write
/// inside it, so the work dir and `received/` must not be links it put there, or a
/// write would land wherever they point. Every later write is relative to this
/// descriptor, so swapping either folder after the check cannot move it.
fn received_dir(folder: &Path) -> Result<OwnedFd, FileError> {
    std::fs::create_dir_all(folder).map_err(|e| FileError::Io(e.kind().to_string()))?;
    let flags = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
    let path = cstr(folder.as_os_str().as_bytes())?;
    // SAFETY: a plain open of a NUL-terminated path; the fd is owned below.
    let root = unsafe { libc::open(path.as_ptr(), flags) };
    if root < 0 {
        return Err(refused(format!(
            "the work dir is not a plain folder: {}",
            std::io::Error::last_os_error()
        )));
    }
    // SAFETY: `root` is a fresh descriptor nothing else owns.
    let root = unsafe { OwnedFd::from_raw_fd(root) };
    let name = cstr(RECEIVED.as_bytes())?;
    // SAFETY: mkdirat/openat relative to a descriptor this function owns.
    let made = unsafe { libc::mkdirat(root.as_raw_fd(), name.as_ptr(), 0o700) };
    if made != 0 && std::io::Error::last_os_error().kind() != std::io::ErrorKind::AlreadyExists {
        return Err(refused(format!(
            "the received folder is not a plain folder: {}",
            std::io::Error::last_os_error()
        )));
    }
    // SAFETY: as above.
    let fd = unsafe { libc::openat(root.as_raw_fd(), name.as_ptr(), flags) };
    if fd < 0 {
        return Err(refused(format!(
            "the received folder is not a plain folder: {}",
            std::io::Error::last_os_error()
        )));
    }
    // SAFETY: a fresh descriptor nothing else owns.
    Ok(unsafe { OwnedFd::from_raw_fd(fd) })
}

fn cstr(b: &[u8]) -> Result<CString, FileError> {
    CString::new(b).map_err(|_| refused("a path holds a NUL byte"))
}

fn unlink_at(dir: &OwnedFd, name: &CString) {
    // SAFETY: unlinkat relative to an owned descriptor; a missing name is fine.
    unsafe {
        libc::unlinkat(dir.as_raw_fd(), name.as_ptr(), 0);
    }
}

#[allow(clippy::too_many_arguments)]
pub async fn download(
    slack: &Slack,
    token: &str,
    folder: &Path,
    max_bytes: u64,
    file_id: &str,
    allow_hosts: &[String],
    posture: Option<&Arc<Posture>>,
) -> Result<Value, FileError> {
    if !is_file_id(file_id) {
        return Err(refused(format!("not a Slack file id: {}", repr(file_id))));
    }
    let r = slack.call("files.info", obj! {"file" => file_id}).await?;
    let info = r.get("file").cloned().unwrap_or(json!({}));
    if let Some(p) = posture {
        let shared: Vec<String> = ["channels", "groups", "ims"]
            .iter()
            .flat_map(|k| {
                info.get(*k)
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default()
            })
            .map(|c| py_str(Some(&c)))
            .collect();
        let p = p.clone();
        let ok = tokio::task::spawn_blocking(move || shared.iter().any(|c| p.conversation(c)))
            .await
            .unwrap_or(false);
        if !ok {
            // A file is fetched only when it is shared in a conversation the
            // policy's posture lets this channel use.
            return Err(refused(
                "this file is not in a conversation the policy allows",
            ));
        }
    }
    let size = info.get("size").and_then(Value::as_u64).unwrap_or(0);
    if size > max_bytes {
        return Err(refused(format!(
            "file too large: {size} bytes, at most {max_bytes}"
        )));
    }
    let url_s = {
        let d = py_str(info.get("url_private_download"));
        if d.is_empty() {
            py_str(info.get("url_private"))
        } else {
            d
        }
    };
    let parsed = url::Url::parse(&url_s).ok();
    let host = parsed
        .as_ref()
        .and_then(|u| u.host_str().map(|h| h.trim_matches(['[', ']']).to_string()));
    let scheme = parsed
        .as_ref()
        .map(|u| u.scheme().to_string())
        .unwrap_or_default();
    let host_ok = host.as_ref().is_some_and(|h| allow_hosts.contains(h));
    if !host_ok || !(scheme == "https" || scheme == "http") {
        let shown = host.map(|h| repr(&h)).unwrap_or_else(|| "None".into());
        return Err(refused(format!("refusing to fetch a file from {shown}")));
    }
    if scheme == "http" && !matches!(host.as_deref(), Some("127.0.0.1" | "localhost")) {
        return Err(refused("refusing a plain http file URL"));
    }
    // The name is the one built here, never one read back through a link.
    let name = format!("{file_id}-{}", safe_name(&py_str(info.get("name"))));
    let dest = folder.join(RECEIVED).join(&name);
    // Each request stages under its own name, so two downloads of one file never
    // touch each other's unfinished bytes.
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let part = cstr(format!("{name}.{nanos:x}.{}.part", std::process::id()).as_bytes())?;
    let dest_c = cstr(name.as_bytes())?;
    let dir = received_dir(folder)?;
    unlink_at(&dir, &part); // a link the bot left here is removed, never followed
    let got = fetch_to(&dir, &part, &url_s, token, max_bytes).await;
    let got = match got {
        Ok(n) => n,
        Err(e) => {
            unlink_at(&dir, &part);
            return Err(e);
        }
    };
    // SAFETY: renameat within one owned directory descriptor.
    let moved = unsafe {
        libc::renameat(
            dir.as_raw_fd(),
            part.as_ptr(),
            dir.as_raw_fd(),
            dest_c.as_ptr(),
        )
    };
    if moved != 0 {
        let e = std::io::Error::last_os_error();
        unlink_at(&dir, &part);
        return Err(FileError::Io(e.kind().to_string()));
    }
    Ok(json!({
        "file_id": file_id,
        "path": dest.to_string_lossy(),
        "name": name,
        "mimetype": py_str(info.get("mimetype")),
        "size": got,
    }))
}

async fn fetch_to(
    dir: &OwnedFd,
    part: &CString,
    url: &str,
    token: &str,
    max_bytes: u64,
) -> Result<u64, FileError> {
    let flags = libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW | libc::O_CLOEXEC;
    // SAFETY: openat relative to an owned descriptor; the fd is owned below.
    let fd = unsafe { libc::openat(dir.as_raw_fd(), part.as_ptr(), flags, 0o600 as libc::c_uint) };
    if fd < 0 {
        return Err(FileError::Io(
            std::io::Error::last_os_error().kind().to_string(),
        ));
    }
    // SAFETY: a fresh descriptor nothing else owns.
    let mut fh = std::fs::File::from(unsafe { OwnedFd::from_raw_fd(fd) });
    // A fresh client with redirects off: the token goes to this one URL only.
    let http = crate::slack::http_client(60, 0);
    let fail = |e: &str| FileError::Io(e.to_string());
    let mut resp = http
        .get(url)
        .header(reqwest::header::AUTHORIZATION, format!("Bearer {token}"))
        .send()
        .await
        .map_err(|_| fail("URLError"))?;
    if !resp.status().is_success() {
        return Err(fail("HTTPError"));
    }
    let mut got: u64 = 0;
    while let Some(chunk) = resp.chunk().await.map_err(|_| fail("URLError"))? {
        got += chunk.len() as u64;
        if got > max_bytes {
            return Err(refused(format!(
                "file too large: more than {max_bytes} bytes"
            )));
        }
        fh.write_all(&chunk)
            .map_err(|e| FileError::Io(e.kind().to_string()))?;
    }
    Ok(got)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn share_ts_is_the_post_in_the_conversation_and_thread_asked_for() {
        let file = json!({"shares": {
            "public": {
                "C1": [
                    {"ts": "30.000001"},
                    {"ts": "20.000001", "thread_ts": "10.000001"},
                    {"ts": "25.000001", "thread_ts": "25.000001"},
                ],
                "C2": [{"ts": "5.000001"}],
            },
            "private": {"D1": [{"ts": "7.000001"}]},
        }});
        let at = |c: &str, t: &str| share_ts(&file, c, t);
        assert_eq!(at("C1", "").as_deref(), Some("25.000001"));
        assert_eq!(at("C1", "10.000001").as_deref(), Some("20.000001"));
        assert_eq!(at("D1", "").as_deref(), Some("7.000001"));
        assert_eq!(at("C1", "11.000001"), None);
        assert_eq!(at("C3", ""), None);
        assert_eq!(share_ts(&json!({"id": "F1"}), "C1", ""), None);
        assert_eq!(share_ts(&json!({"shares": []}), "C1", ""), None);
    }

    #[test]
    fn a_work_dir_or_received_folder_that_is_a_link_is_refused() {
        let d = std::env::temp_dir().join(format!("slrs-files-link-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        let elsewhere = d.join("elsewhere");
        std::fs::create_dir_all(&elsewhere).unwrap();
        let linked_root = d.join("work-link");
        std::os::unix::fs::symlink(&elsewhere, &linked_root).unwrap();
        assert!(received_dir(&linked_root).is_err());
        let work = d.join("work");
        std::fs::create_dir_all(&work).unwrap();
        std::os::unix::fs::symlink(&elsewhere, work.join(RECEIVED)).unwrap();
        assert!(received_dir(&work).is_err());
        let plain = d.join("plain");
        assert!(received_dir(&plain).is_ok());
        assert!(plain.join(RECEIVED).is_dir());
        let _ = std::fs::remove_dir_all(d);
    }
}
