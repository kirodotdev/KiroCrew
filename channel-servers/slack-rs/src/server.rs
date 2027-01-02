//! The MCP side: one `ServerHandler` over rmcp's Streamable HTTP transport.
//!
//! Who calls is told apart by the bearer key on each HTTP request (the
//! `http::request::Parts` rmcp puts in the request extensions): a bot's action
//! key sees and calls the model tools only, a bot's events key the SEP-3415
//! Events extension (`events.rs`) and `set_posting` only, Kiro Crew's own UI key
//! `post_private_line` only, anything else nothing. A call naming an argument the tool does not
//! declare is refused before it runs, as the Python Guard did.
//!
//! The server holds the line itself, so a bot that calls it with its action key
//! and no facade gets no more than through it: model tools are refused until the
//! host says the bot may post (`set_posting`), every conversation a call names is
//! asked of the posture (Kiro Crew's own tools too), and a model call's text
//! passes Kiro Crew's scrub before it runs.

use std::collections::{HashMap, HashSet};
use std::future::Future;
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, CustomRequest, CustomResult,
    DiscoverResult, ExtensionCapabilities, Implementation, InitializeResult, ListToolsResult,
    PaginatedRequestParams, ServerCapabilities,
};
use rmcp::service::RequestContext;
use rmcp::{ErrorData, RoleServer, ServerHandler};
use serde_json::{Map, Value, json};

use crate::events;
use crate::files::{self, FileError, Gate};
use crate::gate::{Posture, Scrub};
use crate::inbox::{Inbox, hears_data};
use crate::markdown;
use crate::obj;
use crate::proof::Proof;
use crate::slack::{self, Slack};
use crate::socket::SocketFeed;
use crate::tools::{HARNESS, MODEL, ToolDef};
use crate::util::{log, py_str, repr};

const SESSION_STATUSES: [&str; 3] = ["active", "processing", "suspended"];
const TITLE_MAX: usize = 200;
/// How long an upload waits for the edit that formats its comment. Short, since a call
/// that outlives the bot's own timeout reads as a failed upload and is sent again.
const COMMENT_EDIT: Duration = Duration::from_secs(10);
/// Why a further write in one call is refused: the grant or the conversation is gone.
const REVOKED: &str = "Kiro Crew's policy does not let this bot use this channel now";
pub const INSTRUCTIONS: &str = "Slack. A conversation is a Slack channel or DM id, as the message you got names it. \
Threads exist: reply_in_thread with a top-level message id opens a thread under it. \
Reply in the thread a message came from. A thread is about one topic: post news \
about another topic in that topic's own thread or the channel, not where you were asked. \
Reactions, edits of your own messages, history and threads exist{search}. \
Your messages render standard Markdown: **bold**, headings, lists, [text](url) links, \
code blocks and pipe tables show as such; <@U…> mentions and <#C…> channel links work \
too. A message past 12,000 characters is posted as several messages. \
{session}\
A person's attached file shows as a (file) line with its id; download_file saves it \
in your work dir's received/ folder, and upload_file posts a file from your work dir, \
the outbox or the workspace; a file holding a credential is refused. \
Inbound lines start with (reaction), (button), (stop) or (title) when they are \
not a message; (stop) means the person pressed Stop: end the work you are doing. \
There are no polls, no scheduled messages and no message deletes here.";

/// Where each bot may speak in reply-only mode (`SLACK_REPLY_ONLY=1`).
///
/// A message opens its conversation, thread and message only for the bots that
/// hear its sender (`hears`: an id on the bot's list, or anyone under `"*"`), so
/// a sender only another bot hears opens nothing.
#[derive(Default)]
struct BotGrants {
    threads: HashSet<(String, String)>,
    posts: HashSet<(String, String)>,
    targets: HashSet<(String, String)>,
    conversations: HashSet<String>,
    files: HashSet<String>,
}

pub struct ReplyGrants {
    hears: HashMap<String, HashSet<String>>,
    by_bot: Mutex<HashMap<String, BotGrants>>,
}

impl ReplyGrants {
    pub fn new(allow: &HashMap<String, Vec<String>>) -> Self {
        ReplyGrants {
            hears: allow
                .iter()
                .map(|(b, us)| (b.clone(), us.iter().cloned().collect()))
                .collect(),
            by_bot: Mutex::new(HashMap::new()),
        }
    }

    /// What one queued event opens, for each bot that hears its sender.
    pub fn note(&self, data: &Value) {
        let kind = data
            .get("kind")
            .and_then(Value::as_str)
            .unwrap_or("message");
        if kind != "message" {
            return;
        }
        let conv = py_str(data.get("conversation_id"));
        let mid = py_str(data.get("message_id"));
        let thread = py_str(data.get("thread_id"));
        let files: Vec<String> = serde_json::from_str::<Value>(
            data.get("files").and_then(Value::as_str).unwrap_or("[]"),
        )
        .ok()
        .and_then(|v| v.as_array().cloned())
        .map(|fs| {
            fs.iter()
                .filter_map(|f| f.get("id"))
                .map(|i| py_str(Some(i)))
                .collect()
        })
        .unwrap_or_default();
        let mut by_bot = self.by_bot.lock().unwrap();
        for (bot, allowed) in &self.hears {
            if !hears_data(allowed, data) {
                continue;
            }
            let g = by_bot.entry(bot.clone()).or_default();
            g.threads
                .insert(pair(&conv, if thread.is_empty() { &mid } else { &thread }));
            g.targets.insert(pair(&conv, &mid));
            g.conversations.insert(conv.clone());
            g.files.extend(files.iter().cloned());
        }
    }

