//! Inbound queue with a cursor, read through the SEP-3415 Events extension
//! (`events.rs`).
//!
//! Same rules and the same state file as the Python `inbox.py`, so the two
//! servers can replace each other on one state dir: a fetched update is written
//! to `inbox.json` (atomic replace) before any poll can see it, and stays until
//! every bot with an allow list has acked past it. Deny by default: a bot sees
//! only senders on its own list; `"*"` lets every sender through, a person or
//! another bot (the bot's own posts are still dropped).

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::Mutex;

use serde_json::value::RawValue;
use serde_json::{Value, json};
use tokio::sync::watch;

use crate::files::{file_rows, files_line};
use crate::owner::{atomic_write, read_state};
use crate::util::{as_f64, clip, clip_v, display_name, log, py_str, stamp_secs, truthy, utc_stamp};

pub const PAGE: usize = 50;
const MAX_TEXT: usize = 8_000;
const MAX_ID: usize = 200;
const MAX_PENDING: usize = 10_000;

/// Whether a bot whose allow list is *allowed* hears this sender.
///
/// `"*"` is every sender, a person or another bot: the gateway bounds how many
/// posts in a row a thread takes from bots heard only through it.
pub fn hears(allowed: &HashSet<String>, user: &str) -> bool {
    allowed.contains(user) || allowed.contains("*")
}

/// `hears` for an event's `data`.
pub fn hears_data(allowed: &HashSet<String>, data: &Value) -> bool {
    hears(allowed, data["user_id"].as_str().unwrap_or(""))
}

/// One queued event, kept as its JSON text plus the fields the filters read
/// (a `Value` tree per event cost about 6 KB; this costs its text size).
struct Pending {
    cursor: i64,
    user: Box<str>,
    is_stop: bool,
    event_id: Box<str>,
    /// When the message was posted (`timestamp`), for `maxAgeMs`.
    ts: f64,
    raw: Box<RawValue>,
    /// This process built it from a message the feed read from Slack itself. Never a
    /// Stop, and kept here only: `save` writes `raw`, so no file can supply it.
    live: bool,
}

/// An event as a page hands it out, and whether it is live (`Pending::live`).
pub type Row = (Box<RawValue>, bool);

impl Pending {
    fn new(event: &Value, live: bool) -> Self {
        let raw = RawValue::from_string(event.to_string()).expect("event JSON");
        let data = &event["data"];
        let is_stop = data["kind"].as_str() == Some("stop");
        Pending {
            cursor: event["cursor"]
                .as_str()
                .and_then(|c| c.parse().ok())
                .unwrap_or(0),
            user: data["user_id"].as_str().unwrap_or("").into(),
            is_stop,
            event_id: event["eventId"].as_str().unwrap_or("").into(),
            ts: event["timestamp"].as_str().map(stamp_secs).unwrap_or(0.0),
            raw,
            live: live && !is_stop,
        }
    }

    fn heard_by(&self, allowed: &HashSet<String>) -> bool {
        hears(allowed, &self.user)
    }
}

struct State {
    acked: HashMap<String, i64>,
    events: Vec<Pending>,
    fetched: i64,
    /// The last cursor the queue cap dropped, so a start before it is `truncated`.
    /// shortcut: kept in memory only, so a restart forgets it; persist it beside
    /// `acked` if a host ever needs that answer across a server restart.
    dropped_to: i64,
}

pub struct Inbox {
    channel: String,
    account: String,
    allow: HashMap<String, HashSet<String>>,
    state_file: Option<PathBuf>,
    own: HashSet<String>,
    st: Mutex<State>,
    changed: watch::Sender<u64>,
}

