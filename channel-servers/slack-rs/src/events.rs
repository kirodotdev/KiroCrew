//! The SEP-3415 Events extension (`io.modelcontextprotocol/events`), served from
//! the inbox: `events/list`, `events/poll` and `events/stream`, the same answers
//! as the Python server's (`kirocrew_channel_kit/events.py`).
//!
//! * Only a bot's events key (Kiro Crew's channel host) may use `events/*`; any
//!   other caller gets `Forbidden`, and `server/discover` answers it without the
//!   extension. The model reaches this server with its action key only, so a
//!   harness with its own MCP events never subscribes, and each message is
//!   delivered once.
//! * `Mcp-Name` must equal `params.name` on `events/poll` and `events/stream`.
//! * The ack is the cursor a poll or a stream opens with: the client sends only a
//!   cursor it stored. A cursor sent on a stream is never one, so a stream ends
//!   itself once it has sent one page (`PAGE` events, or the rest of the read that
//!   reached it: each read is a whole page, so a message and the Stop behind it are
//!   never split), after `STREAM_MAX`, or when the client leaves, and the client's
//!   next open acks what it stored.
//! * `message.stop` (poll only) answers Stop presses after its cursor, acks
//!   nothing and never waits: the host asks it while a message is held.
//! * Each occurrence's `_meta` says whether this process read the message from Slack
//!   itself (`io.kirocrew/live`, never for a Stop) and the workspace its token signed
//!   in to. A request that carries the host's nonce gets a MAC over each answer
//!   (`proof.rs`), and the host believes both under it only.
//!
//! rmcp serves a request carrying the 2026-07-28 `_meta` envelope on its own
//! one-shot transport: what the handler sends with `peer.send_notification`
//! before its result goes out on that request's SSE response.

use std::future::Future;
use std::time::Duration;

use rmcp::model::{CustomNotification, CustomRequest, CustomResult, ErrorCode, ServerNotification};
use rmcp::service::RequestContext;
use rmcp::{ErrorData, RoleServer};
use serde_json::value::RawValue;
use serde_json::{Map, Value, json};

use crate::inbox::{Inbox, PAGE};
use crate::proof::Proof;
use crate::util::now_s;

pub const EXTENSION: &str = "io.modelcontextprotocol/events";
const SUBSCRIPTION_ID: &str = "io.modelcontextprotocol/subscriptionId";
const LIVE: &str = "io.kirocrew/live";
const WORKSPACE: &str = "io.kirocrew/workspace";
/// On a stream event: which of the stream's reads of the queue brought it, from 1.
/// Events of one read are what a poll would have answered as one page.
const READ: &str = "io.kirocrew/read";

pub const RECEIVED: &str = "message.received";
pub const STOP: &str = "message.stop";

const FORBIDDEN: i32 = -32024;
const NOT_FOUND: i32 = -32023;
const UNSUPPORTED: i32 = -32026;

/// What a quiet poller is asked to wait; push is the host's own mode.
const NEXT_POLL_MS: u64 = 1_000;
/// The heartbeat granted when the client suggests none, and its bounds.
const HEARTBEAT_MS: u64 = 15_000;
const HEARTBEAT_MIN_MS: u64 = 1_000;
const HEARTBEAT_MAX_MS: u64 = 60_000;
/// The longest cursor text accepted: a decimal row number.
const CURSOR_DIGITS: usize = 18;
/// The longest one stream stays open before it ends itself (the old long poll's 20 s).
const STREAM_MAX: Duration = Duration::from_secs(20);

/// The string `data` fields every event carries; `schema`, its version, is an integer.
const FIELDS: [&str; 17] = [
    "channel_type",
    "account",
    "user_id",
    "user_name",
    "conversation_id",
    "channel_name",
    "thread_id",
    "message_id",
    "text",
    "files",
    "is_mention",
    "kind",
    "action_id",
    "value",
    "person_origin",
    "sender_is_bot",
    "raw_ts",
];

