//! Names for the ids a message carries: `users.info` and `conversations.info`.
//!
//! A name is for the model's memory and for addressing a person; the id stays the
//! source of truth, and no check (owner, approver, sender list) reads a name. A
//! person's message that carries its author's `user_profile` (a bot's, its
//! `bot_profile`) is named from it in `socket::message_update`, with no lookup,
//! and that name is learned for the id (`Names::learn`), so the same person's
//! reactions, clicks and profile-less posts are named without `users:read` too.
//!
//! Both lookups are cached with a TTL; the bot check reads the same `users.info`
//! answer when it is a success, and asks Slack again past a cached failure (that
//! backoff is for names only). A learned name never answers the bot check. A
//! lookup never holds delivery up: it runs as its own task. A live Socket Mode
//! event takes only the names already cached (its ack must not wait), and a
//! backfilled message waits at most `LOOKUP_WAIT`; a missing name leaves the id
//! alone, and the cache fills for the next one. Any error, a missing scope included, answers no
//! name.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::Value;
use tokio::sync::Notify;
use tokio::time::Instant;

use crate::obj;
use crate::slack::Slack;
use crate::util::log;

/// How long a looked-up answer is kept: a renamed person or channel shows within it.
const NAME_TTL: Duration = Duration::from_secs(3600);
/// How long a failed lookup is kept before it is asked again. A user lookup Slack
/// refuses for a missing scope is kept `NAME_TTL`: the app has no `users:read`
/// until its owner adds it, so asking per minute only fills the log.
const ERROR_TTL: Duration = Duration::from_secs(60);
/// The longest a message waits for its names. Socket Mode wants its ack within 3 s.
pub const LOOKUP_WAIT: Duration = Duration::from_millis(1500);
/// Answers kept per kind.
const CACHE_MAX: usize = 5_000;

/// The name a person goes by in Slack: real name, else display name, else handle.
pub fn user_label(info: &Value) -> String {
    [
        info.get("real_name"),
        // A message's own `user_profile` holds `display_name` at its top level.
        info.get("display_name"),
        info.pointer("/profile/real_name"),
        info.pointer("/profile/display_name"),
        info.get("name"),
    ]
    .into_iter()
    .flatten()
    .filter_map(Value::as_str)
    .find(|v| !v.trim().is_empty())
    .unwrap_or("")
    .to_string()
}

type Cache<T> = Arc<Mutex<HashMap<String, (Instant, T)>>>;

fn cached<T: Clone>(cache: &Cache<T>, key: &str) -> Option<T> {
    let c = cache.lock().unwrap();
    c.get(key)
        .filter(|(until, _)| *until > Instant::now())
        .map(|(_, v)| v.clone())
}

fn put<T>(cache: &Cache<T>, key: &str, value: T, ttl: Duration) {
    let mut c = cache.lock().unwrap();
    if c.len() >= CACHE_MAX {
        let now = Instant::now();
        c.retain(|_, (until, _)| *until > now);
        // shortcut: past the cap with nothing expired, the whole cache is dropped
        // rather than the least recently used; keep an LRU if that churns.
        if c.len() >= CACHE_MAX {
            c.clear();
        }
    }
    c.insert(key.to_string(), (Instant::now() + ttl, value));
}

#[derive(Clone, Copy)]
enum Kind {
    User,
    Conversation,
}

#[derive(Clone)]
pub struct Names {
    web: Slack,
    /// user id -> `users.info`'s user object, or None when the lookup failed.
    users: Cache<Option<Value>>,
    /// conversation id -> its name ("" when it could not be read).
    convs: Cache<String>,
    /// user id -> the name a message of theirs carried (already through
    /// `display_name`), for their later events that carry none.
    learned: Cache<String>,
    /// Lookups running, so one id is never asked twice at once.
    flight: Arc<Mutex<HashMap<String, Arc<Notify>>>>,
}

impl Names {
    pub fn new(web: Slack) -> Self {
        Names {
            web,
            users: Arc::default(),
            convs: Arc::default(),
            learned: Arc::default(),
            flight: Arc::default(),
        }
    }

    /// Drop every cached `users.info` answer, as their TTL running out does.
    #[cfg(test)]
    pub fn forget_users(&self) {
        self.users.lock().unwrap().clear();
    }

    /// Remember *name* (from a message's own profile) for *user*'s later events.
    pub fn learn(&self, user: &str, name: &str) {
        if !user.is_empty() && !name.is_empty() {
            put(&self.learned, user, name.to_string(), NAME_TTL);
        }
    }