    fn own(&self, bot: &str, conv: &str, ts: &str) {
        let mut by_bot = self.by_bot.lock().unwrap();
        by_bot
            .entry(bot.into())
            .or_default()
            .posts
            .insert(pair(conv, ts));
    }

    fn file_ok(&self, bot: &str, file_id: &str) -> bool {
        let by_bot = self.by_bot.lock().unwrap();
        by_bot.get(bot).is_some_and(|g| g.files.contains(file_id))
    }

    fn allows(&self, bot: &str, kind: &str, conv: &str, ts: &str) -> bool {
        let by_bot = self.by_bot.lock().unwrap();
        let Some(g) = by_bot.get(bot) else {
            return false;
        };
        let at = pair(conv, ts);
        match kind {
            "send" => g.conversations.contains(conv),
            "reply" => g.threads.contains(&at) || g.conversations.contains(conv),
            "edit" => g.posts.contains(&at),
            _ => g.targets.contains(&at) || g.posts.contains(&at),
        }
    }
}

pub struct App {
    pub slack: Slack,
    /// What this process vouches for its events answers with.
    pub proof: Proof,
    pub token: String,
    pub reply_only: bool,
    pub instructions: String,
    pub keys: HashMap<String, (String, &'static str)>,
    pub tools: Vec<ToolDef>,
    pub inbox: Inbox,
    pub feed: Option<Arc<SocketFeed>>,
    pub grants: ReplyGrants,
    /// The bots Kiro Crew's policy lets post now (`set_posting`).
    pub posting: Mutex<HashSet<String>>,
    /// The posture gate (real Slack): every conversation a call names is asked.
    pub posture: Option<Arc<Posture>>,
    /// Kiro Crew's text scrub for a model call's arguments.
    pub scrub: Option<Arc<Scrub>>,
    pub work_dirs: HashMap<String, PathBuf>,
    pub gate: Option<Gate>,
    pub file_max: u64,
    pub file_hosts: Vec<String>,
}

type ToolResult = Result<Value, String>;

fn arg<'a>(a: &'a Map<String, Value>, k: &str) -> &'a str {
    a.get(k).and_then(Value::as_str).unwrap_or("")
}

fn int(a: &Map<String, Value>, k: &str) -> i64 {
    a.get(k).and_then(Value::as_i64).unwrap_or(0)
}

fn pair(a: &str, b: &str) -> (String, String) {
    (a.to_string(), b.to_string())
}

/// The `block_id` of a line for one person, which Kiro Crew writes with
/// `post_private_line`, as the Python server's `private_line.py`, which says why each rule
/// here is so. It stays in a direct message's history.
const PRIVATE_LINE: &str = "kirocrew_private_line";
/// What such a message says anywhere its blocks are not shown.
const STAND_IN: &str = "Kiro Crew sent you a private message.";

/// Whether *said* is the marked block, or has it anywhere inside.
fn holds_line(said: &Value) -> bool {
    match said {
        Value::Object(parts) => {
            parts.get("block_id").and_then(Value::as_str) == Some(PRIVATE_LINE)
                || parts.values().any(holds_line)
        }
        Value::Array(items) => items.iter().any(holds_line),
        _ => false,
    }
}

/// *said* with no private line in it, as the Python server's `without_lines`: a marked
/// block goes, and so does an attachment that holds one (a message that quotes the line).
fn without_lines(mut said: Value) -> Value {
    match &mut said {
        Value::Array(items) => {
            for item in items {
                *item = without_lines(item.take());
            }
        }
        Value::Object(parts) => {
            for (name, part) in parts.iter_mut() {
                match part {
                    Value::Array(items) if name == "blocks" || name == "attachments" => {
                        items.retain(|item| !holds_line(item));
                    }
                    _ => *part = without_lines(part.take()),
                }
            }
        }
        _ => {}
    }
    said
}

impl App {
    fn check(&self, bot: &str, kind: &str, conv: &str, ts: &str) -> Result<(), String> {
        if !self.reply_only || self.grants.allows(bot, kind, conv, ts) {
            return Ok(());
        }
        Err(format!(
            "not allowed here: this bot may {kind} only in a conversation a person \
             it hears wrote in, on its own posts or on such a person's message"
        ))
    }

    async fn api(&self, method: &str, body: Map<String, Value>) -> ToolResult {
        self.slack
            .call(method, body)
            .await
            .map_err(|e| format!("slack {method}: {}", e.0))
    }

    /// Refuse a bot's edit of a private line, and of a message Slack does not show.
    async fn check_edit(&self, conv: &str, mid: &str) -> Result<(), String> {
        if !conv.starts_with('D') {
            return Ok(());
        }
        let asked = obj! {"channel" => conv, "ts" => mid, "limit" => 1};
        let r = self.api("conversations.replies", asked).await?;
        let messages = r.get("messages").and_then(Value::as_array);
        let is_it = |m: &&Value| m.get("ts").and_then(Value::as_str) == Some(mid);
        match messages.into_iter().flatten().find(is_it) {
            None => {
                Err("Slack shows no message with that message_id here, so it was not edited".into())
            }
            Some(m) if holds_line(m) => {
                Err("Kiro Crew wrote that message, so this bot cannot edit it".into())
            }
            Some(_) => Ok(()),
        }
    }

