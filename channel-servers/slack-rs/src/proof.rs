//! The proof that an events answer came from this process: a secret made at start
//! and handed to the host once, and a MAC under it on each answer the host asks it
//! for. The same hand-over and the same MAC as the Python server's
//! (`kirocrew_channel_kit/owner.py`, `kiro_crew.channel_host.shim.frame_mac`).
//!
//! What it covers on each system is in `docs/system-specs/modules/channel-host.md`
//! ("What the proof covers on each system").

use std::fs::File;
use std::io::Write;
use std::os::fd::FromRawFd;

use aws_lc_rs::{hmac, rand};
use serde_json::{Map, Value, json};

/// The environment name of the descriptor the host passed for the secret.
const PROOF_FD_ENV: &str = "CHANNEL_PROOF_FD";
const SECRET_BYTES: usize = 32;
/// The host's per-request nonce, in a poll's or a stream's `_meta`.
const NONCE: &str = "io.kirocrew/nonce";
/// This server's MAC, in a poll result's or a stream notification's `_meta`.
pub const MAC: &str = "io.kirocrew/mac";
/// The `_meta` keys the MAC covers: this server's own (rmcp adds its envelope's).
const OWN_META: &str = "io.kirocrew/";

/// This process's secret, handed to the host; `None` when it may hold none.
///
/// Call it first in `main`: it changes the environment, so no other thread may
/// exist, and the host waits for it. On Linux the process first closes its memory
/// and descriptors to other processes of its user, and makes a secret only when the
/// kernel confirms that; the exec that started this program undid it for a launcher.
/// The secret is written once and the descriptor closed, so nothing this process
/// starts inherits it. It stays in memory: never logged, saved or answered.
pub fn hand_over_secret() -> Option<[u8; SECRET_BYTES]> {
    let raw = std::env::var(PROOF_FD_ENV).ok()?;
    // SAFETY: the caller is single-threaded (above).
    unsafe { std::env::remove_var(PROOF_FD_ENV) };
    let fd: i32 = raw.parse().ok().filter(|fd| *fd > 2)?;
    // SAFETY: the host passed this descriptor to this process alone, and nothing here
    // has used it: this `File` owns it, and closes it on every return below.
    let mut end = unsafe { File::from_raw_fd(fd) };
    if !closed_to_others() {
        return None;
    }
    let mut secret = [0u8; SECRET_BYTES];
    rand::fill(&mut secret).ok()?;
    end.write_all(&secret).ok()?;
    Some(secret)
}

/// Whether this process is closed to its user's other processes, where the system
/// lets a process close itself.
#[cfg(target_os = "linux")]
fn closed_to_others() -> bool {
    // SAFETY: both calls take integers only. Off, then read back: each answers 0.
    unsafe {
        libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
            && libc::prctl(libc::PR_GET_DUMPABLE, 0, 0, 0, 0) == 0
    }
}

/// macOS gives a process no such switch; the spec states what that leaves open.
#[cfg(not(target_os = "linux"))]
fn closed_to_others() -> bool {
    true
}

/// What this server vouches with.
pub struct Proof {
    key: Option<hmac::Key>,
    /// The organization, else the workspace, the token signed in to.
    pub workspace: String,
}

impl Proof {
    pub fn new(secret: Option<[u8; SECRET_BYTES]>, workspace: String) -> Self {
        let key = secret.map(|s| hmac::Key::new(hmac::HMAC_SHA256, &s));
        Proof { key, workspace }
    }

    /// The host's nonce in a request's `_meta`, when this server signs.
    pub fn nonce(&self, meta: &Value) -> Option<String> {
        self.key.as_ref()?;
        let hex = |b: u8| b.is_ascii_digit() || (b'a'..=b'f').contains(&b);
        meta.get(NONCE)?
            .as_str()
            .filter(|n| n.len() == 32 && n.bytes().all(hex))
            .map(String::from)
    }