    /// `users.info`'s user object, or None when the lookup failed. A cached
    /// success is reused; a cached failure is not, so a person whose earlier
    /// lookup failed is asked about again rather than taken for a bot.
    pub async fn user_info(&self, user: &str) -> Option<Value> {
        if let Some(Some(info)) = cached(&self.users, user) {
            return Some(info);
        }
        match self.web.call("users.info", obj! {"user" => user}).await {
            Ok(r) => {
                let info = r.get("user").cloned().unwrap_or(Value::Null);
                put(&self.users, user, Some(info.clone()), NAME_TTL);
                Some(info)
            }
            Err(e) => {
                let no_scope = e.0 == "missing_scope";
                let ttl = if no_scope { NAME_TTL } else { ERROR_TTL };
                log("user_lookup_failed", serde_json::json!({"error": e.0}));
                put(&self.users, user, None, ttl);
                None
            }
        }
    }

    async fn user_name(&self, user: &str) -> String {
        if let Some(info) = cached(&self.users, user) {
            // A cached failure waits out its backoff: no name until it ends.
            return info.map(|i| user_label(&i)).unwrap_or_default();
        }
        self.user_info(user)
            .await
            .map(|i| user_label(&i))
            .unwrap_or_default()
    }

    /// A channel's name, or the person's for a DM; "" when it cannot be read.
    async fn conversation_name(&self, conv: &str) -> String {
        if let Some(name) = cached(&self.convs, conv) {
            return name;
        }
        let ch = match self
            .web
            .call("conversations.info", obj! {"channel" => conv})
            .await
        {
            Ok(r) => r.get("channel").cloned().unwrap_or(Value::Null),
            Err(e) => {
                // A private channel or group DM the token has no read scope for lands
                // here: it keeps its id alone.
                log(
                    "conversation_lookup_failed",
                    serde_json::json!({"error": e.0}),
                );
                put(&self.convs, conv, String::new(), ERROR_TTL);
                return String::new();
            }
        };
        let name = if ch.get("is_im").and_then(Value::as_bool) == Some(true) {
            // The person's name as a sender would get it: cached or learned first,
            // and a failed lookup's backoff holds here too.
            let user = ch.get("user").and_then(Value::as_str).unwrap_or("");
            match self.known(Kind::User, user).filter(|n| !n.is_empty()) {
                Some(name) => name,
                None if user.is_empty() => String::new(),
                None => self.user_name(user).await,
            }
        } else {
            ch.get("name")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string()
        };
        let ttl = if name.is_empty() { ERROR_TTL } else { NAME_TTL };
        put(&self.convs, conv, name.clone(), ttl);
        name
    }

    fn known(&self, kind: Kind, key: &str) -> Option<String> {
        match kind {
            Kind::User => {
                let looked = cached(&self.users, key).flatten().map(|v| user_label(&v));
                match looked.filter(|n| !n.is_empty()) {
                    Some(name) => Some(name),
                    // A learned name answers with no lookup, and so does a failure
                    // still in its backoff (as "").
                    None => cached(&self.learned, key)
                        .or_else(|| cached(&self.users, key).map(|_| String::new())),
                }
            }
            Kind::Conversation => cached(&self.convs, key),
        }
    }

    /// *key*'s name if its lookup answers before *until*, else "".
    async fn bounded(&self, kind: Kind, key: &str, until: Instant) -> String {
        if key.is_empty() {
            return String::new();
        }
        if let Some(name) = self.known(kind, key) {
            return name;
        }
        let tag = match kind {
            Kind::User => format!("u:{key}"),
            Kind::Conversation => format!("c:{key}"),
        };
        let done = {
            let mut flight = self.flight.lock().unwrap();
            if let Some(n) = flight.get(&tag) {
                n.clone()
            } else {
                let n = Arc::new(Notify::new());
                flight.insert(tag.clone(), n.clone());
                let (me, key, n2) = (self.clone(), key.to_string(), n.clone());
                tokio::spawn(async move {
                    match kind {
                        Kind::User => drop(me.user_info(&key).await),
                        Kind::Conversation => drop(me.conversation_name(&key).await),
                    }
                    me.flight.lock().unwrap().remove(&tag);
                    n2.notify_waiters();
                });
                n
            }
        };
        // Made before the second look, so a lookup that ends in between still wakes it.
        let woke = done.notified();
        if let Some(name) = self.known(kind, key) {
            return name;
        }
        if until <= Instant::now() {
            // No wait allowed: answer now, before the lookup task can run, rather
            // than through a timer that may first yield to it.
            return String::new();
        }
        let _ = tokio::time::timeout_at(until, woke).await;
        self.known(kind, key).unwrap_or_default()
    }