impl Inbox {
    /// The inbox and the pending events it restored (each grants what a fresh
    /// one does: reply, react, download).
    pub fn new(
        channel: &str,
        account: &str,
        allow: HashMap<String, Vec<String>>,
        state_file: Option<PathBuf>,
        own: HashSet<String>,
    ) -> Result<(Self, Vec<Value>), String> {
        let mut st = State {
            acked: HashMap::new(),
            events: Vec::new(),
            fetched: 0,
            dropped_to: 0,
        };
        let mut restored = Vec::new();
        if let Some(path) = &state_file
            && path.exists()
        {
            let raw = read_state(path).map_err(|e| format!("{}: {e}", path.display()))?;
            let v: Value = serde_json::from_slice(&raw)
                .map_err(|e| format!("{}: not JSON: {e}", path.display()))?;
            st.fetched = v["fetched"].as_i64().unwrap_or(0);
            // An ack saved ahead of the feed (an older build, a hand edit) is dropped:
            // what is queued is delivered again rather than taken as seen.
            if let Some(a) = v["acked"].as_object() {
                for (b, c) in a {
                    let c = c.as_i64().unwrap_or(0);
                    if c <= st.fetched {
                        st.acked.insert(b.clone(), c);
                    }
                }
            }
            if let Some(p) = v["pending"].as_array() {
                st.events = p.iter().map(|e| Pending::new(e, false)).collect();
                restored = p.clone();
            }
        }
        let inbox = Inbox {
            channel: channel.into(),
            account: account.into(),
            allow: allow
                .into_iter()
                .map(|(b, u)| (b, u.into_iter().collect()))
                .collect(),
            state_file,
            own,
            st: Mutex::new(st),
            changed: watch::channel(0).0,
        };
        Ok((inbox, restored))
    }

    pub fn fetched(&self) -> i64 {
        self.st.lock().unwrap().fetched
    }

    pub fn pending(&self) -> usize {
        self.st.lock().unwrap().events.len()
    }

    /// Take a batch of platform updates; returns the new events (for the reply grants).
    pub fn take(&self, ups: &[Value]) -> Vec<Value> {
        let mut added = Vec::new();
        {
            let mut st = self.st.lock().unwrap();
            for u in ups {
                let uid = u["update_id"].as_i64().unwrap_or(0);
                if uid <= st.fetched {
                    continue;
                }
                st.fetched = uid;
                let empty = json!({});
                let m = u.get("message").filter(|m| m.is_object()).unwrap_or(&empty);
                if self.own.contains(&py_str(m.get("user"))) {
                    continue; // the bot's own post echoed back
                }
                let event = self.event(uid, m);
                if !self.allow.values().any(|a| hears_data(a, &event["data"])) {
                    // No bot hears this sender: kept out of the queue, so a flood of
                    // them cannot push a held message past the cap.
                    log("dropped_sender", json!({"eventId": event["eventId"]}));
                    continue;
                }
                st.events
                    .push(Pending::new(&event, u["live"] == Value::Bool(true)));
                added.push(event);
            }
            if st.events.len() > MAX_PENDING {
                // A bot that never polls must not grow the queue without end.
                let dropped = st.events.len() - MAX_PENDING;
                st.dropped_to = st.events[dropped - 1].cursor;
                st.events.drain(..dropped);
                log("queue_overflow", json!({"dropped": dropped}));
            }
            if !ups.is_empty() {
                // Written before anyone can see the events: the feed may already
                // have forgotten them.
                self.save(&st);
            }
        }
        if !added.is_empty() {
            self.changed.send_modify(|n| *n += 1);
        }
        added
    }

    fn event(&self, uid: i64, m: &Value) -> Value {
        let files = file_rows(m.get("files"));
        let file_text = files_line(&files);
        let text_room = MAX_TEXT.saturating_sub(file_text.chars().count());
        let ts = as_f64(m.get("ts"));
        let raw_ts = utc_stamp(ts);
        let message_id = clip_v(m.get("message_id"), MAX_ID);
        let kind = {
            let k = clip_v(m.get("kind"), MAX_ID);
            if k.is_empty() { "message".into() } else { k }
        };
        let is_bot = truthy(m.get("is_bot"));
        let data = json!({
            "schema": 1,
            "channel_type": self.channel,
            "account": self.account,
            "user_id": clip_v(m.get("user"), MAX_ID),
            // Names for memory and addressing, "" when not known; every check
            // (sender list, owner, approver) reads the ids, never these.
            "user_name": display_name(m.get("user_name")),
            "conversation_id": clip_v(m.get("conversation"), MAX_ID),
            "channel_name": display_name(m.get("conversation_name")),
            "thread_id": clip_v(m.get("thread"), MAX_ID),
            "message_id": message_id,
            "text": clip_v(m.get("text"), text_room) + &file_text,
            "files": Value::Array(files).to_string(),
            "is_mention": if truthy(m.get("mentions_bot")) { "true" } else { "false" },
            "kind": kind,
            "action_id": clip_v(m.get("action_id"), MAX_ID),
            "value": clip_v(m.get("value"), MAX_TEXT),
            "person_origin": if is_bot { "false" } else { "true" },
            "sender_is_bot": if is_bot { "true" } else { "false" },
            "raw_ts": raw_ts,
        });
        let key = clip_v(m.get("key"), MAX_ID);
        let event_key = if key.is_empty() {
            clip(&message_id, MAX_ID)
        } else {
            key
        };
        json!({
            "eventId": format!("{}:{}:{}", self.channel, self.account, event_key),
            "name": "message.received",
            "timestamp": raw_ts,
            "data": data,
            "cursor": uid.to_string(),
        })
    }