fn forbidden() -> ErrorData {
    ErrorData::new(
        ErrorCode(FORBIDDEN),
        "only Kiro Crew's channel host may use this server's events",
        None,
    )
}

fn invalid(message: &str) -> ErrorData {
    ErrorData::invalid_params(message.to_string(), None)
}

fn payload_schema() -> Value {
    let mut props = Map::new();
    for f in FIELDS {
        props.insert(f.into(), json!({"type": "string"}));
    }
    props.insert("schema".into(), json!({"type": "integer"}));
    json!({
        "type": "object",
        "properties": props,
        "required": FIELDS,
        "additionalProperties": {"type": "string"},
    })
}

/// `events/list`: one page, every type this server offers.
pub fn list() -> Value {
    let no_args = json!({"type": "object", "properties": {}, "additionalProperties": false});
    json!({
        "resultType": "complete",
        "events": [
            {
                "name": RECEIVED,
                "title": "Message received",
                "description": "A Slack message, reaction, button click, Stop press or session \
    rename from someone this bot hears; data.kind tells them apart. What Kiro Crew's channel \
    host subscribes to.",
                "delivery": ["poll", "push"],
                "inputSchema": no_args,
                "payloadSchema": payload_schema(),
            },
            {
                "name": STOP,
                "title": "Stop pressed",
                "description": "Stop presses after the cursor sent, from people this bot hears. \
    Acks nothing: Kiro Crew asks it while a message waits for the running turn.",
                "delivery": ["poll"],
                "inputSchema": no_args,
                "payloadSchema": payload_schema(),
            },
        ],
    })
}

/// A request's checked subscription parameters.
pub struct Sub {
    pub name: String,
    /// `None` for a `null` cursor ("from now").
    pub cursor: Option<i64>,
    pub max_events: Option<u64>,
    pub max_age_ms: Option<u64>,
    pub heartbeat_ms: Option<u64>,
}

fn whole(p: &Map<String, Value>, key: &str, least: u64) -> Result<Option<u64>, ErrorData> {
    let Some(v) = p.get(key).filter(|v| !v.is_null()) else {
        return Ok(None);
    };
    let n = v.as_u64().or_else(|| {
        v.as_f64()
            .filter(|f| f.fract() == 0.0 && *f >= 0.0)
            .map(|f| f as u64)
    });
    match n {
        Some(n) if n >= least && !v.is_boolean() => Ok(Some(n)),
        _ => Err(invalid(&format!(
            "{key} must be a whole number of at least {least}"
        ))),
    }
}

/// The subscription parameters of an `events/poll` or `events/stream`.
pub fn sub(params: &Map<String, Value>) -> Result<Sub, ErrorData> {
    let name = match params.get("name") {
        Some(Value::String(n)) if n == RECEIVED || n == STOP => n.clone(),
        other => {
            let shown = other
                .map(|v| v.to_string())
                .unwrap_or_else(|| "None".into());
            return Err(ErrorData::new(
                ErrorCode(NOT_FOUND),
                format!("no event {shown}"),
                Some(json!({"kind": "event"})),
            ));
        }
    };
    if let Some(a) = params.get("arguments")
        && a != &json!({})
    {
        return Err(invalid(&format!(
            "{name} takes no arguments: send {{}} or none"
        )));
    }
    let cursor = match params.get("cursor") {
        None | Some(Value::Null) => None,
        Some(Value::String(c))
            if !c.is_empty()
                && c.len() <= CURSOR_DIGITS
                && c.bytes().all(|b| b.is_ascii_digit()) =>
        {
            Some(
                c.parse::<i64>()
                    .map_err(|_| invalid("cursor must be a cursor this server gave"))?,
            )
        }
        Some(_) => return Err(invalid("cursor must be a cursor this server gave")),
    };
    Ok(Sub {
        name,
        cursor,
        max_events: whole(params, "maxEvents", 1)?,
        heartbeat_ms: whole(params, "heartbeatMs", 1)?,
        max_age_ms: whole(params, "maxAgeMs", 0)?,
    })
}

