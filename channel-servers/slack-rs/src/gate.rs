//! Kiro Crew's posture gate kept running, one JSON line per question (the Python
//! `posture.py`), and the two uses this build makes of that one process:
//!
//! * `Posture`: whether the signed-in workspace may be used and, per tool call,
//!   whether a conversation may (real Slack only, as the Python server).
//! * `Scrub`: Kiro Crew's URL and credential scrub of a bot's tool arguments, the
//!   one the Python server imports. This build imports nothing from `kiro_crew`,
//!   so it sends an `{"args": ...}` line to the same gate process
//!   (`channel_host/scrub_gate.py`) instead of starting a second one.
//!
//! No answer, a dead gate or anything but `ok: true` refuses: both fail closed.

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{Map, Value, json};

use crate::files::Gate;

/// The posture leaf that lists the conversations a channel may use.
pub const CONVERSATION_LEAF: &str = "allowed_channel_ids";
/// How long one gate process answers before a fresh one reads the ceiling again.
// shortcut: a policy change reaches a running server within this time, not at once;
// ask the gateway's own composed ceiling if that lag ever matters.
pub const REFRESH: Duration = Duration::from_secs(30);
/// Process environment a gate gets; never a token this server holds.
const BASE_ENV: [&str; 8] = [
    "PATH",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
];

struct Running {
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
    started: Instant,
}

/// One gate command, started with `--serve` and asked a line at a time; a
/// process older than `REFRESH` is replaced, so a policy change is read again.
pub struct LineGate {
    gate: Gate,
    proc: Mutex<Option<Running>>,
}

impl LineGate {
    pub fn new(gate: Gate) -> Arc<Self> {
        Arc::new(LineGate {
            gate,
            proc: Mutex::new(None),
        })
    }

    fn start(&self) -> std::io::Result<Running> {
        let mut cmd = Command::new(&self.gate.argv[0]);
        cmd.args(&self.gate.argv[1..])
            .arg("--serve")
            .env_clear()
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        for k in BASE_ENV {
            if let Ok(v) = std::env::var(k) {
                cmd.env(k, v);
            }
        }
        let env: &HashMap<String, String> = &self.gate.env;
        cmd.envs(env);
        let mut child = cmd.spawn()?;
        let stdin = child.stdin.take().ok_or(std::io::ErrorKind::BrokenPipe)?;
        let stdout = BufReader::new(child.stdout.take().ok_or(std::io::ErrorKind::BrokenPipe)?);
        Ok(Running {
            child,
            stdin,
            stdout,
            started: Instant::now(),
        })
    }

    /// Blocking: one question; `None` when the gate gave no JSON object.
    /// Run it off the async runtime (`spawn_blocking`).
    pub fn ask(&self, request: &Value) -> Option<Value> {
        let mut slot = self.proc.lock().unwrap();
        if let Some(r) = slot.as_mut() {
            let stale = r.started.elapsed() > REFRESH;
            if stale || !matches!(r.child.try_wait(), Ok(None)) {
                let _ = r.child.kill();
                let _ = r.child.wait();
                *slot = None;
            }
        }
        if slot.is_none() {
            *slot = Some(self.start().ok()?);
        }
        let r = slot.as_mut()?;
        let mut answer = String::new();
        let asked = r
            .stdin
            .write_all(format!("{request}\n").as_bytes())
            .and_then(|()| r.stdin.flush())
            .and_then(|()| r.stdout.read_line(&mut answer));
        match asked {
            Ok(n) if n > 0 => serde_json::from_str::<Value>(&answer)
                .ok()
                .filter(Value::is_object),
            _ => {
                if let Some(mut dead) = slot.take() {
                    let _ = dead.child.kill();
                    let _ = dead.child.wait();
                }
                None
            }
        }
    }
}

pub struct Posture {
    gate: Arc<LineGate>,
    /// The workspace and organization ids the token signed in to, once admitted.
    /// Every later question carries them, so a revoked workspace refuses each call.
    account: Mutex<Map<String, Value>>,
}

impl Posture {
    pub fn new(gate: Arc<LineGate>) -> Self {
        Posture {
            gate,
            account: Mutex::new(Map::new()),
        }
    }

    /// Blocking: whether the policy permits these `{leaf: value}` ids.
    pub fn permits(&self, ids: &Map<String, Value>) -> bool {
        self.gate
            .ask(&json!({"ids": ids}))
            .is_some_and(|v| v.get("ok") == Some(&Value::Bool(true)))
    }