    fn own_post(&self, bot: &str, conv: &str, r: &Value) -> String {
        let ts = py_str(r.get("ts"));
        let ts = if ts.is_empty() { "None".into() } else { ts };
        self.grants.own(bot, conv, &ts);
        ts
    }

    /// Kiro Crew's grant and conversation policy, asked again before a further write.
    async fn may_write(&self, bot: &str, conv: &str) -> bool {
        if !self.posting.lock().unwrap().contains(bot) {
            return false;
        }
        if let Some(p) = &self.posture {
            let (p, c) = (p.clone(), conv.to_string());
            let ok = tokio::task::spawn_blocking(move || p.conversation(&c))
                .await
                .unwrap_or(false);
            if !ok {
                return false;
            }
        }
        // Asked again: set_posting(false) may have landed during the wait above.
        self.posting.lock().unwrap().contains(bot)
    }

    /// One post or edit; a block Slack refuses is sent again as its text alone.
    async fn write(&self, bot: &str, method: &str, mut body: Map<String, Value>) -> ToolResult {
        let conv = body
            .get("channel")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let may = || -> Pin<Box<dyn Future<Output = bool> + Send + '_>> {
            Box::pin(self.may_write(bot, &conv))
        };
        match self.slack.call_may(method, body.clone(), &may).await {
            Ok(v) => Ok(v),
            Err(e) if e.0 == slack::REVOKED_ERROR => Err(REVOKED.into()),
            Err(e)
                if body
                    .get("blocks")
                    .and_then(Value::as_array)
                    .is_some_and(|b| !b.is_empty())
                    && markdown::BLOCK_REFUSALS.contains(&e.0.as_str()) =>
            {
                if !self.may_write(bot, &conv).await {
                    return Err(REVOKED.into());
                }
                // An edit clears the refused message's old blocks; a new post has none.
                if method == "chat.update" {
                    body.insert("blocks".into(), json!([]));
                } else {
                    body.remove("blocks");
                }
                match self.slack.call_may(method, body, &may).await {
                    Ok(v) => Ok(v),
                    Err(e) if e.0 == slack::REVOKED_ERROR => Err(REVOKED.into()),
                    Err(e) => Err(format!("slack {method}: {}", e.0)),
                }
            }
            Err(e) => Err(format!("slack {method}: {}", e.0)),
        }
    }

    /// Post the text in `a`, cut into several messages when it passes the block cap.
    async fn post(
        &self,
        bot: &str,
        conv: &str,
        a: &Map<String, Value>,
        thread: Option<&str>,
    ) -> Result<Vec<String>, String> {
        let parts = markdown::bodies(arg(a, "text"), arg(a, "format"))?;
        let total = parts.len();
        let mut ids: Vec<String> = Vec::new();
        for mut body in parts {
            if !ids.is_empty() && !self.may_write(bot, conv).await {
                // Kiro Crew revoked posting while the earlier parts were in flight.
                return Err(format!(
                    "{REVOKED}; parts 1-{} of {total} were posted first (message_ids {})",
                    ids.len(),
                    ids.join(", ")
                ));
            }
            body.insert("channel".into(), json!(conv));
            if let Some(t) = thread {
                body.insert("thread_ts".into(), json!(t));
            }
            let r = match self.write(bot, "chat.postMessage", body).await {
                Ok(r) => r,
                Err(e) if ids.is_empty() => return Err(e),
                // The parts already posted stay; say which, so a retry sends only the rest.
                Err(e) => {
                    return Err(format!(
                        "{e}; parts 1-{} of {total} were posted first (message_ids {})",
                        ids.len(),
                        ids.join(", ")
                    ));
                }
            };
            ids.push(self.own_post(bot, conv, &r));
        }
        Ok(ids)
    }

    /// Edit an upload's comment, posted as text, into its `markdown` block.
    ///
    /// `files.completeUploadExternal` takes `blocks` but fails on a `markdown` one
    /// (slackapi/python-slack-sdk#1756) with `internal_error`, after which the file may
    /// or may not be up, so the block is never sent there. The upload has already succeeded.
    async fn format_comment(&self, bot: &str, conv: &str, ts: &str, mut body: Map<String, Value>) {
        body.insert("channel".into(), json!(conv));
        body.insert("ts".into(), json!(ts));
        let may = || -> Pin<Box<dyn Future<Output = bool> + Send + '_>> {
            Box::pin(self.may_write(bot, conv))
        };
        let edit = async {
            if !self.may_write(bot, conv).await {
                return Err(slack::ApiError(slack::REVOKED_ERROR.into()));
            }
            self.slack.call_may("chat.update", body, &may).await
        };
        let error = match tokio::time::timeout(COMMENT_EDIT, edit).await {
            Ok(Ok(_)) => return,
            Ok(Err(e)) => e.0,
            Err(_) => "timeout".into(),
        };
        log(
            "file_comment_edit_unconfirmed",
            json!({"conversation": conv, "error": error}),
        );
    }

    fn folder_of(&self, bot: &str) -> Result<PathBuf, String> {
        let folder = self
            .work_dirs
            .get(bot)
            .ok_or("this bot has no work dir (CHANNEL_WORK_DIRS), so no file tools")?;
        std::fs::create_dir_all(folder).map_err(|e| format!("{}", e.kind()))?;
        Ok(folder.clone())
    }

    async fn run_tool(&self, name: &str, bot: &str, a: &Map<String, Value>) -> ToolResult {
        let conv = arg(a, "conversation");
        match name {
            "send_message" => {
                self.check(bot, "send", conv, "")?;
                let ids = self.post(bot, conv, a, None).await?;
                let mut out = json!({"message_id": ids[0], "conversation": conv});
                if ids.len() > 1 {
                    out["message_ids"] = json!(ids);
                }
                Ok(out)
            }
            "reply_in_thread" => {
                let thread = arg(a, "thread_id");
                self.check(bot, "reply", conv, thread)?;
                let ids = self.post(bot, conv, a, Some(thread)).await?;
                let mut out =
                    json!({"message_id": ids[0], "conversation": conv, "thread_id": thread});
                if ids.len() > 1 {
                    out["message_ids"] = json!(ids);
                }
                Ok(out)
            }
            "update_message" => {
                let mid = arg(a, "message_id");
                self.check(bot, "edit", conv, mid)?;
                self.check_edit(conv, mid).await?;
                if !self.may_write(bot, conv).await {
                    // Kiro Crew revoked posting while Slack was asked about the message.
                    return Err(REVOKED.into());
                }
                let mut body = markdown::update_body(arg(a, "text"), arg(a, "format"))?;
                body.insert("channel".into(), json!(conv));
                body.insert("ts".into(), json!(mid));
                self.write(bot, "chat.update", body).await?;
                Ok(json!({"ok": true}))
            }
            "add_reaction" => {
                let mid = arg(a, "message_id");
                self.check(bot, "react", conv, mid)?;
                let emoji = arg(a, "emoji").trim_matches(':');
                self.api(
                    "reactions.add",
                    obj! {"channel" => conv, "timestamp" => mid, "name" => emoji},
                )
                .await?;
                Ok(json!({"ok": true}))
            }
            "read_history" => {
                let limit = int(a, "limit").clamp(1, 200);
                let r = self
                    .api(
                        "conversations.history",
                        obj! {"channel" => conv, "limit" => limit},
                    )
                    .await?;
                let messages = r.get("messages").cloned().unwrap_or(json!([]));
                Ok(json!({"messages": without_lines(messages)}))
            }
            "read_thread" => {
                let limit = int(a, "limit").clamp(1, 200);
                let r = self
                    .api(
                        "conversations.replies",
                        obj! {"channel" => conv, "ts" => arg(a, "thread_id"), "limit" => limit},
                    )
                    .await?;
                let messages = r.get("messages").cloned().unwrap_or(json!([]));
                Ok(json!({"messages": without_lines(messages)}))
            }
            "search" => {
                let limit = int(a, "limit").clamp(1, 100);
                let r = self
                    .api(
                        "search.messages",
                        obj! {"query" => arg(a, "query"), "count" => limit},
                    )
                    .await?;
                let matches = r.pointer("/messages/matches").cloned().unwrap_or(json!([]));
                Ok(json!({"messages": without_lines(matches)}))
            }
            "set_session_status" => {
                let status = arg(a, "status");
                if !SESSION_STATUSES.contains(&status) {
                    let mut all = SESSION_STATUSES.to_vec();
                    all.sort();
                    return Err(format!("status must be one of {}", all.join(", ")));
                }
                let thread = arg(a, "thread_id");
                let mut wher = obj! {"channel_id" => conv};
                if !thread.is_empty() {
                    wher.insert("thread_ts".into(), json!(thread));
                }
                let mut body = wher.clone();
                body.insert("status".into(), json!(status));
                self.api("agents.sessions.setStatus", body).await?;
                let title: String = arg(a, "title").trim().chars().take(TITLE_MAX).collect();
                if !title.is_empty() {
                    if let Some(feed) = &self.feed {
                        feed.own_titles
                            .lock()
                            .unwrap()
                            .insert(pair(conv, thread), title.clone());
                    }
                    let mut body = wher;
                    body.insert("title".into(), json!(title));
                    self.api("agents.sessions.rename", body).await?;
                }
                Ok(json!({"ok": true}))
            }
            "upload_file" => {
                let folder = self.folder_of(bot)?;
                let Some(gate) = &self.gate else {
                    return Err(
                        "no file check is configured (CHANNEL_FILE_GATE), so no uploads".into(),
                    );
                };
                let thread = arg(a, "thread_id");
                if thread.is_empty() {
                    self.check(bot, "send", conv, thread)?;
                } else {
                    self.check(bot, "reply", conv, thread)?;
                }
                let comment = arg(a, "comment");
                let body = if comment.is_empty() {
                    Map::new()
                } else {
                    markdown::update_body(comment, "markdown")?
                };
                let r = files::upload(
                    &self.slack,
                    gate,
                    bot,
                    &folder,
                    self.file_max,
                    conv,
                    arg(a, "path"),
                    thread,
                    arg(a, "title"),
                    arg(&body, "text"),
                )
                .await
                .map_err(|e| match e {
                    FileError::Refused(m) | FileError::Io(m) => m,
                    FileError::Slack(m) => format!("slack files upload: {m}"),
                })?;
                log(
                    "file_upload",
                    json!({"conversation": conv, "size": r["size"]}),
                );
                if let Some(ts) = r["message_id"].as_str() {
                    self.grants.own(bot, conv, ts);
                    let blocks = body.get("blocks").and_then(Value::as_array);
                    if blocks.is_some_and(|b| !b.is_empty()) {
                        self.format_comment(bot, conv, ts, body).await;
                    }
                }
                Ok(r)
            }
            "download_file" => {
                let folder = self.folder_of(bot)?;
                let fid = arg(a, "file_id");
                if self.reply_only && !self.grants.file_ok(bot, fid) {
                    return Err("not allowed here: only a file a person posted to this bot".into());
                }
                let r = files::download(
                    &self.slack,
                    &self.token,
                    &folder,
                    self.file_max,
                    fid,
                    &self.file_hosts,
                    self.posture.as_ref(),
                )
                .await
                .map_err(|e| match e {
                    FileError::Refused(m) => m,
                    FileError::Slack(m) => format!("slack files.info: {m}"),
                    FileError::Io(m) => format!("download failed: {m}"),
                })?;
                log("file_download", json!({"file_id": fid, "size": r["size"]}));
                Ok(r)
            }
            "set_posting" => {
                let mut posting = self.posting.lock().unwrap();
                if a.get("allowed") == Some(&Value::Bool(true)) {
                    posting.insert(bot.to_string());
                } else {
                    posting.remove(bot);
                }
                Ok(json!({"ok": true}))
            }
            "post_private_line" => {
                let (text, user, thread) = (arg(a, "text"), arg(a, "user"), arg(a, "thread_id"));
                let mut body = obj! {"channel" => conv};
                if !thread.is_empty() {
                    body.insert("thread_ts".into(), json!(thread));
                }
                // A Slack one-to-one direct message's id starts with `D`.
                let method = if conv.starts_with('D') {
                    let said = json!({"type": "mrkdwn", "text": text});
                    body.insert("text".into(), json!(STAND_IN));
                    body.insert(
                        "blocks".into(),
                        json!([{"type": "section", "block_id": PRIVATE_LINE, "text": said}]),
                    );
                    "chat.postMessage"
                } else if user.is_empty() {
                    return Err(
                        "a line outside a direct message must name the person who sees it".into(),
                    );
                } else {
                    body.insert("user".into(), json!(user));
                    body.insert("text".into(), json!(text));
                    "chat.postEphemeral"
                };
                self.api(method, body).await?;
                Ok(json!({"ok": true}))
            }
            other => Err(format!("Unknown tool: {other}")),
        }
    }
}