/// The `Mcp-Name` routing rule: the header must equal `params.name`.
pub fn header_name_ok(ctx: &RequestContext<RoleServer>, params: &Map<String, Value>) -> bool {
    let Some(parts) = ctx.extensions.get::<axum::http::request::Parts>() else {
        return true; // not over HTTP
    };
    let sent = parts.headers.get("mcp-name").and_then(|v| v.to_str().ok());
    sent.is_some() && sent == params.get("name").and_then(Value::as_str)
}

/// One occurrence as this server sends it, its `_meta` holding *live* and *extra*.
/// *name* renames it (a Stop press read through `message.stop`).
fn occurrence(
    raw: &RawValue,
    live: bool,
    keep_cursor: bool,
    name: Option<&str>,
    extra: &Map<String, Value>,
) -> Value {
    let mut e: Map<String, Value> = serde_json::from_str(raw.get()).unwrap_or_default();
    if !keep_cursor {
        e.remove("cursor");
    }
    if let Some(n) = name {
        e.insert("name".into(), Value::String(n.into()));
    }
    let mut meta = extra.clone();
    meta.insert(LIVE.into(), Value::Bool(live));
    e.insert("_meta".into(), Value::Object(meta));
    Value::Object(e)
}

fn oldest(s: &Sub) -> Option<f64> {
    s.max_age_ms.map(|ms| now_s() - ms as f64 / 1000.0)
}

/// `events/poll`: answers at once.
pub fn poll(inbox: &Inbox, workspace: &str, bot: &str, s: &Sub) -> Value {
    let limit = s.max_events.map_or(PAGE, |n| (n as usize).min(PAGE));
    let mut meta = Map::new();
    meta.insert(WORKSPACE.into(), json!(workspace));
    if s.name == STOP {
        // Its own page position, never an ack.
        let after = s.cursor.unwrap_or_else(|| inbox.fetched());
        let stops = inbox.stops(bot, after);
        let stops = &stops[..stops.len().min(limit)];
        let last = stops.last().map_or(after, |(c, _)| *c);
        return json!({
            "resultType": "complete",
            "events": stops
                .iter()
                .map(|(_, e)| occurrence(e, false, false, Some(STOP), &meta))
                .collect::<Vec<_>>(),
            "cursor": last.to_string(),
            "truncated": false,
            "hasMore": stops.len() == limit && !inbox.stops(bot, last).is_empty(),
            "nextPollMs": NEXT_POLL_MS,
        });
    }
    let (start, truncated) = inbox.open(bot, s.cursor, oldest(s));
    let (evs, last) = inbox.page(bot, start, limit);
    let more = evs.len() == limit && !inbox.page(bot, last, 1).0.is_empty();
    json!({
        "resultType": "complete",
        "events": evs
            .iter()
            .map(|(e, live)| occurrence(e, *live, false, None, &meta))
            .collect::<Vec<_>>(),
        "cursor": last.to_string(),
        "truncated": truncated,
        "hasMore": more,
        "nextPollMs": NEXT_POLL_MS,
    })
}

async fn send(ctx: &RequestContext<RoleServer>, method: &str, params: Value) -> bool {
    let n = CustomNotification::new(method, Some(params));
    ctx.peer
        .send_notification(ServerNotification::CustomNotification(n))
        .await
        .is_ok()
}

/// `events/stream`: `active`, then each event as it is queued, `heartbeat` when
/// quiet, and the final result after one page, `STREAM_MAX`, or the client leaving.
pub async fn stream(
    inbox: &Inbox,
    proof: &Proof,
    nonce: Option<&str>,
    bot: &str,
    s: &Sub,
    ctx: &RequestContext<RoleServer>,
) -> Result<CustomResult, ErrorData> {
    if s.name == STOP {
        return Err(ErrorData::new(
            ErrorCode(UNSUPPORTED),
            format!("{STOP} is not delivered by push"),
            Some(json!({"feature": "deliveryMode", "value": "push"})),
        ));
    }
    let id = serde_json::to_value(&ctx.id).unwrap_or(Value::Null);
    let ct = ctx.ct.clone();
    let mut n = 0;
    let sub = pump(
        inbox,
        &proof.workspace,
        bot,
        s,
        id,
        |method, params| {
            n += 1;
            send(ctx, method, proof.sign(nonce, n, method, params))
        },
        move || ct.clone().cancelled_owned(),
    )
    .await;
    // One page sent, or the time is up: the client's next open acks it.
    Ok(CustomResult::new(
        json!({"resultType": "complete", "_meta": sub}),
    ))
}

