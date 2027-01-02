//! Real Slack inbound: Socket Mode envelopes -> a durable journal -> the inbox.
//!
//! Same rules and the same files (`socket-journal.jsonl` and its `.marks`) as the
//! Python `socket_feed.py`, so either build takes over the other's state: each
//! envelope becomes one row with the next sequence number, is appended and
//! fsynced, and only then acked to Slack. A row key already held is dropped
//! (Slack retries, a mention arriving as both `message` and `app_mention`,
//! backfill). An envelope from a workspace other than the token's is acked and
//! dropped. On every `hello` the feed reads `conversations.history` and
//! `conversations.replies` after its marks, each start saved as a gap before the
//! first read and cleared only once its range is journaled.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::io::{Read, Seek, Write};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use serde_json::{Map, Value, json};
use tokio::sync::Notify;
use tokio_tungstenite::tungstenite::Message;

use crate::files::file_rows;
use crate::names::{LOOKUP_WAIT, Names, user_label};
use crate::obj;
use crate::owner::{atomic_write, open_append, open_state, read_state};
use crate::slack::Slack;
use crate::util::{as_f64, log, now_s, py_str, truthy};

const SAID: [&str; 5] = [
    "",
    "thread_broadcast",
    "file_share",
    "bot_message",
    "me_message",
];
const EVENT_STOPPED: &str = "agent_session_stopped";
const EVENT_TITLE: &str = "agent_session_title_changed";
/// Journal rows kept after a compaction, for the key check and the backfill marks.
const KEEP_ROWS: usize = 5_000;
/// Compact once the journal holds this many rows.
const COMPACT_AT: usize = 10_000;
/// Backfill reads at most this many messages per conversation per connect.
// shortcut: a gap longer than this is held, not filled: nothing is taken, so the
// mark does not move and nothing is skipped, and the log says backfill_cut. Raise
// it, or keep a durable page position, if outages that long must self-heal.
const BACKFILL_MAX: usize = 10_000;
/// How far before a hello the backfill mark may sit, for clock skew with Slack.
const CLOCK_SKEW_S: f64 = 5.0;
/// Threads (and roots, which may get a first reply) whose replies are re-read on
/// connect, most recently active first. Each costs one conversations.replies call.
// shortcut: Slack has no "replies since" call, so a thread pushed out of this set
// by newer activity is not re-read; the log says backfill_thread_dropped. Raise
// it, or keep a durable per-thread mark file, if bots work in more threads at once.
const BACKFILL_THREADS: usize = 200;
/// Conversation kinds listed for the start window. Private channels and group DMs
/// need groups:read / mpim:read, which the app may not hold.
const SEED_TYPES: &str = "public_channel,im";
const PING_EVERY: Duration = Duration::from_secs(10);
const SILENT_LIMIT: Duration = Duration::from_secs(30);

type Where = (String, String);

fn s(v: Option<&Value>) -> String {
    py_str(v)
}

fn f(ts: &str) -> f64 {
    ts.trim().parse().unwrap_or(0.0)
}

/// The workspace a Socket Mode envelope came from ("" when it names none).
fn envelope_team(kind: &str, payload: &Value) -> String {
    if kind == "interactive" {
        return s(payload.pointer("/team/id"));
    }
    let t = s(payload.get("team_id"));
    if t.is_empty() {
        s(payload.pointer("/event/team"))
    } else {
        t
    }
}

/// The Slack `channel_type` (channel, group, mpim, im) of a conversation object.
fn conversation_kind(conv: &Value) -> &'static str {
    if truthy(conv.get("is_im")) {
        "im"
    } else if truthy(conv.get("is_mpim")) {
        "mpim"
    } else if truthy(conv.get("is_private")) || truthy(conv.get("is_group")) {
        "group"
    } else if truthy(conv.get("is_channel")) {
        "channel"
    } else {
        ""
    }
}

/// A direct message (Slack ids start with `D`): `message.im` brings every one.
fn is_dm(conversation: &str) -> bool {
    conversation.starts_with('D')
}

/// An insertion-ordered map, oldest first, small enough to search linearly.
#[derive(Default, Clone)]
struct Ordered(Vec<(Where, String)>);

impl Ordered {
    fn get(&self, k: &Where) -> Option<&String> {
        self.0.iter().find(|(w, _)| w == k).map(|(_, v)| v)
    }
    fn contains(&self, k: &Where) -> bool {
        self.get(k).is_some()
    }
    fn pop(&mut self, k: &Where) -> Option<String> {
        let i = self.0.iter().position(|(w, _)| w == k)?;
        Some(self.0.remove(i).1)
    }
    /// Set *k*, keeping its place when it is already there.
    fn set(&mut self, k: Where, v: String) {
        match self.0.iter_mut().find(|(w, _)| *w == k) {
            Some(slot) => slot.1 = v,
            None => self.0.push((k, v)),
        }
    }
    fn setdefault(&mut self, k: Where, v: String) {
        if !self.contains(&k) {
            self.0.push((k, v));
        }
    }
}

/// Drop a last line a crash cut mid-write, so the next append starts a fresh line.
///
/// That line's envelope was never acked (the ack follows the fsync), so Slack sends
/// it again. Left in place, the next row would be glued onto it and lost on replay.
fn cut_torn_tail(journal: &std::path::Path) -> std::io::Result<()> {
    let mut fh = open_state(journal, std::fs::OpenOptions::new().read(true).write(true))?;
    let mut data = Vec::new();
    fh.read_to_end(&mut data)?;
    if data.is_empty() || data.ends_with(b"\n") {
        return Ok(());
    }
    let keep = data.iter().rposition(|b| *b == b'\n').map_or(0, |i| i + 1);
    fh.set_len(keep as u64)?;
    fh.seek(std::io::SeekFrom::Start(keep as u64))?;
    fh.sync_all()
}