    /// *body*, a poll's result or a notification's params, with its MAC in `_meta`.
    ///
    /// *n* is 0 for a poll result, else the notification's number in its stream,
    /// from 1. Unchanged when the request carried no *nonce*.
    pub fn sign(&self, nonce: Option<&str>, n: u64, method: &str, mut body: Value) -> Value {
        if let (Some(key), Some(nonce), Some(o)) = (&self.key, nonce, body.as_object_mut()) {
            let text = signed_text(nonce, n, method, o);
            let tag = hmac::sign(key, text.as_bytes());
            let mac: String = tag.as_ref().iter().map(|b| format!("{b:02x}")).collect();
            let meta = o.entry("_meta").or_insert_with(|| json!({}));
            if let Some(meta) = meta.as_object_mut() {
                meta.insert(MAC.into(), Value::String(mac));
            }
        }
        body
    }
}

/// The text under the MAC: `[nonce, n, method, body]` as Python's `json.dumps` writes
/// it with sorted keys, no spaces and ASCII only. Of the body's `_meta` only this
/// server's own keys are in it, without the MAC.
fn signed_text(nonce: &str, n: u64, method: &str, body: &Map<String, Value>) -> String {
    let own: Map<String, Value> = body
        .get("_meta")
        .and_then(Value::as_object)
        .into_iter()
        .flatten()
        .filter(|(k, _)| k.starts_with(OWN_META) && k.as_str() != MAC)
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    let mut plain = body.clone();
    plain.insert("_meta".into(), Value::Object(own));
    let mut out = String::new();
    canonical(&json!([nonce, n, method, plain]), &mut out);
    out
}

fn canonical(v: &Value, out: &mut String) {
    match v {
        Value::String(s) => quoted(s, out),
        Value::Array(a) => {
            out.push('[');
            for (i, item) in a.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                canonical(item, out);
            }
            out.push(']');
        }
        Value::Object(o) => {
            // By code point, as Python sorts: UTF-8 bytes keep that order.
            let mut keys: Vec<&String> = o.keys().collect();
            keys.sort_unstable();
            out.push('{');
            for (i, k) in keys.into_iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                quoted(k, out);
                out.push(':');
                canonical(&o[k], out);
            }
            out.push('}');
        }
        // shortcut: whole numbers only, which is all an events answer holds; Python
        // writes a fraction its own way, so match that before one is ever sent.
        other => out.push_str(&other.to_string()),
    }
}

fn quoted(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            ' '..='~' => out.push(c),
            _ => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    out.push_str(&format!("\\u{unit:04x}"));
                }
            }
        }
    }
    out.push('"');
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The table `test/channel_slack/test_channel_slack_rust_proof.py` checks
    /// against `shim.frame_mac`: both builds sign the same text.
    #[test]
    fn the_mac_is_the_one_the_host_computes() {
        let table: Value = serde_json::from_str(include_str!(
            "../../../test/fixtures/channel_frame_mac.json"
        ))
        .unwrap();
        let secret: Vec<u8> = (0..SECRET_BYTES as u8).collect();
        let proof = Proof::new(Some(secret.try_into().unwrap()), String::new());
        let rows = table.as_array().unwrap();
        assert!(rows.len() >= 5);
        for row in rows {
            let signed = proof.sign(
                row["nonce"].as_str(),
                row["n"].as_u64().unwrap(),
                row["method"].as_str().unwrap(),
                row["body"].clone(),
            );
            assert_eq!(signed["_meta"][MAC], row["mac"], "{}", row["name"]);
        }
    }

    #[test]
    fn nothing_is_signed_without_a_secret_or_the_host_s_nonce() {
        let meta = |nonce: &str| json!({"io.kirocrew/nonce": nonce});
        let good = "0123456789abcdef0123456789abcdef";
        let none = Proof::new(None, String::new());
        assert_eq!(none.nonce(&meta(good)), None);
        let proof = Proof::new(Some([7; SECRET_BYTES]), String::new());
        assert_eq!(proof.nonce(&meta(good)).as_deref(), Some(good));
        for bad in ["", "0123", &good.to_uppercase(), &format!("{good}0")] {
            assert_eq!(proof.nonce(&meta(bad)), None, "{bad}");
        }
        assert_eq!(proof.nonce(&json!({})), None);
        let body = json!({"cursor": "1"});
        assert_eq!(proof.sign(None, 1, "m", body.clone()), body);
        assert_eq!(none.sign(Some(good), 1, "m", body.clone()), body);
    }
}