#[derive(Clone)]
pub struct Handler(pub Arc<App>);

fn caller(app: &App, ctx: &RequestContext<RoleServer>) -> Option<(String, &'static str)> {
    let parts = ctx.extensions.get::<axum::http::request::Parts>()?;
    let raw = parts.headers.get("authorization")?.to_str().ok()?;
    let key = raw.strip_prefix("Bearer ").unwrap_or(raw).trim();
    if key.is_empty() {
        return None;
    }
    app.keys.get(key).cloned()
}

fn text_result(text: String, is_error: bool) -> CallToolResult {
    let r: CallToolResult = serde_json::from_value(json!({
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }))
    .expect("tool result shape");
    r
}

impl ServerHandler for Handler {
    fn get_info(&self) -> InitializeResult {
        InitializeResult::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(Implementation::new("kirocrew-channel-slack", "0.1.0"))
            .with_instructions(self.0.instructions.clone())
    }

    /// The Events extension is advertised to a bot's events key only: a harness
    /// or the auto events probe, which reach this server with the action key, see none.
    async fn discover(&self, ctx: RequestContext<RoleServer>) -> Result<DiscoverResult, ErrorData> {
        let mut info = self.get_info();
        if caller(&self.0, &ctx).map(|w| w.1) == Some(HARNESS) {
            let mut ext = ExtensionCapabilities::new();
            ext.insert(events::EXTENSION.into(), Map::new());
            info.capabilities.extensions = Some(ext);
        }
        Ok(DiscoverResult::from_server_info(
            self.supported_protocol_versions().into_owned(),
            info,
        ))
    }