    fn save(&self, st: &State) {
        let Some(path) = &self.state_file else {
            return;
        };
        let pending: Vec<&RawValue> = st.events.iter().map(|e| e.raw.as_ref()).collect();
        let body = json!({"fetched": st.fetched, "acked": st.acked, "pending": pending});
        // A random O_EXCL temp renamed over the file: a link planted at the path or
        // at a fixed temp name is replaced, never written through.
        atomic_write(path, body.to_string().as_bytes()).expect("write inbox state");
    }

    /// Not a cursor past what was fetched: it names no event this inbox gave out, and
    /// taking it would drop events the host never saw.
    fn ack(&self, bot: &str, cursor: i64) {
        let mut st = self.st.lock().unwrap();
        if cursor > st.fetched || cursor <= *st.acked.get(bot).unwrap_or(&0) {
            return;
        }
        st.acked.insert(bot.into(), cursor);
        let floor = if self.allow.is_empty() {
            cursor
        } else {
            self.allow
                .keys()
                .map(|b| *st.acked.get(b).unwrap_or(&0))
                .min()
                .unwrap_or(0)
        };
        let before = st.events.len();
        st.events.retain(|e| e.cursor > floor);
        self.save(&st);
        if st.events.len() < before {
            trim();
        }
    }

    /// Where delivery starts for a client that opened with *sent*, and whether that
    /// skips events (`truncated`); acks *sent*. `None` is "from now" and acks nothing.
    ///
    /// The start moves past *sent* when this bot's stored ack is past it (the host
    /// lost its cursor file), past rows the queue cap dropped, and past rows older
    /// than *oldest* (`maxAgeMs`). A *sent* past the feed (a host that kept one from
    /// another inbox) names no event here, so delivery starts from this bot's last ack.
    pub fn open(&self, bot: &str, sent: Option<i64>, oldest: Option<f64>) -> (i64, bool) {
        let Some(sent) = sent else {
            return (self.fetched(), false);
        };
        let (begin, sent) = {
            let st = self.st.lock().unwrap();
            let acked = *st.acked.get(bot).unwrap_or(&0);
            let sent = if sent <= st.fetched { sent } else { acked };
            let mut begin = sent.max(acked).max(st.dropped_to);
            let mut truncated = begin > sent;
            if let Some(oldest) = oldest {
                let from = begin;
                for e in st.events.iter().filter(|e| e.cursor > from) {
                    if e.ts >= oldest {
                        break;
                    }
                    begin = e.cursor;
                    truncated = true;
                }
            }
            ((begin, truncated), sent)
        };
        self.ack(bot, sent);
        begin
    }

    /// Up to *limit* events after *after* this bot hears, and the last row looked at
    /// (the cursor stops at the last event returned).
    pub fn page(&self, bot: &str, after: i64, limit: usize) -> (Vec<Row>, i64) {
        let st = self.st.lock().unwrap();
        let empty = HashSet::new();
        let allowed = self.allow.get(bot).unwrap_or(&empty);
        let mut out = Vec::new();
        let mut last = after;
        for e in &st.events {
            let c = e.cursor;
            if c <= after {
                continue;
            }
            if e.heard_by(allowed) {
                if out.len() == limit {
                    break;
                }
                out.push((e.raw.clone(), e.live));
            } else {
                log(
                    "dropped_sender",
                    json!({"bot": bot, "eventId": e.event_id.as_ref()}),
                );
            }
            last = c;
        }
        (out, last)
    }