/// (key, inbox message) for a Slack event, or None when it is not delivered.
pub fn message_update(ev: &Value, bot_user: &str) -> Option<(String, Value)> {
    let kind = ev.get("type").and_then(Value::as_str).unwrap_or("");
    if kind == "reaction_added" {
        let item = ev.get("item").cloned().unwrap_or(json!({}));
        if item.get("type").and_then(Value::as_str) != Some("message") {
            return None;
        }
        let user = s(ev.get("user"));
        let name = s(ev.get("reaction"));
        let key = format!("reaction:{}:{user}:{name}", s(ev.get("event_ts")));
        let msg = json!({
            "kind": "reaction",
            "key": key,
            "message_id": item.get("ts"),
            "conversation": item.get("channel"),
            "user": user,
            "text": format!("(reaction) :{name}: on message {}", s(item.get("ts"))),
            "thread": null,
            "mentions_bot": false,
            "ts": as_f64(ev.get("event_ts")),
        });
        return Some((key, msg));
    }
    if kind == EVENT_STOPPED || kind == EVENT_TITLE {
        let channel = s(ev.get("channel"));
        let thread = s(ev.get("thread_ts"));
        if channel.is_empty() {
            return None;
        }
        let title = s(ev.get("title")).trim().to_string();
        let stopped = kind == EVENT_STOPPED;
        let key = format!("{kind}:{channel}:{thread}:{}", s(ev.get("event_ts")));
        let msg = json!({
            "kind": if stopped { "stop" } else { "title" },
            "key": key,
            "message_id": if thread.is_empty() { s(ev.get("event_ts")) } else { thread.clone() },
            "conversation": channel,
            "user": s(ev.get("user")),
            "text": if stopped { "(stop) the person pressed Stop".to_string() } else { format!("(title) {title}") },
            "value": if stopped { String::new() } else { title },
            "thread": if thread.is_empty() { Value::Null } else { json!(thread) },
            "mentions_bot": false,
            "ts": as_f64(ev.get("event_ts")),
        });
        return Some((key, msg));
    }
    if kind != "message" && kind != "app_mention" {
        return None;
    }
    let subtype = s(ev.get("subtype"));
    let hidden = ev
        .get("hidden")
        .is_some_and(|h| h.as_bool() != Some(false) && !h.is_null());
    if !SAID.contains(&subtype.as_str()) || hidden {
        return None;
    }
    let channel = s(ev.get("channel"));
    let ts = s(ev.get("ts"));
    if channel.is_empty() || ts.is_empty() {
        return None;
    }
    let text = s(ev.get("text"));
    let thread = s(ev.get("thread_ts"));
    let user = {
        let u = s(ev.get("user"));
        if u.is_empty() { s(ev.get("bot_id")) } else { u }
    };
    let key = format!("message:{channel}:{ts}");
    // Another app's or bot's post, a post an app made under a person's own id
    // included (it carries the app's id or profile), and Slackbot's own.
    // `"*"` hears it too; the gateway bounds how many in a row a thread
    // takes, so two bots on "*" cannot answer each other without end.
    let is_bot = ["bot_id", "app_id", "bot_profile"]
        .iter()
        .any(|k| truthy(ev.get(*k)))
        || subtype == "bot_message"
        || user == "USLACKBOT";
    let mut msg = json!({
        "kind": "message",
        "key": key,
        "message_id": ts,
        "conversation": channel,
        "user": user,
        "is_bot": is_bot,
        "mentions_bot": !bot_user.is_empty() && text.contains(&format!("<@{bot_user}>")),
        "text": text,
        "thread": if !thread.is_empty() && thread != ts { json!(thread) } else { Value::Null },
        "ts": ts.parse::<f64>().unwrap_or(0.0),
        "files": file_rows(ev.get("files")),
    });
    // A person's message carries its author's profile, and a bot's its bot profile:
    // the name needs no lookup (and no users:read scope) then.
    let named = match ev.get("user_profile") {
        Some(p) => user_label(p),
        None => String::new(),
    };
    let named = if named.is_empty() {
        ev.pointer("/bot_profile/name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string()
    } else {
        named
    };
    if !named.is_empty() {
        msg["user_name"] = json!(named);
    }
    Some((key, msg))
}

/// One row per action of a `block_actions` payload: the raw ids, no meaning.
pub fn interactive_updates(payload: &Value) -> Vec<(String, Value)> {
    if payload.get("type").and_then(Value::as_str) != Some("block_actions") {
        return Vec::new();
    }
    let user = s(payload.pointer("/user/id"));
    let container = payload.get("container").cloned().unwrap_or(json!({}));
    let channel = {
        let c = s(payload.pointer("/channel/id"));
        if c.is_empty() {
            s(container.get("channel_id"))
        } else {
            c
        }
    };
    let message = payload.get("message").cloned().unwrap_or(json!({}));
    let ts = {
        let t = s(container.get("message_ts"));
        if t.is_empty() {
            s(message.get("ts"))
        } else {
            t
        }
    };
    let thread = s(message.get("thread_ts"));
    let mut out = Vec::new();
    for act in payload
        .get("actions")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default()
    {
        let action_id = s(act.get("action_id"));
        let mut value = act.get("value").cloned().unwrap_or(Value::Null);
        if value.is_null()
            && let Some(sel) = act.get("selected_option").filter(|v| !v.is_null())
        {
            value = sel.get("value").cloned().unwrap_or(Value::Null);
        }
        let value_s = s(Some(&value));
        let key = format!(
            "interactive:{}:{action_id}:{}",
            s(payload.get("trigger_id")),
            s(act.get("action_ts"))
        );
        let msg = json!({
            "kind": "interactive",
            "key": key,
            "message_id": ts,
            "conversation": channel,
            "user": user,
            "text": format!("(button) {action_id} {value_s}").trim().to_string(),
            "action_id": action_id,
            "value": value_s,
            "thread": if !thread.is_empty() && thread != ts { json!(thread) } else { Value::Null },
            "mentions_bot": false,
            "ts": as_f64(act.get("action_ts")),
        });
        out.push((key, msg));
    }
    out
}

struct Journal {
    rows: Vec<Value>,
    keys: HashSet<String>,
    /// conversation id -> newest top-level ts held, the backfill start point.
    latest: HashMap<String, String>,
    /// (conversation, thread ts) -> newest reply ts held, most recent thread last.
    latest_thread: Ordered,
    /// The marks as of the last compaction, for rows it dropped. A live arrival
    /// moves `latest` but never these, so a reconnect still starts a quiet
    /// conversation from its last journaled message.
    kept: HashMap<String, String>,
    kept_threads: Ordered,
    /// Gaps a backfill has not read yet (in flight, an API error, a cut): where
    /// each must start next time. A live arrival moves the marks above, never these.
    gaps: HashMap<Where, String>,
    /// The conversation kinds whose every message the app's subscription brings,
    /// learned from live `message` events, and the kind of each conversation seen.
    /// Until a kind is learned, a backfill takes from a conversation of it only
    /// what mentions the bot, as an `app_mention`-only subscription delivers.
    full_types: BTreeSet<String>,
    conv_types: HashMap<String, String>,
    /// Quiet while the journal loads: its old roots are dropped from the thread
    /// set as a matter of course, not lost by this run.
    loading: bool,
    /// The rows this process read from Slack itself (`SocketFeed::take`: off the
    /// socket, or Slack's history on a backfill), by `update_id`, until the inbox has
    /// them. Kept here only: a row loaded from the journal file is not one.
    live: HashSet<i64>,
    seq: i64,
}

impl Journal {
    fn remember(&mut self, row: Value) {
        if let Some(k) = row.get("key").and_then(Value::as_str) {
            self.keys.insert(k.to_string());
        }
        let m = &row["message"];
        if s(m.get("key")).starts_with("message:") {
            let conv = s(m.get("conversation"));
            let ts = s(m.get("message_id"));
            let thread = s(m.get("thread"));
            if !thread.is_empty() {
                // A thread reply is not in conversations.history; its thread is read
                // with conversations.replies instead.
                let at = (conv, thread);
                let old = self.latest_thread.pop(&at).unwrap_or_else(|| "0".into());
                let keep = if f(&ts) > f(&old) { ts } else { old };
                self.latest_thread.set(at, keep);
            } else {
                if f(&ts) > self.latest.get(&conv).map_or(0.0, |t| f(t)) {
                    self.latest.insert(conv.clone(), ts.clone());
                }
                // A root may get its first reply while no socket is open, and a
                // reply is not in conversations.history: track the root as a thread.
                self.latest_thread.setdefault((conv, ts.clone()), ts);
            }
            self.trim_threads();
        }
        self.rows.push(row);
    }

    fn trim_threads(&mut self) {
        while self.latest_thread.0.len() > BACKFILL_THREADS {
            let ((conv, thread), _) = self.latest_thread.0.remove(0);
            if !self.loading {
                log(
                    "backfill_thread_dropped",
                    json!({"conversation": conv, "thread": thread}),
                );
            }
        }
    }

    /// The newest `ts` per conversation and per thread among rows older than *cutoff*.
    ///
    /// A row this connection brought live is newer than its hello, so it cannot move
    /// a mark past a message sent while no socket was open. A conversation whose
    /// rows were all compacted away falls back to its kept mark, capped at *cutoff*,
    /// and one known only from rows newer than *cutoff* is read from *cutoff* on.
    fn marks_before(&self, cutoff: f64) -> (HashMap<String, String>, Ordered) {
        let mut marks: HashMap<String, String> = HashMap::new();
        let mut threads = Ordered::default();
        for row in &self.rows {
            let m = &row["message"];
            if !s(m.get("key")).starts_with("message:") {
                continue;
            }
            let ts = s(m.get("message_id"));
            if f(&ts) >= cutoff {
                continue;
            }
            let conv = s(m.get("conversation"));
            let thread = s(m.get("thread"));
            if thread.is_empty() {
                if f(&ts) > marks.get(&conv).map_or(0.0, |t| f(t)) {
                    marks.insert(conv.clone(), ts.clone());
                }
                threads.setdefault((conv, ts.clone()), ts); // a root with no reply seen yet
            } else {
                let at = (conv, thread);
                if f(&ts) > threads.get(&at).map_or(0.0, |t| f(t)) {
                    threads.set(at, ts);
                }
            }
        }
        let cap = format!("{cutoff:.6}");
        for (conv, ts) in &self.kept {
            marks.entry(conv.clone()).or_insert_with(|| {
                if f(ts) < cutoff {
                    ts.clone()
                } else {
                    cap.clone()
                }
            });
        }
        for conv in self.latest.keys() {
            marks.entry(conv.clone()).or_insert_with(|| cap.clone());
        }
        for (at, ts) in &self.kept_threads.0 {
            threads.setdefault(
                at.clone(),
                if f(ts) < cutoff {
                    ts.clone()
                } else {
                    cap.clone()
                },
            );
        }
        for (at, _) in &self.latest_thread.0 {
            threads.setdefault(at.clone(), cap.clone());
        }
        let ordered = Ordered(
            self.latest_thread
                .0
                .iter()
                .filter_map(|(at, _)| threads.get(at).map(|v| (at.clone(), v.clone())))
                .collect(),
        );
        (marks, ordered)
    }
}

pub struct SocketFeed {
    app_token: String,
    web: Slack,
    bot_user: String,
    journal_path: Option<PathBuf>,
    /// The backfill marks as of the last compaction: the rows behind them are gone
    /// from the journal, so a restart reads the marks from here first.
    marks_path: Option<PathBuf>,
    /// The workspace the token signed in to, the one the posture admitted. An
    /// envelope from any other workspace (an app installed in several) is acked
    /// and dropped, never journaled.
    // shortcut: an org-wide Enterprise Grid install sends every workspace's
    // events; admit each by its own posture question if that is needed.
    team_id: String,
    j: Mutex<Journal>,
    seed_since_s: f64,
    /// `users.info` and `conversations.info`, cached: the names a message carries,
    /// and whether a reaction's author is a bot (a reaction event carries no bot
    /// marker of its own).
    names: Names,
    /// user id -> whether Slack said it is a bot. Kept for the feed's life, apart
    /// from the name cache: a name's TTL or eviction must not turn a person already
    /// classified into an unclassified one when Slack then fails.
    bot_users: Mutex<HashMap<String, bool>>,
    /// (channel, thread) -> the title this server last set (Slack echoes our rename).
    pub own_titles: Mutex<HashMap<Where, String>>,
    pub arrived: Notify,
}

impl SocketFeed {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        app_token: String,
        web: Slack,
        bot_user: String,
        journal_path: Option<PathBuf>,
        start_seq: i64,
        seed_since_s: f64,
        team_id: String,
    ) -> Result<Self, String> {
        let marks_path = journal_path.as_ref().map(|p| {
            let mut name = p.file_name().unwrap_or_default().to_os_string();
            name.push(".marks");
            p.with_file_name(name)
        });
        let mut j = Journal {
            rows: Vec::new(),
            keys: HashSet::new(),
            latest: HashMap::new(),
            latest_thread: Ordered::default(),
            kept: HashMap::new(),
            kept_threads: Ordered::default(),
            gaps: HashMap::new(),
            full_types: BTreeSet::new(),
            conv_types: HashMap::new(),
            loading: true,
            live: HashSet::new(),
            seq: start_seq,
        };
        if let Some(m) = &marks_path
            && m.exists()
        {
            load_marks(&mut j, m);
        }
        if let Some(p) = &journal_path
            && p.exists()
        {
            let fail = |e: std::io::Error| format!("{}: {e}", p.display());
            cut_torn_tail(p).map_err(fail)?;
            let raw = read_state(p).map_err(fail)?;
            for line in String::from_utf8_lossy(&raw).lines() {
                // A line cut by kill -9 mid-write: its envelope was never acked.
                if let Ok(row) = serde_json::from_str::<Value>(line)
                    && row.get("key").and_then(Value::as_str).is_some()
                    && row.get("update_id").and_then(Value::as_i64).is_some()
                    && row.get("message").is_some_and(Value::is_object)
                {
                    j.remember(row);
                }
            }
        }
        j.loading = false;
        j.seq = j
            .rows
            .iter()
            .filter_map(|r| r["update_id"].as_i64())
            .fold(start_seq, i64::max);
        let names = Names::new(web.clone());
        Ok(SocketFeed {
            app_token,
            web,
            bot_user,
            journal_path,
            marks_path,
            team_id,
            j: Mutex::new(j),
            seed_since_s,
            names,
            bot_users: Mutex::new(HashMap::new()),
            own_titles: Mutex::new(HashMap::new()),
            arrived: Notify::new(),
        })
    }

    fn save_marks(&self, j: &Journal) {
        let Some(path) = &self.marks_path else {
            return;
        };
        let triples = |o: &Ordered| -> Vec<Value> {
            o.0.iter().map(|((c, t), ts)| json!([c, t, ts])).collect()
        };
        let mut gaps: Vec<_> = j.gaps.iter().collect();
        gaps.sort();
        let data = json!({
            "latest": j.kept,
            "threads": triples(&j.kept_threads),
            "gaps": gaps.iter().map(|((c, t), ts)| json!([c, t, ts])).collect::<Vec<_>>(),
            "full_types": j.full_types,
            "conv_types": j.conv_types,
        });
        if let Err(e) = atomic_write(path, data.to_string().as_bytes()) {
            // A gap or mark that is not on disk could let a restart start past
            // messages never read, so nothing more is taken in: the host's
            // respawn starts again from the marks that are.
            fatal("marks_save_failed", &e);
        }
    }

    /// Journal one message unless its key was seen. `Ok(true)` when it was new;
    /// `Err` when the journal could not be written (nothing is then acked).
    ///
    /// *via* (socket or backfill) is kept in the journal row only, for audits. Every
    /// row taken is live for as long as this process runs: each caller hands over what
    /// it read from Slack itself.
    pub fn take(&self, key: &str, message: Value, via: &str) -> Result<bool, String> {
        let mut j = self.j.lock().unwrap();
        if j.keys.contains(key) {
            return Ok(false);
        }
        let row = json!({"update_id": j.seq + 1, "key": key, "via": via, "message": message});
        if let Some(p) = &self.journal_path {
            let mut fh = open_append(p).map_err(|e| e.kind().to_string())?;
            let before = fh.metadata().map_err(|e| e.kind().to_string())?.len();
            let wrote = fh
                .write_all(format!("{row}\n").as_bytes())
                .and_then(|()| fh.sync_all());
            if let Err(e) = wrote {
                // A short write (a full disk) leaves part of a row with no newline;
                // the next row would be glued onto it and lost on replay. Cut it
                // back, and stop when that fails: nothing more may be acked here.
                if fh.set_len(before).and_then(|()| fh.sync_all()).is_err() {
                    eprintln!("channel server: the socket journal cannot be repaired");
                    std::process::exit(1);
                }
                return Err(e.kind().to_string());
            }
        }
        j.seq += 1;
        let id = j.seq;
        j.live.insert(id);
        j.remember(row);
        drop(j);
        self.arrived.notify_waiters();
        Ok(true)
    }

    fn own_title(&self, msg: &Value) -> bool {
        if msg.get("kind").and_then(Value::as_str) != Some("title") {
            return false;
        }
        let at = (s(msg.get("conversation")), s(msg.get("thread")));
        let mut titles = self.own_titles.lock().unwrap();
        if titles.get(&at).map(String::as_str) == msg.get("value").and_then(Value::as_str) {
            titles.remove(&at); // one echo per rename
            return true;
        }
        false
    }

    fn note_channel_type(&self, conv: &str, kind: &str) {
        if conv.is_empty() || kind.is_empty() || kind == "im" {
            return;
        }
        let mut j = self.j.lock().unwrap();
        if !j.full_types.contains(kind) || j.conv_types.get(conv).map(String::as_str) != Some(kind)
        {
            j.full_types.insert(kind.into());
            j.conv_types.insert(conv.into(), kind.into());
            self.save_marks(&j);
        }
    }

    /// Whether the live subscription would have delivered *msg* from *conv*.
    fn subscribed(&self, conv: &str, msg: &Value) -> bool {
        if is_dm(conv) || truthy(msg.get("mentions_bot")) {
            return true;
        }
        let j = self.j.lock().unwrap();
        j.conv_types
            .get(conv)
            .is_some_and(|k| j.full_types.contains(k))
    }

    /// Whether *user* is a bot (`users.info`, cached); an error answers yes.
    async fn is_bot_user(&self, user: &str) -> bool {
        if let Some(bot) = self.bot_users.lock().unwrap().get(user) {
            return *bot;
        }
        match self.names.user_info(user).await {
            Some(info) => {
                let bot = truthy(info.get("is_bot")) || user == "USLACKBOT";
                self.bot_users.lock().unwrap().insert(user.into(), bot);
                bot
            }
            None => true, // fail closed: a bot not listed by id is never heard
        }
    }

    /// *msg* with the sender's and the conversation's names, when known in time.
    ///
    /// For memory and addressing only: every check reads the ids.
    async fn with_names(&self, mut msg: Value, wait: Duration) -> Value {
        let named = msg.get("user_name").is_some();
        if named {
            // Learned for this id's later events that carry no profile (a
            // reaction, a click, a post through the API).
            let name = crate::util::display_name(msg.get("user_name"));
            self.names.learn(&s(msg.get("user")), &name);
        }
        let user = if named {
            String::new()
        } else {
            s(msg.get("user"))
        };
        let (who, place) = self
            .names
            .names(&user, &s(msg.get("conversation")), wait)
            .await;
        if let Some(o) = msg.as_object_mut() {
            if !who.is_empty() {
                o.insert("user_name".into(), json!(who));
            }
            if !place.is_empty() {
                o.insert("conversation_name".into(), json!(place));
            }
        }
        msg
    }

    /// Journal one envelope's rows; false when the journal write failed.
    async fn on_request(&self, env: &Value) -> bool {
        let kind = env.get("type").and_then(Value::as_str).unwrap_or("");
        let payload = env.get("payload").cloned().unwrap_or(json!({}));
        if !self.team_id.is_empty() && envelope_team(kind, &payload) != self.team_id {
            log("socket_event_other_workspace", json!({"kind": kind}));
            return true;
        }
        let mut rows = Vec::new();
        if kind == "events_api" {
            let ev = payload.get("event").cloned().unwrap_or(json!({}));
            if ev.get("type").and_then(Value::as_str) == Some("message") {
                self.note_channel_type(&s(ev.get("channel")), &s(ev.get("channel_type")));
            }
            if let Some((key, mut msg)) = message_update(&ev, &self.bot_user) {
                if msg["kind"] == "reaction" {
                    let bot = self.is_bot_user(&s(msg.get("user"))).await;
                    msg["is_bot"] = json!(bot);
                }
                if !self.own_title(&msg) {
                    rows.push((key, msg));
                }
            }
        } else if kind == "interactive" {
            rows = interactive_updates(&payload);
        }
        for (key, msg) in rows {
            let k = msg["kind"].clone();
            // Cached names only: the ack after the journal write must not wait.
            let msg = self.with_names(msg, Duration::ZERO).await;
            match self.take(&key, msg, "socket") {
                Ok(new) => log(
                    "socket_event",
                    json!({"kind": k, "new": new, "retry": env.get("retry_attempt")}),
                ),
                Err(e) => {
                    log("journal_write_failed", json!({"error": e}));
                    return false;
                }
            }
        }
        true
    }

    /// Rows with `update_id >= offset`; waits up to a second for one when none.
    pub async fn fetch(&self, offset: i64) -> Vec<Value> {
        let notified = self.arrived.notified();
        let out = self.rows_from(offset);
        if !out.is_empty() {
            return out;
        }
        let _ = tokio::time::timeout(Duration::from_secs(1), notified).await;
        self.rows_from(offset)
    }

    /// Each row from *offset* on, with `live`: this process read it from Slack.
    pub fn rows_from(&self, offset: i64) -> Vec<Value> {
        let mut j = self.j.lock().unwrap();
        // Rows before *offset* are never asked for again.
        j.live.retain(|id| *id >= offset);
        let out: Vec<Value> = j
            .rows
            .iter()
            .filter_map(|r| {
                let id = r["update_id"].as_i64().filter(|id| *id >= offset)?;
                Some(
                    json!({"update_id": id, "message": r["message"], "live": j.live.contains(&id)}),
                )
            })
            .collect();
        if j.rows.len() > COMPACT_AT {
            self.compact(&mut j, offset);
        }
        out
    }

    fn compact(&self, j: &mut Journal, offset: i64) {
        // The backfill marks outlive the rows dropped here: they are saved first, so
        // a quiet conversation or thread is still re-read after a restart.
        for (conv, ts) in j.latest.clone() {
            if f(&ts) > j.kept.get(&conv).map_or(0.0, |t| f(t)) {
                j.kept.insert(conv, ts);
            }
        }
        for (at, ts) in j.latest_thread.0.clone() {
            if f(&ts) > j.kept_threads.get(&at).map_or(0.0, |t| f(t)) {
                j.kept_threads.set(at, ts);
            }
        }
        j.kept_threads = Ordered(
            j.latest_thread
                .0
                .iter()
                .filter_map(|(at, _)| j.kept_threads.get(at).map(|v| (at.clone(), v.clone())))
                .collect(),
        );
        self.save_marks(j);
        let n = j.rows.len();
        let rows = std::mem::take(&mut j.rows);
        let keep: Vec<Value> = rows
            .into_iter()
            .enumerate()
            .filter(|(i, r)| r["update_id"].as_i64().unwrap_or(0) >= offset || *i >= n - KEEP_ROWS)
            .map(|(_, r)| r)
            .collect();
        j.keys = keep
            .iter()
            .filter_map(|r| r["key"].as_str().map(String::from))
            .collect();
        if let Some(p) = &self.journal_path {
            let body: String = keep.iter().map(|r| format!("{r}\n")).collect();
            if let Err(e) = atomic_write(p, body.as_bytes()) {
                fatal("journal_compact_failed", &e);
            }
        }
        j.rows = keep;
    }

    /// Start marks for conversations the bot is in but has none for (opt-in).
    async fn seed_marks(&self, marks: &mut HashMap<String, String>) {
        let start = format!("{:.6}", now_s() - self.seed_since_s);
        let mut cursor = String::new();
        loop {
            let mut body = obj! {"types" => SEED_TYPES, "exclude_archived" => true, "limit" => 200};
            if !cursor.is_empty() {
                body.insert("cursor".into(), json!(cursor));
            }
            match self.web.call("users.conversations", body).await {
                Ok(r) => {
                    for c in r["channels"].as_array().cloned().unwrap_or_default() {
                        let id = s(c.get("id"));
                        marks.entry(id.clone()).or_insert_with(|| start.clone());
                        let kind = conversation_kind(&c);
                        if !kind.is_empty() {
                            // Its kind only, so a seeded channel's history is judged
                            // by what the app subscribes to; no subscription is added.
                            let mut j = self.j.lock().unwrap();
                            j.conv_types.entry(id).or_insert_with(|| kind.into());
                        }
                    }
                    cursor = s(r.pointer("/response_metadata/next_cursor"));
                    if cursor.is_empty() {
                        break;
                    }
                }
                Err(e) => {
                    log("seed_failed", json!({"error": e.0}));
                    break;
                }
            }
        }
    }

    fn keep_gap(&self, at: &Where, oldest: &str) {
        let mut j = self.j.lock().unwrap();
        if j.gaps.get(at).is_none_or(|old| f(oldest) < f(old)) {
            j.gaps.insert(at.clone(), oldest.into());
            self.save_marks(&j);
        }
    }

    /// Take one gap, oldest first. Returns the thread parents it read that have
    /// replies, so the reply sweep of the same backfill reads them too.
    ///
    /// A gap it cannot take whole is kept (saved with the marks), so the next
    /// backfill starts it from here, whatever arrived live meanwhile.
    async fn read_pages(&self, kind: &str, conv: &str, oldest: &str, thread: &str) -> Vec<Where> {
        let at: Where = (conv.into(), thread.into());
        let (method, mut base) = if kind == "history" {
            (
                "conversations.history",
                obj! {"channel" => conv, "oldest" => oldest, "limit" => 200},
            )
        } else {
            (
                "conversations.replies",
                obj! {"channel" => conv, "ts" => thread, "oldest" => oldest, "limit" => 200},
            )
        };
        let mut msgs: Vec<Value> = Vec::new();
        let mut cursor = String::new();
        loop {
            if !cursor.is_empty() {
                base.insert("cursor".into(), json!(cursor));
            }
            let r = match self.web.call(method, base.clone()).await {
                Ok(r) => r,
                Err(e) => {
                    log(
                        "backfill_failed",
                        json!({"kind": kind, "conversation": conv, "error": e.0}),
                    );
                    self.keep_gap(&at, oldest);
                    return Vec::new();
                }
            };
            msgs.extend(r["messages"].as_array().cloned().unwrap_or_default());
            cursor = s(r.pointer("/response_metadata/next_cursor"));
            if !truthy(r.get("has_more")) || cursor.is_empty() {
                break;
            }
            if msgs.len() >= BACKFILL_MAX {
                // Taking the newest part would move the mark past the older,
                // unread part, and the next connect would never read it.
                log(
                    "backfill_cut",
                    json!({"kind": kind, "conversation": conv, "read": msgs.len()}),
                );
                self.keep_gap(&at, oldest);
                return Vec::new();
            }
        }
        // Taken only once the whole gap is read, oldest first: the restart mark is
        // the newest row journaled, so a crash part way leaves it before what is not
        // yet in. conversations.replies always returns the thread's parent, however
        // old; the mark already covers it, and a parent dropped from the keys would
        // be new.
        msgs.retain(|m| as_f64(m.get("ts")) > f(oldest));
        msgs.sort_by(|a, b| as_f64(a.get("ts")).total_cmp(&as_f64(b.get("ts"))));
        let mut added = 0;
        for ev in &msgs {
            let mut ev = ev.clone();
            if let Some(o) = ev.as_object_mut() {
                o.insert("channel".into(), json!(conv));
            }
            let Some((k, m)) = message_update(&ev, &self.bot_user) else {
                continue;
            };
            if !self.subscribed(conv, &m) {
                continue; // the live subscription would not have brought it
            }
            let m = self.with_names(m, LOOKUP_WAIT).await;
            match self.take(&k, m, "backfill") {
                Ok(true) => added += 1,
                Ok(false) => {}
                Err(e) => {
                    log("journal_write_failed", json!({"error": e}));
                    self.keep_gap(&at, oldest);
                    return Vec::new();
                }
            }
        }
        log(
            "backfill",
            json!({"kind": kind, "conversation": conv, "added": added}),
        );
        let found: Vec<Where> = msgs
            .iter()
            .filter(|m| truthy(m.get("reply_count")) && s(m.get("thread_ts")) == s(m.get("ts")))
            .map(|m| (conv.to_string(), s(m.get("ts"))))
            .collect();
        let mut j = self.j.lock().unwrap();
        // A thread found here is saved as a gap from its parent, in the same write
        // that clears this one: a crash before its replies are read must not leave a
        // live reply as the only mark for it.
        for t in &found {
            j.gaps.entry(t.clone()).or_insert_with(|| t.1.clone());
        }
        if j.gaps.get(&at).is_some_and(|g| f(g) >= f(oldest)) {
            j.gaps.remove(&at);
        }
        if !found.is_empty() || !j.gaps.contains_key(&at) {
            self.save_marks(&j);
        }
        found
    }

    /// Read what was said while no socket was open: each conversation and recent
    /// thread seen, plus (opt-in) a start window for conversations the bot is in.
    async fn backfill(self: Arc<Self>, hello_at: Option<f64>) {
        let (mut marks, mut threads) = {
            let j = self.j.lock().unwrap();
            let (mut marks, mut threads) = match hello_at {
                None => (j.latest.clone(), j.latest_thread.clone()),
                // A little before the hello: Slack's clock and this one differ; a
                // message read twice is dropped by its key.
                Some(at) => j.marks_before(at - CLOCK_SKEW_S),
            };
            // A gap an earlier backfill left unread starts there, not at a newer mark.
            for ((conv, thread), start) in &j.gaps {
                if thread.is_empty() {
                    if marks.get(conv).is_none_or(|m| f(start) < f(m)) {
                        marks.insert(conv.clone(), start.clone());
                    }
                } else {
                    let at = (conv.clone(), thread.clone());
                    if threads.get(&at).is_none_or(|m| f(start) < f(m)) {
                        threads.set(at, start.clone());
                    }
                }
            }
            (marks, threads)
        };
        if self.seed_since_s > 0.0 {
            self.seed_marks(&mut marks).await;
        }
        // Every start is saved as a gap before the first read and cleared only once
        // its range is journaled: a crash part way must not let live rows journaled
        // meanwhile move the next backfill's start past what was never read.
        {
            let mut j = self.j.lock().unwrap();
            let starts = marks
                .iter()
                .map(|(c, s)| ((c.clone(), String::new()), s.clone()))
                .chain(threads.0.iter().cloned());
            for (at, start) in starts {
                if j.gaps.get(&at).is_none_or(|old| f(&start) < f(old)) {
                    j.gaps.insert(at, start);
                }
            }
            self.save_marks(&j);
        }
        let mut parents = Vec::new();
        for (conv, oldest) in &marks {
            parents.extend(self.read_pages("history", conv, oldest, "").await);
        }
        // A parent posted while no socket was open is new to the thread list; its
        // replies are read from the parent on.
        for at in parents {
            let start = at.1.clone();
            threads.setdefault(at, start);
        }
        for ((conv, thread), oldest) in threads.0.iter().rev() {
            self.read_pages("replies", conv, oldest, thread).await;
        }
    }

    /// Connect, read, ack, reconnect; forever.
    pub async fn run(self: Arc<Self>) {
        let mut delay = Duration::from_secs(1);
        loop {
            match self.clone().session().await {
                Ok(()) => delay = Duration::from_secs(1),
                Err(e) => {
                    log("socket_error", json!({"error": e}));
                    tokio::time::sleep(delay).await;
                    delay = (delay * 2).min(Duration::from_secs(30));
                }
            }
        }
    }

    /// One Socket Mode connection, until Slack says disconnect or it goes quiet.
    async fn session(self: Arc<Self>) -> Result<(), String> {
        let (r, _) = self
            .web
            .call_as(&self.app_token, "apps.connections.open", Map::new())
            .await
            .map_err(|e| format!("apps.connections.open: {}", e.0))?;
        let url = s(r.get("url"));
        // A plain ws:// URL is taken only from a loopback fake Slack (the tests).
        let fake_ws = self.web.is_loopback() && url.starts_with("ws://127.0.0.1:");
        if !url.starts_with("wss://") && !fake_ws {
            return Err("apps.connections.open gave no wss url".into());
        }
        let (ws, _) = tokio_tungstenite::connect_async(url.as_str())
            .await
            .map_err(|e| format!("connect: {}", short(&e.to_string())))?;
        let (mut tx, mut rx) = ws.split();
        let mut ping = tokio::time::interval(PING_EVERY);
        let mut heard = tokio::time::Instant::now();
        loop {
            tokio::select! {
                frame = rx.next() => {
                    let Some(frame) = frame else { return Err("socket closed".into()) };
                    let frame = frame.map_err(|e| short(&e.to_string()))?;
                    heard = tokio::time::Instant::now();
                    let text = match frame {
                        Message::Text(t) => t.to_string(),
                        Message::Close(_) => return Err("socket closed".into()),
                        _ => continue,
                    };
                    let Ok(env) = serde_json::from_str::<Value>(&text) else { continue };
                    match env.get("type").and_then(Value::as_str).unwrap_or("") {
                        "hello" => {
                            log("socket_hello", json!({}));
                            // Taken here, on the hello: a live message this connection
                            // brings may be journaled before the backfill reads its marks.
                            tokio::spawn(self.clone().backfill(Some(now_s())));
                        }
                        "disconnect" => {
                            log("socket_disconnect", json!({"reason": env.get("reason")}));
                            return Ok(());
                        }
                        _ => {}
                    }
                    if let Some(id) = env.get("envelope_id").and_then(Value::as_str) {
                        if !self.on_request(&env).await {
                            continue; // not journaled: no ack, so Slack sends it again
                        }
                        // Acked only after the journal write: a crash before this makes Slack retry.
                        let ack = json!({"envelope_id": id}).to_string();
                        tx.send(Message::Text(ack.into())).await.map_err(|e| short(&e.to_string()))?;
                    }
                }
                _ = ping.tick() => {
                    if heard.elapsed() > SILENT_LIMIT {
                        return Err("socket went quiet".into());
                    }
                    tx.send(Message::Ping(Vec::new().into())).await.map_err(|e| short(&e.to_string()))?;
                }
            }
        }
    }
}