/// The body of a stream: every notification goes through *out* (false when the
/// client is gone), and *cancelled* ends it. Returns the stream's `_meta`.
///
/// Each read takes a whole page (`PAGE` events), never what is left of the
/// stream's quota, and the stream ends after the read that reaches it: a message
/// and the Stop pressed right behind it come in one read, as one poll page answers
/// them, so the host never lets that Stop end the turn the message starts.
async fn pump<O, OF, C, CF>(
    inbox: &Inbox,
    workspace: &str,
    bot: &str,
    s: &Sub,
    id: Value,
    mut out: O,
    mut cancelled: C,
) -> Map<String, Value>
where
    O: FnMut(&'static str, Value) -> OF,
    OF: Future<Output = bool>,
    C: FnMut() -> CF,
    CF: Future<Output = ()>,
{
    let beat = Duration::from_millis(
        s.heartbeat_ms
            .unwrap_or(HEARTBEAT_MS)
            .clamp(HEARTBEAT_MIN_MS, HEARTBEAT_MAX_MS),
    );
    let mut sub = Map::new();
    sub.insert(SUBSCRIPTION_ID.into(), id);
    // Subscribed before the start is read, so an event queued in between wakes it.
    let mut changes = inbox.changes();
    let (mut after, truncated) = inbox.open(bot, s.cursor, oldest(s));
    let active = json!({
        "cursor": after.to_string(),
        "truncated": truncated,
        "heartbeatMs": beat.as_millis() as u64,
        "_meta": sub,
    });
    if !out("notifications/events/active", active).await {
        return sub;
    }
    let opened = tokio::time::Instant::now();
    let end = opened + STREAM_MAX;
    let mut quiet_since = opened;
    let mut sent = 0usize;
    let mut reads = 0u64;
    while sent < PAGE && tokio::time::Instant::now() < end {
        changes.borrow_and_update();
        let (evs, last) = inbox.page(bot, after, PAGE);
        reads += 1;
        let mut meta = sub.clone();
        meta.insert(READ.into(), json!(reads));
        meta.insert(WORKSPACE.into(), json!(workspace));
        for (e, live) in &evs {
            if !out(
                "notifications/events/event",
                occurrence(e, *live, true, None, &meta),
            )
            .await
            {
                return sub;
            }
        }
        sent += evs.len();
        let now = tokio::time::Instant::now();
        if !evs.is_empty() {
            quiet_since = now;
        } else if now - quiet_since >= beat {
            // The rows looked at, events or not: the client may store this.
            let hb = json!({"cursor": last.to_string(), "_meta": sub});
            if !out("notifications/events/heartbeat", hb).await {
                break;
            }
            quiet_since = now;
        }
        after = last;
        if sent >= PAGE {
            break;
        }
        let wake = (quiet_since + beat).min(end);
        tokio::select! {
            _ = changes.changed() => {}
            _ = tokio::time::sleep_until(wake) => {}
            _ = cancelled() => break,
        }
    }
    sub
}

/// Dispatch one `events/*` request from a caller already known to hold an events key.
pub async fn handle(
    inbox: &Inbox,
    proof: &Proof,
    bot: Option<&str>,
    request: CustomRequest,
    ctx: RequestContext<RoleServer>,
) -> Result<CustomResult, ErrorData> {
    let method = request.method.as_str();
    if !matches!(method, "events/list" | "events/poll" | "events/stream") {
        return Err(ErrorData::new(
            ErrorCode::METHOD_NOT_FOUND,
            method.to_string(),
            None,
        ));
    }
    let Some(bot) = bot else {
        return Err(forbidden());
    };
    if method == "events/list" {
        return Ok(CustomResult::new(list()));
    }
    let params = match request.params {
        Some(Value::Object(p)) => p,
        None | Some(Value::Null) => Map::new(),
        Some(_) => return Err(invalid("params must be an object")),
    };
    if !header_name_ok(&ctx, &params) {
        return Err(ErrorData::header_mismatch(
            "mcp-name header does not match params.name",
            None,
        ));
    }
    let s = sub(&params)?;
    // rmcp takes a request's `_meta` out of its params.
    let meta = serde_json::to_value(&ctx.meta).unwrap_or(Value::Null);
    let nonce = proof.nonce(&meta);
    let nonce = nonce.as_deref();
    if method == "events/poll" {
        let out = poll(inbox, &proof.workspace, bot, &s);
        Ok(CustomResult::new(proof.sign(nonce, 0, method, out)))
    } else {
        stream(inbox, proof, nonce, bot, &s, &ctx).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn p(v: Value) -> Map<String, Value> {
        v.as_object().unwrap().clone()
    }

    #[test]
    fn subscription_parameters_are_checked() {
        let ok = sub(&p(
            json!({"name": RECEIVED, "cursor": "12", "arguments": {}}),
        ))
        .unwrap();
        assert_eq!((ok.name.as_str(), ok.cursor), (RECEIVED, Some(12)));
        assert_eq!(
            sub(&p(json!({"name": STOP, "cursor": null})))
                .unwrap()
                .cursor,
            None
        );
        let nf = sub(&p(json!({"name": "message.posted"}))).err().unwrap();
        assert_eq!(nf.code.0, NOT_FOUND);
        assert_eq!(nf.data, Some(json!({"kind": "event"})));
        for bad in [
            json!({"name": RECEIVED, "cursor": "-1"}),
            json!({"name": RECEIVED, "cursor": ""}),
            json!({"name": RECEIVED, "cursor": 5}),
            json!({"name": RECEIVED, "cursor": "1".repeat(19)}),
            json!({"name": RECEIVED, "arguments": {"bot": "x"}}),
            json!({"name": RECEIVED, "maxEvents": 0}),
            json!({"name": RECEIVED, "heartbeatMs": 1.5}),
            json!({"name": RECEIVED, "maxAgeMs": true}),
        ] {
            assert_eq!(
                sub(&p(bad.clone())).err().unwrap().code,
                ErrorCode::INVALID_PARAMS,
                "{bad}"
            );
        }
        assert_eq!(
            sub(&p(json!({"name": RECEIVED, "maxEvents": 2.0})))
                .unwrap()
                .max_events,
            Some(2)
        );
    }

    /// A message and a Stop queued behind it, arriving as the 50th and 51st event of
    /// a stream, come in one read (`io.kirocrew/read`), as one poll page answers
    /// them, so the host does not let that Stop end the turn the message starts.
    #[tokio::test]
    async fn a_stream_reads_whole_pages_so_a_message_and_its_stop_share_a_read() {
        use std::cell::RefCell;
        use std::collections::{HashMap, HashSet};

        let allow = HashMap::from([("momo".to_string(), vec!["alice".to_string()])]);
        let (inbox, _) = Inbox::new("slack", "a", allow, None, HashSet::new()).unwrap();
        let msg = |n: usize, kind: &str| {
            json!({"update_id": n, "message": {"message_id": format!("{n}.0"),
                   "conversation": "C1", "user": "alice", "kind": kind, "ts": 1.0}})
        };
        inbox.take(&(1..PAGE).map(|n| msg(n, "message")).collect::<Vec<_>>());
        let frames: RefCell<Vec<Value>> = RefCell::new(Vec::new());
        let s = sub(&p(json!({"name": RECEIVED, "cursor": "0"}))).unwrap();
        pump(
            &inbox,
            "T1",
            "momo",
            &s,
            json!(1),
            |method, params| {
                let mut f = frames.borrow_mut();
                if method == "notifications/events/event" {
                    f.push(params);
                    if f.len() == PAGE - 1 {
                        // Both land together, after the first read.
                        inbox.take(&[msg(PAGE, "message"), msg(PAGE + 1, "stop")]);
                    }
                }
                std::future::ready(true)
            },
            std::future::pending::<()>,
        )
        .await;
        let f = frames.borrow();
        let last: Vec<_> = f[f.len() - 2..]
            .iter()
            .map(|e| (e["data"]["kind"].clone(), e["_meta"][READ].clone()))
            .collect();
        assert_eq!(
            f.len(),
            PAGE + 1,
            "the read that reached the page is sent whole"
        );
        assert_eq!(
            last,
            vec![(json!("message"), json!(2)), (json!("stop"), json!(2))]
        );
    }

    #[test]
    fn a_small_poll_page_ends_its_cursor_at_its_last_event() {
        use std::collections::{HashMap, HashSet};

        let allow = HashMap::from([("momo".to_string(), vec!["alice".to_string()])]);
        let (inbox, _) = Inbox::new("slack", "a", allow, None, HashSet::new()).unwrap();
        inbox.take(&[
            json!({"update_id": 1, "message": {"message_id": "1.0", "user": "alice"}}),
            json!({"update_id": 2, "message": {"message_id": "2.0", "user": "alice", "kind": "stop"}}),
        ]);
        // A poll page of one splits them, as any poll page may; its cursor stops at
        // the message, so the Stop is the next page's and the host's page rule holds.
        let one = sub(&p(json!({"name": RECEIVED, "cursor": "0", "maxEvents": 1}))).unwrap();
        let first = poll(&inbox, "T1", "momo", &one);
        assert_eq!(first["events"].as_array().unwrap().len(), 1);
        assert_eq!(
            (first["cursor"].as_str(), &first["hasMore"]),
            (Some("1"), &json!(true))
        );
    }

    /// Live is this process's own memory of what the feed read from Slack: not a
    /// message's own claim, not a Stop, and nothing read back from the state file.
    #[test]
    fn only_a_message_the_feed_read_itself_is_live_and_no_file_keeps_that() {
        use std::collections::{HashMap, HashSet};

        let d = std::env::temp_dir().join(format!("slrs-events-live-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        let file = d.join("inbox.json");
        let open = || {
            let allow = HashMap::from([("momo".to_string(), vec!["alice".to_string()])]);
            let state = Some(file.clone());
            Inbox::new("slack", "a", allow, state, HashSet::new())
                .unwrap()
                .0
        };
        let row = |n: i64, live: Value, kind: &str| {
            json!({"update_id": n, "live": live, "message": {"message_id": format!("{n}.0"),
                   "user": "alice", "kind": kind, "live": true, "ts": 1.0}})
        };
        let marks = |inbox: &Inbox| -> Vec<Value> {
            let s = sub(&p(json!({"name": RECEIVED, "cursor": "0"}))).unwrap();
            let out = poll(inbox, "T1", "momo", &s);
            let events = out["events"].as_array().unwrap();
            assert!(events.iter().all(|e| e["_meta"][WORKSPACE] == "T1"));
            assert!(events.iter().all(|e| e.get("cursor").is_none()));
            events.iter().map(|e| e["_meta"][LIVE].clone()).collect()
        };
        let inbox = open();
        inbox.take(&[
            row(1, json!(true), "message"),
            row(2, json!(false), "message"),
            row(3, json!("true"), "message"),
            row(4, json!(true), "stop"),
        ]);
        assert_eq!(marks(&inbox), [true, false, false, false]);
        drop(inbox);
        assert_eq!(marks(&open()), [false, false, false, false]);
        let _ = std::fs::remove_dir_all(d);
    }
}