    /// Stop presses after *after* from people this bot hears (paged by the
    /// caller's own cursor). A Stop answers the turn that is running, so it may not
    /// wait behind a message that waits for that turn to end.
    pub fn stops(&self, bot: &str, after: i64) -> Vec<(i64, Box<RawValue>)> {
        let st = self.st.lock().unwrap();
        let empty = HashSet::new();
        let allowed = self.allow.get(bot).unwrap_or(&empty);
        st.events
            .iter()
            .filter(|e| e.cursor > after && e.is_stop && e.heard_by(allowed))
            .take(PAGE)
            .map(|e| (e.cursor, e.raw.clone()))
            .collect()
    }

    /// A receiver that wakes when new events are queued.
    pub fn changes(&self) -> watch::Receiver<u64> {
        self.changed.subscribe()
    }
}

/// Give freed queue memory back to the system (glibc keeps it otherwise).
fn trim() {
    #[cfg(target_env = "gnu")]
    // SAFETY: malloc_trim only walks the allocator's own free lists.
    unsafe {
        libc::malloc_trim(0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ups(from: i64, n: i64, user: &str) -> Vec<Value> {
        (from..from + n)
            .map(|i| json!({"update_id": i, "message": {"message_id": format!("{i}.0"), "conversation": "C1", "user": user, "text": "t", "ts": 1.0}}))
            .collect()
    }

    fn dir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("slrs-inbox-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    /// An `events/poll` for `message.received` from *cursor*.
    fn poll(inbox: &Inbox, bot: &str, cursor: i64) -> Value {
        let s = crate::events::sub(
            json!({"name": "message.received", "cursor": cursor.to_string()})
                .as_object()
                .unwrap(),
        )
        .unwrap();
        crate::events::poll(inbox, "T1", bot, &s)
    }

    fn allow(pairs: &[(&str, &[&str])]) -> HashMap<String, Vec<String>> {
        pairs
            .iter()
            .map(|(b, us)| (b.to_string(), us.iter().map(|u| u.to_string()).collect()))
            .collect()
    }

    #[tokio::test]
    async fn filters_pages_acks_and_survives_restart() {
        let d = dir("restart");
        let file = d.join("inbox.json");
        let allow = allow(&[("momo", &["alice"]), ("all", &["*"]), ("none", &[])]);
        let own = HashSet::from(["UBOT".to_string()]);
        let (inbox, restored) = Inbox::new(
            "slack",
            "acct",
            allow.clone(),
            Some(file.clone()),
            own.clone(),
        )
        .unwrap();
        assert!(restored.is_empty());
        inbox.take(&ups(1, 60, "alice"));
        inbox.take(&ups(61, 1, "mallory"));
        inbox.take(&ups(62, 1, "UBOT"));
        let page = poll(&inbox, "momo", 0);
        assert_eq!(page["events"].as_array().unwrap().len(), PAGE);
        assert_eq!(page["cursor"], "50");
        assert_eq!(page["hasMore"], true);
        let rest = poll(&inbox, "momo", 50);
        assert_eq!(rest["events"].as_array().unwrap().len(), 10);
        assert_eq!(
            rest["cursor"], "61",
            "the stranger is skipped, not returned"
        );
        assert_eq!(
            poll(&inbox, "none", 0)["events"].as_array().unwrap().len(),
            0
        );
        assert_eq!(
            poll(&inbox, "all", 0)["events"].as_array().unwrap().len(),
            PAGE
        );
        assert_eq!(inbox.pending(), 61, "the bot's own echo is never queued");
        drop(inbox);
        let (again, restored) = Inbox::new("slack", "acct", allow, Some(file), own).unwrap();
        assert_eq!(again.fetched(), 62);
        assert_eq!(again.pending(), 61);
        assert_eq!(
            restored.len(),
            61,
            "restored events are handed back for the grants"
        );
        let e = &poll(&again, "momo", 50)["events"][0];
        assert_eq!(e["eventId"], "slack:acct:51.0");
        assert_eq!(e["data"]["kind"], "message");
        let _ = std::fs::remove_dir_all(d);
    }

    /// Names ride as fields; the sender check reads the id, so a person named after
    /// an allowed id is still not heard.
    #[tokio::test]
    async fn names_are_fields_and_never_decide_who_is_heard() {
        let allow = allow(&[("momo", &["W_OWNER"])]);
        let (inbox, _) = Inbox::new("slack", "a", allow, None, HashSet::new()).unwrap();
        inbox.take(&[
            json!({"update_id": 1, "message": {"message_id": "1.0", "user": "W_OWNER",
                   "conversation": "C1", "user_name": "Zezhen\u{1b} Xu",
                   "conversation_name": "general"}}),
            json!({"update_id": 2, "message": {"message_id": "2.0", "user": "W_MALLORY",
                   "conversation": "C1", "user_name": "W_OWNER"}}),
        ]);
        let got = poll(&inbox, "momo", 0);
        let events = got["events"].as_array().unwrap();
        assert_eq!(events.len(), 1);
        let d = &events[0]["data"];
        assert_eq!(
            (d["user_id"].as_str(), d["user_name"].as_str()),
            (Some("W_OWNER"), Some("Zezhen Xu"))
        );
        assert_eq!(d["channel_name"], "general");
    }

    #[test]
    fn the_wildcard_hears_a_bot_author() {
        let star = HashSet::from(["*".to_string()]);
        let bot = json!({"user_id": "B1", "sender_is_bot": "true"});
        assert!(hears_data(&star, &bot));
        assert!(!hears_data(&HashSet::from(["alice".to_string()]), &bot));
        assert!(!hears_data(&HashSet::new(), &bot));
    }

    #[tokio::test]
    async fn a_bot_author_is_heard_through_the_wildcard_or_its_own_id_and_never_its_own_post() {
        let allow = allow(&[("all", &["*"]), ("named", &["B1"]), ("other", &["alice"])]);
        let own = HashSet::from(["UBOT".to_string(), "BSELF".to_string()]);
        let (inbox, _) = Inbox::new("slack", "a", allow, None, own).unwrap();
        inbox.take(&[
            json!({"update_id": 1, "message": {"message_id": "1.0", "user": "B1", "is_bot": true}}),
            // The bot's own posts, under its user id and under its bot id.
            json!({"update_id": 2, "message": {"message_id": "2.0", "user": "UBOT", "is_bot": true}}),
            json!({"update_id": 3, "message": {"message_id": "3.0", "user": "BSELF", "is_bot": true}}),
        ]);
        for bot in ["all", "named"] {
            let got = poll(&inbox, bot, 0);
            let events = got["events"].as_array().unwrap();
            assert_eq!(events.len(), 1, "{bot} hears the other bot only");
            assert_eq!(events[0]["data"]["user_id"], "B1");
            assert_eq!(events[0]["data"]["sender_is_bot"], "true");
            assert_eq!(events[0]["data"]["person_origin"], "false");
        }
        assert_eq!(
            poll(&inbox, "other", 0)["events"].as_array().unwrap().len(),
            0
        );
    }

    #[test]
    fn a_flood_from_unheard_senders_does_not_evict_a_held_message() {
        let (inbox, _) = Inbox::new(
            "slack",
            "a",
            allow(&[("momo", &["alice"])]),
            None,
            HashSet::new(),
        )
        .unwrap();
        inbox.take(&ups(1, 1, "alice"));
        inbox.take(&ups(2, (MAX_PENDING + 5) as i64, "mallory"));
        assert_eq!(inbox.pending(), 1);
        assert_eq!(inbox.fetched(), (MAX_PENDING + 6) as i64);
    }

    #[test]
    fn the_stop_query_returns_stop_presses_from_people_the_bot_hears() {
        let (inbox, _) = Inbox::new(
            "slack",
            "a",
            allow(&[("momo", &["alice"])]),
            None,
            HashSet::new(),
        )
        .unwrap();
        inbox.take(&[
            json!({"update_id": 1, "message": {"message_id": "1.0", "user": "alice"}}),
            json!({"update_id": 2, "message": {"message_id": "2.0", "user": "alice", "kind": "stop"}}),
            json!({"update_id": 3, "message": {"message_id": "3.0", "user": "bob", "kind": "stop"}}),
        ]);
        let stops = inbox.stops("momo", 0);
        assert_eq!(stops.len(), 1);
        assert_eq!(stops[0].0, 2);
        assert!(inbox.stops("momo", 2).is_empty());
    }

    #[test]
    fn an_open_acks_its_cursor_and_says_when_it_starts_later() {
        let (inbox, _) = Inbox::new(
            "slack",
            "a",
            allow(&[("momo", &["alice"]), ("other", &["alice"])]),
            None,
            HashSet::new(),
        )
        .unwrap();
        inbox.take(&ups(1, 3, "alice"));
        assert_eq!(inbox.open("momo", Some(0), None), (0, false));
        assert_eq!(inbox.open("momo", Some(2), None), (2, false));
        // The host lost its cursor file: the stored ack moves the start.
        assert_eq!(inbox.open("momo", Some(0), None), (2, true));
        // "From now" acks nothing and starts at the newest row.
        assert_eq!(inbox.open("other", None, None), (3, false));
        assert_eq!(inbox.page("other", 0, PAGE).0.len(), 3, "nothing acked");
        // maxAgeMs: rows older than *oldest* are skipped.
        inbox.take(&[
            json!({"update_id": 4, "message": {"message_id": "4.0", "user": "alice",
                            "ts": 2_000_000_000.0}}),
        ]);
        assert_eq!(
            inbox.open("other", Some(0), Some(1_999_999_999.0)),
            (3, true)
        );
        assert_eq!(
            inbox.open("other", Some(3), Some(1_999_999_999.0)),
            (3, false)
        );
    }

    #[test]
    fn a_start_before_rows_the_cap_dropped_is_truncated() {
        let (inbox, _) = Inbox::new(
            "slack",
            "a",
            allow(&[("momo", &["alice"])]),
            None,
            HashSet::new(),
        )
        .unwrap();
        inbox.take(&ups(1, (MAX_PENDING + 2) as i64, "alice"));
        // The start moves past the dropped rows, so a cursor saved from it makes progress.
        assert_eq!(inbox.open("momo", Some(0), None), (2, true));
        assert_eq!(inbox.open("momo", Some(2), None), (2, false));
    }

    #[test]
    fn a_cursor_past_the_feed_starts_from_the_last_ack() {
        let (inbox, _) = Inbox::new(
            "slack",
            "a",
            allow(&[("momo", &["alice"])]),
            None,
            HashSet::new(),
        )
        .unwrap();
        inbox.take(&ups(1, 1, "alice"));
        // A host cursor kept from an inbox that is gone names no event here.
        assert_eq!(inbox.open("momo", Some(50), None), (0, false));
        inbox.take(&ups(2, 1, "alice"));
        assert_eq!(
            inbox.page("momo", 0, PAGE).0.len(),
            2,
            "the queued row and the next"
        );
    }

    #[test]
    fn a_saved_ack_past_the_saved_feed_is_dropped() {
        let d = dir("ahead");
        let file = d.join("inbox.json");
        std::fs::write(
            &file,
            r#"{"fetched": 1, "acked": {"momo": 50}, "pending": []}"#,
        )
        .unwrap();
        let (inbox, _) = Inbox::new(
            "slack",
            "a",
            allow(&[("momo", &["alice"])]),
            Some(file),
            HashSet::new(),
        )
        .unwrap();
        inbox.take(&ups(2, 1, "alice"));
        assert_eq!(inbox.open("momo", Some(1), None), (1, false));
        assert_eq!(inbox.page("momo", 1, PAGE).0.len(), 1);
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn a_planted_inbox_link_is_refused() {
        let d = dir("link");
        let victim = d.join("victim.json");
        std::fs::write(&victim, r#"{"fetched": 7}"#).unwrap();
        let file = d.join("inbox.json");
        std::os::unix::fs::symlink(&victim, &file).unwrap();
        assert!(Inbox::new("slack", "a", HashMap::new(), Some(file), HashSet::new()).is_err());
        let _ = std::fs::remove_dir_all(d);
    }
}