/// An error line with no URL query (the wss url carries a ticket).
fn short(e: &str) -> String {
    let cut = e.split('?').next().unwrap_or(e);
    cut.chars().take(200).collect()
}

/// Log a state write that failed and exit, so the server takes in nothing it
/// could lose on a restart.
fn fatal(event: &str, e: &std::io::Error) -> ! {
    log(event, json!({"error": e.kind().to_string()}));
    std::process::exit(1)
}

/// The marks file into *j*; an unreadable one is logged and left out.
fn load_marks(j: &mut Journal, path: &std::path::Path) {
    let parsed = (|| -> Option<_> {
        let data: Value = serde_json::from_slice(&read_state(path).ok()?).ok()?;
        let mut latest = HashMap::new();
        for (c, t) in data.get("latest")?.as_object()? {
            latest.insert(c.clone(), s(Some(t)));
        }
        let triples = |v: Option<&Value>, required: bool| -> Option<Ordered> {
            let Some(v) = v else {
                return (!required).then(Ordered::default);
            };
            let mut out = Ordered::default();
            for row in v.as_array()? {
                let r = row.as_array().filter(|r| r.len() == 3)?;
                out.set((s(r.first()), s(r.get(1))), s(r.get(2)));
            }
            Some(out)
        };
        let threads = triples(data.get("threads"), true)?;
        let gaps = triples(data.get("gaps"), false)?;
        let mut full_types = BTreeSet::new();
        if let Some(v) = data.get("full_types") {
            for t in v.as_array()? {
                full_types.insert(s(Some(t)));
            }
        }
        let mut conv_types = HashMap::new();
        if let Some(v) = data.get("conv_types") {
            for (c, t) in v.as_object()? {
                conv_types.insert(c.clone(), s(Some(t)));
            }
        }
        let all_numbers = latest
            .values()
            .chain(threads.0.iter().map(|(_, v)| v))
            .chain(gaps.0.iter().map(|(_, v)| v))
            .all(|v| v.trim().parse::<f64>().is_ok());
        all_numbers.then_some((latest, threads, gaps, full_types, conv_types))
    })();
    let Some((latest, threads, gaps, full_types, conv_types)) = parsed else {
        log("marks_unreadable", json!({"path": path.to_string_lossy()}));
        return;
    };
    j.kept = latest.clone();
    j.kept_threads = threads.clone();
    j.latest = latest;
    j.latest_thread = threads;
    j.gaps = gaps.0.into_iter().collect();
    j.full_types = full_types;
    j.conv_types = conv_types;
    j.trim_threads();
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;

    fn envelope(id: &str, payload: Value, kind: &str) -> String {
        json!({"envelope_id": id, "type": kind, "payload": payload, "retry_attempt": 0}).to_string()
    }

    #[test]
    fn maps_slack_events() {
        let msg = json!({"type": "message", "channel": "C1", "ts": "1.5", "user": "U1",
                         "text": "hi <@UB>", "thread_ts": "1.0"});
        let (key, m) = message_update(&msg, "UB").unwrap();
        assert_eq!(key, "message:C1:1.5");
        assert_eq!(m["thread"], "1.0");
        assert_eq!(m["mentions_bot"], true);
        let edit =
            json!({"type": "message", "subtype": "message_changed", "channel": "C1", "ts": "2"});
        assert!(message_update(&edit, "UB").is_none());
        let react = json!({"type": "reaction_added", "user": "U1", "reaction": "eyes",
                           "event_ts": "3.0", "item": {"type": "message", "channel": "C1", "ts": "1.5"}});
        let (key, m) = message_update(&react, "UB").unwrap();
        assert_eq!(key, "reaction:3.0:U1:eyes");
        assert_eq!(m["text"], "(reaction) :eyes: on message 1.5");
        let click = json!({"type": "block_actions", "trigger_id": "T", "user": {"id": "U1"},
                           "channel": {"id": "C1"}, "container": {"message_ts": "1.5"},
                           "actions": [{"action_id": "a1", "value": "v", "action_ts": "4.0"}]});
        let rows = interactive_updates(&click);
        assert_eq!(rows[0].0, "interactive:T:a1:4.0");
        assert_eq!(rows[0].1["text"], "(button) a1 v");
    }

    /// Fake Socket Mode: apps.connections.open over HTTP, then one WebSocket that
    /// sends hello, a message twice (a Slack retry) and a button click.
    #[tokio::test]
    async fn journals_acks_and_dedupes() {
        let ws = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let ws_url = format!("ws://{}/", ws.local_addr().unwrap());
        let api = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let router = axum::Router::new()
            .route(
                "/api/apps.connections.open",
                axum::routing::post(move || {
                    let body = json!({"ok": true, "url": ws_url}).to_string();
                    async move { ([("content-type", "application/json")], body) }
                }),
            )
            .route(
                "/api/conversations.history",
                axum::routing::post(|| async {
                    (
                        [("content-type", "application/json")],
                        r#"{"ok":true,"messages":[]}"#,
                    )
                }),
            );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let (acks_tx, mut acks_rx) = tokio::sync::mpsc::unbounded_channel::<String>();
        tokio::spawn(async move {
            let (tcp, _) = ws.accept().await.unwrap();
            let mut sock = tokio_tungstenite::accept_async(tcp).await.unwrap();
            let msg = json!({"event": {"type": "message", "channel": "C1", "ts": "10.000001",
                                       "user": "U1", "text": "hello"}});
            let click = json!({"type": "block_actions", "trigger_id": "T1", "user": {"id": "U1"},
                               "channel": {"id": "C1"}, "container": {"message_ts": "10.000001"},
                               "actions": [{"action_id": "a", "value": "v", "action_ts": "11.0"}]});
            sock.send(Message::Text(r#"{"type":"hello"}"#.into()))
                .await
                .unwrap();
            for (id, payload, kind) in [
                ("e1", msg.clone(), "events_api"),
                ("e2", msg, "events_api"),
                ("e3", click, "interactive"),
            ] {
                sock.send(Message::Text(envelope(id, payload, kind).into()))
                    .await
                    .unwrap();
                loop {
                    match sock.next().await.unwrap().unwrap() {
                        Message::Text(t) => {
                            acks_tx.send(t.to_string()).unwrap();
                            break;
                        }
                        _ => continue,
                    }
                }
            }
            sock.send(Message::Text(
                r#"{"type":"disconnect","reason":"test"}"#.into(),
            ))
            .await
            .unwrap();
        });
        let dir = std::env::temp_dir().join(format!("slrs-socket-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let journal = dir.join("socket-journal.jsonl");
        let _ = std::fs::remove_file(&journal);
        let web = Slack::new(&base, "xoxb-test", false);
        let feed = Arc::new(
            SocketFeed::new(
                "xapp-test".into(),
                web.clone(),
                "UB".into(),
                Some(journal.clone()),
                0,
                0.0,
                String::new(),
            )
            .unwrap(),
        );
        tokio::time::timeout(Duration::from_secs(10), feed.clone().session())
            .await
            .unwrap()
            .unwrap();
        let mut acks = Vec::new();
        while let Ok(a) = acks_rx.try_recv() {
            acks.push(a);
        }
        assert_eq!(
            acks,
            vec![
                r#"{"envelope_id":"e1"}"#,
                r#"{"envelope_id":"e2"}"#,
                r#"{"envelope_id":"e3"}"#
            ]
        );
        let rows = feed.rows_from(1);
        assert_eq!(rows.len(), 2, "the retried message is kept once");
        assert_eq!(rows[0]["message"]["kind"], "message");
        assert_eq!(rows[1]["message"]["kind"], "interactive");
        // A restart reads the journal: same rows, same keys, next number after them.
        let again = SocketFeed::new(
            "xapp-test".into(),
            web,
            "UB".into(),
            Some(journal),
            0,
            0.0,
            String::new(),
        )
        .unwrap();
        assert_eq!(again.rows_from(1).len(), 2);
        assert!(
            !again
                .take("message:C1:10.000001", json!({}), "backfill")
                .unwrap()
        );
        assert!(
            again
                .take(
                    "message:C1:12.0",
                    json!({"key": "message:C1:12.0"}),
                    "socket"
                )
                .unwrap()
        );
        assert_eq!(again.rows_from(3)[0]["update_id"], 3);
        let _ = std::fs::remove_dir_all(dir);
    }

    fn feed_at(dir: &std::path::Path, base: &str, team: &str) -> SocketFeed {
        SocketFeed::new(
            "xapp-test".into(),
            Slack::new(base, "xoxb-test", false),
            "UB".into(),
            Some(dir.join("socket-journal.jsonl")),
            0,
            0.0,
            team.into(),
        )
        .unwrap()
    }

    fn tmp(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("slrs-socket-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn a_message_is_named_from_the_profile_it_carries() {
        let ev = json!({"type": "message", "channel": "C1", "ts": "1.0", "user": "W1",
                        "user_profile": {"real_name": "Bolin Chen", "display_name": "bolin"}});
        assert_eq!(
            message_update(&ev, "UB").unwrap().1["user_name"],
            "Bolin Chen"
        );
        let bot = json!({"type": "message", "channel": "C1", "ts": "2.0", "bot_id": "B1",
                         "bot_profile": {"name": "helper"}});
        assert_eq!(message_update(&bot, "UB").unwrap().1["user_name"], "helper");
        let bare = json!({"type": "message", "channel": "C1", "ts": "3.0", "user": "W1"});
        assert!(
            message_update(&bare, "UB")
                .unwrap()
                .1
                .get("user_name")
                .is_none()
        );
    }

    #[test]
    fn a_bot_post_is_marked_as_a_bot() {
        let ev =
            json!({"type": "message", "channel": "C1", "ts": "1.0", "bot_id": "B1", "text": "x"});
        assert_eq!(message_update(&ev, "UB").unwrap().1["is_bot"], true);
        let ev =
            json!({"type": "message", "channel": "C1", "ts": "1.0", "user": "U1", "text": "x"});
        assert_eq!(message_update(&ev, "UB").unwrap().1["is_bot"], false);
        // An app's post under a person's own id, and Slackbot's own post.
        for (key, value) in [
            ("app_id", json!("A1")),
            ("bot_profile", json!({"name": "Poster"})),
            ("user", json!("USLACKBOT")),
        ] {
            let mut post = ev.clone();
            post[key] = value;
            assert_eq!(
                message_update(&post, "UB").unwrap().1["is_bot"],
                true,
                "{key}"
            );
        }
    }

    /// Live is this process's memory of what it read from Slack: a row the journal
    /// file gave back is not, and a message's own word is not read.
    #[test]
    fn only_a_row_taken_in_this_process_is_live() {
        let d = tmp("live");
        let lives = |feed: &SocketFeed, from: i64| -> Vec<Value> {
            let rows = feed.rows_from(from);
            rows.iter().map(|r| r["live"].clone()).collect()
        };
        let said = |n: &str| json!({"message_id": n, "conversation": "C1", "live": true});
        let feed = feed_at(&d, "http://127.0.0.1:9/api", "T1");
        feed.take("message:C1:1", said("1.0"), "socket").unwrap();
        feed.take("message:C1:2", said("2.0"), "backfill").unwrap();
        assert_eq!(lives(&feed, 1), [true, true]);
        assert_eq!(lives(&feed, 2), [true]);
        drop(feed);
        let again = feed_at(&d, "http://127.0.0.1:9/api", "T1");
        assert!(!again.take("message:C1:2", said("2.0"), "backfill").unwrap());
        again.take("message:C1:3", said("3.0"), "socket").unwrap();
        assert_eq!(lives(&again, 1), [false, false, true]);
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn a_torn_journal_tail_is_cut_before_the_next_append() {
        let d = tmp("torn");
        let j = d.join("socket-journal.jsonl");
        let row = json!({"update_id": 1, "key": "message:C1:1.0", "via": "socket",
                         "message": {"key": "message:C1:1.0", "conversation": "C1", "message_id": "1.0"}});
        std::fs::write(&j, format!("{row}\n{{\"update_id\": 2, \"ke")).unwrap();
        let feed = feed_at(&d, "http://127.0.0.1:9/api", "");
        assert!(
            feed.take("message:C1:2.0", json!({"key": "message:C1:2.0"}), "socket")
                .unwrap()
        );
        let text = std::fs::read_to_string(&j).unwrap();
        assert_eq!(text.lines().count(), 2);
        assert!(
            text.lines()
                .all(|l| serde_json::from_str::<Value>(l).is_ok())
        );
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn a_planted_journal_link_is_never_cut() {
        let d = tmp("link");
        let victim = d.join("victim");
        std::fs::write(&victim, "no newline at the end").unwrap();
        std::os::unix::fs::symlink(&victim, d.join("socket-journal.jsonl")).unwrap();
        let made = SocketFeed::new(
            "xapp-test".into(),
            Slack::new("http://127.0.0.1:9/api", "xoxb-test", false),
            "UB".into(),
            Some(d.join("socket-journal.jsonl")),
            0,
            0.0,
            String::new(),
        );
        assert!(made.is_err());
        assert_eq!(
            std::fs::read_to_string(&victim).unwrap(),
            "no newline at the end"
        );
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn a_mention_only_subscription_backfills_only_mentions_and_dms() {
        let d = tmp("subs");
        let feed = feed_at(&d, "http://127.0.0.1:9/api", "");
        let plain = json!({"mentions_bot": false});
        let mention = json!({"mentions_bot": true});
        assert!(!feed.subscribed("C1", &plain));
        assert!(feed.subscribed("C1", &mention));
        assert!(feed.subscribed("D1", &plain));
        feed.note_channel_type("C2", "channel");
        feed.note_channel_type("C1", "channel");
        assert!(feed.subscribed("C1", &plain));
        assert!(
            !feed.subscribed("G1", &plain),
            "a kind never seen live stays mention-only"
        );
        // The learned kinds are kept with the marks across a restart.
        drop(feed);
        let again = feed_at(&d, "http://127.0.0.1:9/api", "");
        assert!(again.subscribed("C2", &plain));
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn a_live_arrival_after_the_hello_does_not_move_the_backfill_mark() {
        let d = tmp("mark");
        let feed = feed_at(&d, "http://127.0.0.1:9/api", "");
        let m = |ts: &str| json!({"key": format!("message:C1:{ts}"), "conversation": "C1", "message_id": ts});
        feed.take("message:C1:100.0", m("100.0"), "socket").unwrap();
        feed.take("message:C1:200.0", m("200.0"), "socket").unwrap();
        let (marks, threads) = feed.j.lock().unwrap().marks_before(150.0);
        assert_eq!(marks["C1"], "100.0");
        assert!(threads.contains(&("C1".into(), "100.0".into())));
        assert_eq!(
            threads.get(&("C1".into(), "200.0".into())).unwrap(),
            "150.000000"
        );
        let _ = std::fs::remove_dir_all(d);
    }

    /// An envelope from another workspace is acked and dropped; a reaction's author
    /// is looked up with users.info, so a bot's reaction is a bot's.
    #[tokio::test]
    async fn other_workspaces_are_dropped_and_reactions_name_their_bots() {
        let api = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let router = axum::Router::new().route(
            "/api/users.info",
            axum::routing::post(|| async {
                (
                    [("content-type", "application/json")],
                    r#"{"ok":true,"user":{"id":"U2","is_bot":true}}"#,
                )
            }),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let d = tmp("team");
        let feed = feed_at(&d, &base, "T1");
        let other = json!({"type": "events_api", "payload": {"team_id": "T2", "event":
            {"type": "message", "channel": "C1", "ts": "1.0", "user": "U1", "text": "x"}}});
        assert!(feed.on_request(&other).await, "acked");
        assert!(feed.rows_from(1).is_empty(), "never journaled");
        let react = json!({"type": "events_api", "payload": {"team_id": "T1", "event":
            {"type": "reaction_added", "user": "U2", "reaction": "eyes", "event_ts": "2.0",
             "item": {"type": "message", "channel": "C1", "ts": "1.0"}}}});
        assert!(feed.on_request(&react).await);
        let rows = feed.rows_from(1);
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0]["message"]["is_bot"], true);
        let _ = std::fs::remove_dir_all(d);
    }

    /// A reaction carries no profile: a person seen earlier with one is named
    /// from it, and one never seen keeps the id alone (the test app has no
    /// users:read, so users.info fails).
    #[tokio::test]
    async fn a_reaction_is_named_only_from_a_person_seen_before() {
        let api = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let router = axum::Router::new().route(
            "/api/{method}",
            axum::routing::post(|| async {
                (
                    [("content-type", "application/json")],
                    r#"{"ok":false,"error":"missing_scope"}"#,
                )
            }),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let d = tmp("learned");
        let feed = feed_at(&d, &base, "T1");
        let said = json!({"type": "events_api", "payload": {"team_id": "T1", "event":
            {"type": "message", "channel": "C1", "ts": "1.0", "user": "W1", "text": "hi",
             "user_profile": {"real_name": "Bolin Chen"}}}});
        assert!(feed.on_request(&said).await);
        for (n, who) in [(2, "W1"), (3, "W2")] {
            let react = json!({"type": "events_api", "payload": {"team_id": "T1", "event":
                {"type": "reaction_added", "user": who, "reaction": "eyes",
                 "event_ts": format!("{n}.0"),
                 "item": {"type": "message", "channel": "C1", "ts": "1.0"}}}});
            assert!(feed.on_request(&react).await);
        }
        let rows = feed.rows_from(1);
        let names: Vec<_> = rows
            .iter()
            .map(|r| {
                (
                    s(r["message"].get("user")),
                    s(r["message"].get("user_name")),
                )
            })
            .collect();
        assert_eq!(
            names,
            [
                ("W1".to_string(), "Bolin Chen".to_string()),
                ("W1".to_string(), "Bolin Chen".to_string()),
                ("W2".to_string(), String::new()),
            ]
        );
        let _ = std::fs::remove_dir_all(d);
    }

    /// A person classified once stays a person when the name cache forgets them
    /// and Slack then fails: the bot check does not ride on the name TTL.
    #[tokio::test]
    async fn a_known_person_stays_a_person_past_the_name_cache() {
        let api = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let up = Arc::new(std::sync::atomic::AtomicBool::new(true));
        let on = up.clone();
        let router = axum::Router::new().route(
            "/api/users.info",
            axum::routing::post(move || {
                let on = on.clone();
                async move {
                    let body = if on.load(std::sync::atomic::Ordering::SeqCst) {
                        r#"{"ok":true,"user":{"id":"W1","is_bot":false}}"#
                    } else {
                        r#"{"ok":false,"error":"ratelimited"}"#
                    };
                    ([("content-type", "application/json")], body)
                }
            }),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let d = tmp("known-person");
        let feed = feed_at(&d, &base, "T1");
        assert!(!feed.is_bot_user("W1").await);
        feed.names.forget_users();
        up.store(false, std::sync::atomic::Ordering::SeqCst);
        assert!(!feed.is_bot_user("W1").await, "still the person Slack said");
        assert!(
            feed.is_bot_user("W2").await,
            "an unclassified id still fails closed"
        );
        let _ = std::fs::remove_dir_all(d);
    }

    /// A live event is journaled (and acked) with cached names only; its lookups
    /// fill the cache for the next event.
    #[tokio::test]
    async fn a_live_event_never_waits_and_the_next_one_is_named() {
        let api = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let router = axum::Router::new()
            .route(
                "/api/users.info",
                axum::routing::post(|| async {
                    (
                        [("content-type", "application/json")],
                        r#"{"ok":true,"user":{"id":"W1","real_name":"Bolin Chen"}}"#,
                    )
                }),
            )
            .route(
                "/api/conversations.info",
                axum::routing::post(|| async {
                    (
                        [("content-type", "application/json")],
                        r#"{"ok":true,"channel":{"id":"C1","name":"general"}}"#,
                    )
                }),
            );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let d = tmp("live-names");
        let feed = feed_at(&d, &base, "T1");
        let said = |ts: &str| {
            json!({"type": "events_api", "payload": {"team_id": "T1", "event":
                {"type": "message", "channel": "C1", "ts": ts, "user": "W1", "text": "hi"}}})
        };
        assert!(feed.on_request(&said("1.0")).await);
        // The lookups the first event started, waited out here (not by the feed).
        feed.names.names("W1", "C1", Duration::from_secs(5)).await;
        assert!(feed.on_request(&said("2.0")).await);
        let rows = feed.rows_from(1);
        assert!(rows[0]["message"].get("user_name").is_none());
        assert!(rows[0]["message"].get("conversation_name").is_none());
        assert_eq!(rows[1]["message"]["user_name"], "Bolin Chen");
        assert_eq!(rows[1]["message"]["conversation_name"], "general");
        let _ = std::fs::remove_dir_all(d);
    }

    /// A fake Web API for the backfill: each method answers from a script keyed by
    /// (method, ts), and every call is recorded.
    type Script = Arc<Mutex<HashMap<(String, String), Vec<Value>>>>;

    async fn fake_api(script: Script, calls: Arc<Mutex<Vec<(String, String)>>>) -> String {
        let api = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let router = axum::Router::new().route(
            "/api/{method}",
            axum::routing::post(
                move |axum::extract::Path(method): axum::extract::Path<String>, body: String| {
                    let (script, calls) = (script.clone(), calls.clone());
                    async move {
                        let form: HashMap<String, String> =
                            url::form_urlencoded::parse(body.as_bytes())
                                .into_owned()
                                .collect();
                        let ts = form.get("ts").cloned().unwrap_or_default();
                        calls.lock().unwrap().push((method.clone(), ts.clone()));
                        let mut s = script.lock().unwrap();
                        let answer = s
                            .get_mut(&(method, ts))
                            .filter(|q| !q.is_empty())
                            .map(|q| q.remove(0))
                            .unwrap_or(json!({"ok": true, "messages": []}));
                        ([("content-type", "application/json")], answer.to_string())
                    }
                },
            ),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        base
    }

    fn root(ts: &str) -> Value {
        json!({"key": format!("message:C1:{ts}"), "conversation": "C1", "message_id": ts})
    }

    #[tokio::test]
    async fn a_backfill_takes_oldest_first_and_reads_a_found_parent_s_replies() {
        let script = Arc::new(Mutex::new(HashMap::new()));
        let calls = Arc::new(Mutex::new(Vec::new()));
        script.lock().unwrap().insert(
            ("conversations.history".into(), String::new()),
            vec![json!({"ok": true, "messages": [
                {"type": "message", "ts": "300.0", "user": "U1", "text": "p",
                 "thread_ts": "300.0", "reply_count": 1},
                {"type": "message", "ts": "200.0", "user": "U1", "text": "a"},
            ]})],
        );
        script.lock().unwrap().insert(
            ("conversations.replies".into(), "300.0".into()),
            vec![json!({"ok": true, "messages": [
                {"type": "message", "ts": "300.0", "user": "U1", "text": "p", "thread_ts": "300.0"},
                {"type": "message", "ts": "310.0", "user": "U1", "text": "r", "thread_ts": "300.0"},
            ]})],
        );
        let base = fake_api(script, calls.clone()).await;
        let d = tmp("backfill");
        let feed = Arc::new(feed_at(&d, &base, ""));
        feed.note_channel_type("C1", "channel");
        feed.take("message:C1:100.0", root("100.0"), "socket")
            .unwrap();
        feed.clone().backfill(None).await;
        let keys: Vec<String> = feed
            .rows_from(2)
            .iter()
            .map(|r| s(r["message"].get("key")))
            .collect();
        assert_eq!(
            keys,
            ["message:C1:200.0", "message:C1:300.0", "message:C1:310.0"]
        );
        let replies: Vec<String> = calls
            .lock()
            .unwrap()
            .iter()
            .filter(|(m, _)| m == "conversations.replies")
            .map(|(_, t)| t.clone())
            .collect();
        assert!(
            replies.contains(&"300.0".to_string()),
            "the found parent's replies are read"
        );
        assert!(
            feed.j.lock().unwrap().gaps.is_empty(),
            "every gap read is cleared"
        );
        let _ = std::fs::remove_dir_all(d);
    }

    #[tokio::test]
    async fn a_failed_backfill_starts_from_its_gap_next_time() {
        let script = Arc::new(Mutex::new(HashMap::new()));
        let calls = Arc::new(Mutex::new(Vec::new()));
        script.lock().unwrap().insert(
            ("conversations.history".into(), String::new()),
            vec![json!({"ok": false, "error": "ratelimited"})],
        );
        let base = fake_api(script, calls).await;
        let d = tmp("gap");
        let feed = Arc::new(feed_at(&d, &base, ""));
        feed.take("message:C1:100.0", root("100.0"), "socket")
            .unwrap();
        feed.clone().backfill(None).await;
        let at = ("C1".to_string(), String::new());
        assert_eq!(feed.j.lock().unwrap().gaps.get(&at).unwrap(), "100.0");
        // A live arrival moves the mark, never the gap; a restart reads it back.
        feed.take("message:C1:500.0", root("500.0"), "socket")
            .unwrap();
        drop(feed);
        let again = Arc::new(feed_at(&d, &base, ""));
        assert_eq!(again.j.lock().unwrap().gaps.get(&at).unwrap(), "100.0");
        again.clone().backfill(None).await;
        assert!(
            !again.j.lock().unwrap().gaps.contains_key(&at),
            "read this time, so cleared"
        );
        let _ = std::fs::remove_dir_all(d);
    }
}