    /// Blocking: whether the signed-in workspace may be used; kept when it may.
    pub fn admit_account(&self, ids: Map<String, Value>) -> bool {
        if !self.permits(&ids) {
            return false;
        }
        *self.account.lock().unwrap() = ids;
        true
    }

    /// Blocking: whether the policy lets this channel use *conversation*.
    pub fn conversation(&self, conversation: &str) -> bool {
        let mut ids = self.account.lock().unwrap().clone();
        ids.insert(CONVERSATION_LEAF.into(), json!(conversation));
        self.permits(&ids)
    }

    /// Stop this server once the policy refuses its workspace twice in a row.
    ///
    /// A tool call already asks the workspace each time; this covers what no tool
    /// call asks, the inbound messages. The host's respawn then meets the same
    /// refusal at start, so the server stays down until the policy admits it again.
    // shortcut: polled, so inbound messages may still arrive for up to two periods
    // after a revocation; ask the gate on each inbound event if that matters.
    pub fn exit_when_account_revoked(self: std::sync::Arc<Self>) {
        std::thread::Builder::new()
            .name("posture-account-watch".into())
            .spawn(move || {
                let mut refused = 0;
                loop {
                    std::thread::sleep(REFRESH);
                    let account = self.account.lock().unwrap().clone();
                    refused = if self.permits(&account) {
                        0
                    } else {
                        refused + 1
                    };
                    if refused >= 2 {
                        eprintln!("channel server: the workspace is no longer permitted");
                        std::process::exit(3);
                    }
                }
            })
            .expect("posture watch thread");
    }
}

pub struct Scrub {
    gate: Arc<LineGate>,
}

impl Scrub {
    pub fn new(gate: Arc<LineGate>) -> Self {
        Scrub { gate }
    }

    /// Blocking: *args* with every string scrubbed, or `None` when the scrub
    /// could not run (the call is then refused, never sent unscrubbed).
    pub fn args(&self, args: &Map<String, Value>) -> Option<Map<String, Value>> {
        let v = self.gate.ask(&json!({"args": args}))?;
        if v.get("ok") != Some(&Value::Bool(true)) {
            return None;
        }
        match v.get("args") {
            Some(Value::Object(m)) => Some(m.clone()),
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A gate that answers yes to ids without the leaf `deny`, and echoes args upper-cased.
    fn fake_gate() -> Gate {
        let script = r#"
import json, sys
for line in sys.stdin:
    req = json.loads(line)
    if "args" in req:
        out = {"ok": True, "args": {k: v.upper() for k, v in req["args"].items()}}
    else:
        out = {"ok": "deny" not in req["ids"].values()}
    print(json.dumps(out), flush=True)
"#;
        Gate {
            argv: vec![
                "/usr/bin/env".into(),
                "python3".into(),
                "-c".into(),
                script.into(),
            ],
            env: HashMap::new(),
        }
    }

    #[test]
    fn every_conversation_question_carries_the_admitted_workspace() {
        let p = Posture::new(LineGate::new(fake_gate()));
        let mut ids = Map::new();
        ids.insert("allowed_team_ids".into(), json!("T1"));
        assert!(p.admit_account(ids));
        assert!(p.conversation("C1"));
        assert!(!p.conversation("deny"));
        assert_eq!(p.account.lock().unwrap()["allowed_team_ids"], "T1");
    }

    #[test]
    fn no_gate_answer_refuses() {
        let dead = Gate {
            argv: vec!["/bin/false".into()],
            env: HashMap::new(),
        };
        let line = LineGate::new(dead);
        let p = Posture::new(line.clone());
        assert!(!p.admit_account(Map::new()));
        assert!(Scrub::new(line).args(&Map::new()).is_none());
    }

    #[test]
    fn scrub_and_posture_share_one_gate_process() {
        let line = LineGate::new(fake_gate());
        let (p, s) = (Posture::new(line.clone()), Scrub::new(line.clone()));
        let mut a = Map::new();
        a.insert("text".into(), json!("hi"));
        assert_eq!(s.args(&a).unwrap()["text"], "HI");
        let first = line.proc.lock().unwrap().as_ref().map(|r| r.child.id());
        assert!(p.conversation("C1"));
        let again = line.proc.lock().unwrap().as_ref().map(|r| r.child.id());
        assert_eq!(first, again, "one process answers both");
    }
}