    /// (the sender's name, the conversation's name), each "" when not known in time.
    pub async fn names(&self, user: &str, conv: &str, wait: Duration) -> (String, String) {
        let until = Instant::now() + wait;
        tokio::join!(
            self.bounded(Kind::User, user, until),
            self.bounded(Kind::Conversation, conv, until)
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use tokio::net::TcpListener;

    /// A fake Web API answering users.info and conversations.info from *answers*
    /// (method -> body), counting calls; *delay* holds every answer that long.
    async fn api(
        answers: Vec<(&'static str, Value)>,
        delay: Duration,
    ) -> (Slack, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", listener.local_addr().unwrap());
        let calls = Arc::new(Mutex::new(Vec::new()));
        let answers: Arc<HashMap<&'static str, Value>> = Arc::new(answers.into_iter().collect());
        let seen = calls.clone();
        let router = axum::Router::new().route(
            "/api/{method}",
            axum::routing::post(
                move |axum::extract::Path(method): axum::extract::Path<String>| {
                    let (answers, seen) = (answers.clone(), seen.clone());
                    async move {
                        seen.lock().unwrap().push(method.clone());
                        tokio::time::sleep(delay).await;
                        let body = answers
                            .get(method.as_str())
                            .cloned()
                            .unwrap_or(json!({"ok": false, "error": "missing_scope"}));
                        ([("content-type", "application/json")], body.to_string())
                    }
                },
            ),
        );
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        (Slack::new(&base, "xoxb-test", false), calls)
    }

    #[tokio::test]
    async fn names_are_looked_up_once_and_cached() {
        let (web, calls) = api(
            vec![
                (
                    "users.info",
                    json!({"ok": true, "user": {"id": "W1", "real_name": "Bolin Chen"}}),
                ),
                (
                    "conversations.info",
                    json!({"ok": true, "channel": {"id": "C1", "name": "general"}}),
                ),
            ],
            Duration::ZERO,
        )
        .await;
        let names = Names::new(web);
        let got = names.names("W1", "C1", Duration::from_secs(5)).await;
        assert_eq!(got, ("Bolin Chen".into(), "general".into()));
        assert_eq!(names.names("W1", "C1", Duration::from_secs(5)).await, got);
        // The bot check reads the same answer.
        assert!(names.user_info("W1").await.is_some());
        assert_eq!(calls.lock().unwrap().len(), 2);
    }

    #[tokio::test]
    async fn a_missing_scope_answers_no_name_and_is_kept() {
        let (web, calls) = api(vec![], Duration::ZERO).await;
        let names = Names::new(web);
        assert_eq!(
            names.names("W1", "G1", Duration::from_secs(5)).await,
            (String::new(), String::new())
        );
        names.names("W1", "G1", Duration::from_secs(5)).await;
        assert_eq!(
            calls.lock().unwrap().len(),
            2,
            "a failure is not asked again at once"
        );
        // The bot check asks again past a cached failure, and fails closed on its own.
        assert!(names.user_info("W1").await.is_none());
        assert_eq!(calls.lock().unwrap().len(), 3);
    }

    #[tokio::test]
    async fn a_dm_is_named_by_its_person() {
        let (web, _) = api(
            vec![
                (
                    "users.info",
                    json!({"ok": true, "user": {"id": "W1", "profile": {"display_name": "bolin"}}}),
                ),
                (
                    "conversations.info",
                    json!({"ok": true, "channel": {"id": "D1", "is_im": true, "user": "W1"}}),
                ),
            ],
            Duration::ZERO,
        )
        .await;
        let names = Names::new(web);
        assert_eq!(
            names.names("", "D1", Duration::from_secs(5)).await.1,
            "bolin"
        );
    }

    #[tokio::test]
    async fn a_dm_is_named_from_the_name_its_person_was_learned_by() {
        // No users:read: the DM's person is named from the name a message carried.
        let (web, calls) = api(
            vec![(
                "conversations.info",
                json!({"ok": true, "channel": {"id": "D1", "is_im": true, "user": "W1"}}),
            )],
            Duration::ZERO,
        )
        .await;
        let names = Names::new(web);
        names.learn("W1", "Bolin Chen");
        let got = names.names("W1", "D1", Duration::from_secs(5)).await;
        assert_eq!(got, ("Bolin Chen".into(), "Bolin Chen".into()));
        assert_eq!(*calls.lock().unwrap(), ["conversations.info"]);
    }

    #[tokio::test]
    async fn a_slow_lookup_never_holds_the_message() {
        let (web, calls) = api(
            vec![(
                "users.info",
                json!({"ok": true, "user": {"real_name": "Bolin Chen"}}),
            )],
            Duration::from_millis(300),
        )
        .await;
        let names = Names::new(web);
        let first = names.names("W1", "", Duration::from_millis(20)).await;
        assert_eq!(first.0, "", "sent with the id alone");
        let second = names.names("W1", "", Duration::from_millis(20)).await;
        assert_eq!(second.0, "", "still in flight");
        let later = names.names("W1", "", Duration::from_secs(5)).await;
        assert_eq!(later.0, "Bolin Chen", "the cache filled");
        assert_eq!(calls.lock().unwrap().len(), 1, "one lookup, never two");
    }
}