    async fn on_custom_request(
        &self,
        request: CustomRequest,
        ctx: RequestContext<RoleServer>,
    ) -> Result<CustomResult, ErrorData> {
        let bot = caller(&self.0, &ctx)
            .filter(|w| w.1 == HARNESS)
            .map(|w| w.0);
        events::handle(&self.0.inbox, &self.0.proof, bot.as_deref(), request, ctx).await
    }

    async fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        ctx: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        let audience = caller(&self.0, &ctx).map(|w| w.1);
        let tools: Vec<Value> = self
            .0
            .tools
            .iter()
            .filter(|t| Some(t.audience) == audience)
            .map(ToolDef::wire)
            .collect();
        serde_json::from_value(json!({"tools": tools}))
            .map_err(|e| ErrorData::internal_error(e.to_string(), None))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        ctx: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let app = &self.0;
        let name = request.name.to_string();
        let Some((bot, audience)) = caller(app, &ctx) else {
            return Ok(text_result(
                "this caller is not allowed to use this channel".into(),
                true,
            )
            .into());
        };
        let Some(tool) = app
            .tools
            .iter()
            .find(|t| t.name == name && t.audience == audience)
        else {
            return Ok(
                text_result(format!("no tool {} on this channel", repr(&name)), true).into(),
            );
        };
        let mut args = request.arguments.unwrap_or_default();
        if let Some(msg) = tool.unknown_args(&args) {
            return Ok(text_result(msg, true).into());
        }
        if audience == MODEL && !app.posting.lock().unwrap().contains(&bot) {
            return Ok(text_result(
                "Kiro Crew's policy does not let this bot use this channel now".into(),
                true,
            )
            .into());
        }
        // Every caller, Kiro Crew's own tools included: a conversation the policy
        // refuses gets nothing from this server.
        if let (Some(posture), Some(Value::String(conv))) = (&app.posture, args.get("conversation"))
        {
            let (p, c) = (posture.clone(), conv.clone());
            let ok = tokio::task::spawn_blocking(move || p.conversation(&c))
                .await
                .unwrap_or(false);
            if !ok {
                return Ok(text_result(
                    format!(
                        "Kiro Crew's policy does not allow conversation {}",
                        repr(conv)
                    ),
                    true,
                )
                .into());
            }
        }
        if audience == MODEL
            && let Some(scrub) = &app.scrub
        {
            let (s, raw) = (scrub.clone(), args.clone());
            match tokio::task::spawn_blocking(move || s.args(&raw)).await {
                Ok(Some(clean)) => args = clean,
                _ => {
                    return Ok(text_result(
                        "Kiro Crew's text scrub could not run, so nothing was sent".into(),
                        true,
                    )
                    .into());
                }
            }
        }
        let bound = match tool.bind(&args) {
            Ok(b) => b,
            Err(msg) => {
                return Ok(text_result(format!("Error executing tool {name}: {msg}"), true).into());
            }
        };
        // Each tool checks its caller kind again, as the Python tools did.
        if (audience == MODEL) != (tool.audience == MODEL) {
            return Ok(text_result(
                format!(
                    "Error executing tool {name}: this caller is not allowed to use this channel"
                ),
                true,
            )
            .into());
        }
        let result = match app.run_tool(&name, &bot, &bound).await {
            Ok(v) => {
                let text = serde_json::to_string_pretty(&v).unwrap_or_default();
                let r: CallToolResult = serde_json::from_value(json!({
                    "content": [{"type": "text", "text": text}],
                    "isError": false,
                    "structuredContent": v,
                }))
                .expect("tool result shape");
                r
            }
            Err(msg) => text_result(format!("Error executing tool {name}: {msg}"), true),
        };
        Ok(result.into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::OnceLock;
    use std::sync::atomic::{AtomicUsize, Ordering};

    fn app_at(base: &str) -> App {
        let (inbox, _) = Inbox::new("slack", "a", HashMap::new(), None, HashSet::new()).unwrap();
        App {
            proof: Proof::new(None, String::new()),
            slack: Slack::new(base, "xoxb-fake", false),
            token: "xoxb-fake".into(),
            reply_only: false,
            instructions: String::new(),
            keys: HashMap::new(),
            tools: Vec::new(),
            inbox,
            feed: None,
            grants: ReplyGrants::new(&HashMap::new()),
            posting: Mutex::new(HashSet::from(["momo".to_string()])),
            posture: None,
            scrub: None,
            work_dirs: HashMap::new(),
            gate: None,
            file_max: 0,
            file_hosts: Vec::new(),
        }
    }

    /// A line for one person stays in a direct message's history: the bot reads that
    /// something is there, not the line, and all other text as Slack gave it.
    #[test]
    fn a_read_leaves_a_private_line_out() {
        let line = json!({"type": "section", "block_id": PRIVATE_LINE,
                          "text": {"type": "mrkdwn", "text": "open this: a-link"}});
        let other = json!({"type": "section", "block_id": "b1", "text": {"text": PRIVATE_LINE}});
        let quote = json!({"text": "q", "message_blocks": [{"message": {"blocks": [line]}}]});
        let read = without_lines(json!([
            {"user": "UB", "ts": "1.0", "text": "private", "blocks": [line, other]},
            {"user": "W1", "text": PRIVATE_LINE, "attachments": [quote, {"text": "a"}],
             "root": {"user": "UB", "text": "private", "blocks": [line]}},
        ]));
        assert_eq!(
            read,
            json!([
                {"user": "UB", "ts": "1.0", "text": "private", "blocks": [other]},
                {"user": "W1", "text": PRIVATE_LINE, "attachments": [{"text": "a"}],
                 "root": {"user": "UB", "text": "private", "blocks": []}},
            ])
        );
    }

    /// The line goes out as the Python server writes it, and the bot can edit its own
    /// posts in that direct message and not the line, in a thread too. An edit is not
    /// sent when Kiro Crew turns posting off while Slack is asked about the message.
    #[tokio::test]
    async fn a_private_line_is_posted_and_the_bot_cannot_edit_it() {
        let api = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let seen: Arc<Mutex<Vec<(String, Value)>>> = Arc::default();
        let revoke: Arc<OnceLock<Arc<App>>> = Arc::default();
        let (log, cell) = (seen.clone(), revoke.clone());
        let router = axum::Router::new().route(
            "/api/{method}",
            axum::routing::post(
                move |axum::extract::Path(method): axum::extract::Path<String>, raw: String| {
                    let (log, cell) = (log.clone(), cell.clone());
                    async move {
                        if let Some(app) = cell.get() {
                            app.posting.lock().unwrap().remove("momo");
                        }
                        // `conversations.replies` is the one form call here.
                        let body = serde_json::from_str(&raw).unwrap_or(json!(raw));
                        log.lock().unwrap().push((method, body));
                        let line = json!({"type": "section", "block_id": PRIVATE_LINE});
                        let messages = json!([
                            {"ts": "1.0", "blocks": [line]},
                            {"ts": "2.0", "blocks": [], "text": PRIVATE_LINE},
                        ]);
                        json!({"ok": true, "ts": "9.0", "messages": messages}).to_string()
                    }
                },
            ),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let app = Arc::new(app_at(&base));
        let run = async |tool: &str, args: Value| {
            let all = crate::tools::catalog(false, 0, true, false);
            let tool = all.iter().find(|t| t.name == tool).unwrap();
            let bound = tool.bind(args.as_object().unwrap()).unwrap();
            app.run_tool(tool.name, "momo", &bound).await
        };
        let line = "post_private_line";
        let in_dm = json!({"conversation": "D1", "text": "a-link", "thread_id": "1.5"});
        run(line, in_dm).await.unwrap();
        let named = json!({"conversation": "C1", "text": "a-link", "user": "U1"});
        run(line, named).await.unwrap();
        let nobody = json!({"conversation": "C1", "text": "a-link"});
        assert!(
            run(line, nobody)
                .await
                .unwrap_err()
                .contains("must name the person")
        );
        let said = json!([{"type": "section", "block_id": PRIVATE_LINE,
                           "text": {"type": "mrkdwn", "text": "a-link"}}]);
        assert_eq!(
            *seen.lock().unwrap(),
            [
                (
                    "chat.postMessage".into(),
                    json!({"channel": "D1", "thread_ts": "1.5", "text": STAND_IN, "blocks": said,
                        "unfurl_links": false, "unfurl_media": false})
                ),
                (
                    "chat.postEphemeral".into(),
                    json!({"channel": "C1", "user": "U1", "text": "a-link"})
                ),
            ]
        );
        seen.lock().unwrap().clear();
        for (conv, mid, edits) in [
            ("D1", "1.0", false),
            ("D1", "2.0", true),
            // The answer holds other messages only, or the id spelled another way.
            ("D1", "3.0", false),
            ("D1", "2.00", false),
            ("C1", "1.0", true),
        ] {
            let args = json!({"conversation": conv, "message_id": mid, "text": "changed"});
            let done = run("update_message", args).await;
            assert_eq!(done.is_ok(), edits, "{conv} {mid}: {done:?}");
            let sent = seen
                .lock()
                .unwrap()
                .drain(..)
                .any(|(m, _)| m == "chat.update");
            assert_eq!(sent, edits, "{conv} {mid}");
        }
        let _ = revoke.set(app.clone());
        let own = json!({"conversation": "D1", "message_id": "2.0", "text": "changed"});
        assert_eq!(run("update_message", own).await.unwrap_err(), REVOKED);
        let asked: Vec<String> = seen.lock().unwrap().drain(..).map(|(m, _)| m).collect();
        assert_eq!(asked, ["conversations.replies"]);
    }

    /// Kiro Crew's own key gets the line's tool and no other, and no bot gets it.
    #[test]
    fn the_private_line_is_the_only_tool_for_kiro_crews_own_key() {
        let all = crate::tools::catalog(false, 0, false, true);
        let of = |audience| -> Vec<&str> {
            let mine = all.iter().filter(|t| t.audience == audience);
            mine.map(|t| t.name).collect()
        };
        assert_eq!(of(crate::tools::UI), ["post_private_line"]);
        assert_eq!(of(HARNESS), ["set_posting"]);
        assert!(!of(MODEL).contains(&"post_private_line"));
    }

    /// Kiro Crew turns posting off while part 1 of a split post is in flight: part 2
    /// is never sent, and the error names part 1's id.
    #[tokio::test]
    async fn a_split_post_stops_when_posting_is_revoked_between_parts() {
        let api = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let posts = Arc::new(AtomicUsize::new(0));
        let shared: Arc<OnceLock<Arc<App>>> = Arc::new(OnceLock::new());
        let (count, cell) = (posts.clone(), shared.clone());
        let router = axum::Router::new().route(
            "/api/chat.postMessage",
            axum::routing::post(move || {
                let (count, cell) = (count.clone(), cell.clone());
                async move {
                    let n = count.fetch_add(1, Ordering::SeqCst) + 1;
                    if let Some(app) = cell.get() {
                        app.posting.lock().unwrap().remove("momo");
                    }
                    (
                        [("content-type", "application/json")],
                        format!(r#"{{"ok":true,"ts":"{n}.0"}}"#),
                    )
                }
            }),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let app = Arc::new(app_at(&base));
        let _ = shared.set(app.clone());
        let mut a = Map::new();
        a.insert(
            "text".into(),
            json!(format!("{}\n", "x".repeat(99)).repeat(250)),
        );
        a.insert("format".into(), json!("markdown"));
        let err = app.post("momo", "C1", &a, None).await.unwrap_err();
        assert_eq!(posts.load(Ordering::SeqCst), 1, "part 2 was never sent");
        assert!(
            err.contains("does not let this bot use this channel now"),
            "{err}"
        );
        assert!(
            err.contains("parts 1-1 of 3 were posted first (message_ids 1.0)"),
            "{err}"
        );
    }

    /// Slack refuses the block while Kiro Crew turns posting off: the text retry is
    /// never sent.
    #[tokio::test]
    async fn a_refused_block_is_not_retried_once_posting_is_revoked() {
        let api = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let posts = Arc::new(AtomicUsize::new(0));
        let shared: Arc<OnceLock<Arc<App>>> = Arc::new(OnceLock::new());
        let (count, cell) = (posts.clone(), shared.clone());
        let router = axum::Router::new().route(
            "/api/chat.postMessage",
            axum::routing::post(move || {
                let (count, cell) = (count.clone(), cell.clone());
                async move {
                    count.fetch_add(1, Ordering::SeqCst);
                    if let Some(app) = cell.get() {
                        app.posting.lock().unwrap().remove("momo");
                    }
                    (
                        [("content-type", "application/json")],
                        r#"{"ok":false,"error":"invalid_blocks"}"#,
                    )
                }
            }),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let app = Arc::new(app_at(&base));
        let _ = shared.set(app.clone());
        let mut a = Map::new();
        a.insert("text".into(), json!("| a | b |\n| - | - |\n| 1 | 2 |"));
        a.insert("format".into(), json!("markdown"));
        let err = app.post("momo", "C1", &a, None).await.unwrap_err();
        assert_eq!(
            posts.load(Ordering::SeqCst),
            1,
            "the text retry was never sent"
        );
        assert_eq!(err, REVOKED);
    }

    /// Slack rate-limits a post while Kiro Crew turns posting off: the post is not
    /// resent after its Retry-After.
    #[tokio::test]
    async fn a_rate_limited_post_is_not_resent_once_posting_is_revoked() {
        let api = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let posts = Arc::new(AtomicUsize::new(0));
        let shared: Arc<OnceLock<Arc<App>>> = Arc::new(OnceLock::new());
        let (count, cell) = (posts.clone(), shared.clone());
        let router = axum::Router::new().route(
            "/api/chat.postMessage",
            axum::routing::post(move || {
                let (count, cell) = (count.clone(), cell.clone());
                async move {
                    count.fetch_add(1, Ordering::SeqCst);
                    if let Some(app) = cell.get() {
                        app.posting.lock().unwrap().remove("momo");
                    }
                    (
                        axum::http::StatusCode::TOO_MANY_REQUESTS,
                        [("retry-after", "0")],
                        "",
                    )
                }
            }),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let app = Arc::new(app_at(&base));
        let _ = shared.set(app.clone());
        let mut a = Map::new();
        a.insert("text".into(), json!("hello"));
        a.insert("format".into(), json!("markdown"));
        let err = app.post("momo", "C1", &a, None).await.unwrap_err();
        assert_eq!(posts.load(Ordering::SeqCst), 1, "never resent");
        assert_eq!(err, REVOKED);
    }

    /// A refused comment edit is asked once and is no error, and none is sent once
    /// Kiro Crew turned posting off.
    #[tokio::test]
    async fn a_comment_edit_that_fails_or_is_revoked_leaves_the_upload_alone() {
        let api = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", api.local_addr().unwrap());
        let edits = Arc::new(AtomicUsize::new(0));
        let count = edits.clone();
        let router = axum::Router::new().route(
            "/api/chat.update",
            axum::routing::post(move || {
                count.fetch_add(1, Ordering::SeqCst);
                async { r#"{"ok":false,"error":"invalid_blocks"}"# }
            }),
        );
        tokio::spawn(async move { axum::serve(api, router).await.unwrap() });
        let app = app_at(&base);
        let body = markdown::update_body("**x**", "markdown").unwrap();
        app.format_comment("momo", "C1", "1.0", body.clone()).await;
        assert_eq!(edits.load(Ordering::SeqCst), 1);
        app.posting.lock().unwrap().remove("momo");
        app.format_comment("momo", "C1", "1.0", body).await;
        assert_eq!(edits.load(Ordering::SeqCst), 1, "no edit once revoked");
    }

    /// The connection to Slack drops while Kiro Crew turns posting off: the post is
    /// not resent.
    #[tokio::test]
    async fn a_post_whose_connection_drops_is_not_resent_once_posting_is_revoked() {
        // A port nothing listens on: every attempt is a refused connection.
        let free = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}/api", free.local_addr().unwrap());
        drop(free);
        let app = Arc::new(app_at(&base));
        app.posting.lock().unwrap().remove("momo");
        let mut a = Map::new();
        a.insert("text".into(), json!("hello"));
        a.insert("format".into(), json!("markdown"));
        let err = app.post("momo", "C1", &a, None).await.unwrap_err();
        assert_eq!(err, REVOKED);
    }
}
