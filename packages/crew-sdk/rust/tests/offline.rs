//! The client against a fake Kiro Crew on 127.0.0.1: what it sends, and what it
//! makes of each answer. No network beyond the loopback socket.

use std::sync::{Arc, Mutex};

use futures_util::StreamExt;
use kiro_crew::{api, types, Crew, Error, EventsFilter, StreamOptions};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

/// One request as the fake server read it.
#[derive(Debug, Clone)]
struct Seen {
    method: String,
    target: String,
    headers: Vec<(String, String)>,
    body: String,
}

impl Seen {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(n, _)| n.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }
}

/// Answers each connection with the next canned answer, and records what came in.
struct Fake {
    base_url: String,
    seen: Arc<Mutex<Vec<Seen>>>,
}

fn answer(status: &str, content_type: &str, extra: &str, body: &str) -> String {
    format!(
        "HTTP/1.1 {status}\r\ncontent-type: {content_type}\r\ncontent-length: {}\r\nconnection: close\r\n{extra}\r\n{body}",
        body.len()
    )
}

fn json(status: &str, body: serde_json::Value) -> String {
    answer(status, "application/json", "", &body.to_string())
}

fn sse(frames: &str) -> String {
    answer("200 OK", "text/event-stream", "", frames)
}

async fn fake(answers: Vec<String>) -> Fake {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base_url = format!("http://{}", listener.local_addr().unwrap());
    let seen = Arc::new(Mutex::new(Vec::new()));
    let record = seen.clone();
    tokio::spawn(async move {
        for reply in answers {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut raw = Vec::new();
            let mut chunk = [0u8; 4096];
            let head_end = loop {
                let n = socket.read(&mut chunk).await.unwrap();
                assert!(n > 0, "the client closed before the request ended");
                raw.extend_from_slice(&chunk[..n]);
                if let Some(at) = raw.windows(4).position(|w| w == b"\r\n\r\n") {
                    break at;
                }
            };
            let head = String::from_utf8(raw[..head_end].to_vec()).unwrap();
            let mut lines = head.split("\r\n");
            let mut start = lines.next().unwrap().split(' ');
            let (method, target) = (
                start.next().unwrap().to_owned(),
                start.next().unwrap().to_owned(),
            );
            let headers: Vec<(String, String)> = lines
                .filter_map(|l| l.split_once(':'))
                .map(|(n, v)| (n.trim().to_owned(), v.trim().to_owned()))
                .collect();
            let length: usize = headers
                .iter()
                .find(|(n, _)| n.eq_ignore_ascii_case("content-length"))
                .map(|(_, v)| v.parse().unwrap())
                .unwrap_or(0);
            while raw.len() < head_end + 4 + length {
                let n = socket.read(&mut chunk).await.unwrap();
                raw.extend_from_slice(&chunk[..n]);
            }
            let body =
                String::from_utf8_lossy(&raw[head_end + 4..head_end + 4 + length]).into_owned();
            record.lock().unwrap().push(Seen {
                method,
                target,
                headers,
                body,
            });
            socket.write_all(reply.as_bytes()).await.unwrap();
            socket.shutdown().await.ok();
        }
    });
    Fake { base_url, seen }
}

impl Fake {
    fn crew(&self) -> Crew {
        Crew::new(&self.base_url, "tok_secret").unwrap()
    }

    fn seen(&self) -> Vec<Seen> {
        self.seen.lock().unwrap().clone()
    }
}

#[tokio::test]
async fn a_call_sends_the_credential_and_version_and_reads_the_type() {
    let fake = fake(vec![json(
        "200 OK",
        serde_json::json!({"object": "list", "data": [{"id": "agent", "object": "model", "created": 1, "owned_by": "kiro-crew"}]}),
    )])
    .await;
    let models = api::list_models(&fake.crew(), &Default::default())
        .await
        .unwrap();
    assert_eq!(models.data[0].id, "agent");
    let seen = &fake.seen()[0];
    assert_eq!(
        (seen.method.as_str(), seen.target.as_str()),
        ("GET", "/v1/models")
    );
    assert_eq!(seen.header("authorization"), Some("Bearer tok_secret"));
    assert_eq!(
        seen.header("crew-api-version"),
        Some(kiro_crew::CREW_API_VERSION)
    );
}

#[tokio::test]
async fn an_entry_grant_struct_literal_is_still_a_create_body() {
    let fake = fake(vec![json("201 Created", serde_json::json!({}))]).await;
    let body = types::CreateEntryGrantRequest {
        bots: None,
        chat_titles: None,
        client_name: "CI".parse().unwrap(),
        expires_in_days: None,
        kind: types::CreateEntryGrantRequestKind::Entry,
        scopes: vec!["responses:write".to_string().try_into().unwrap()],
    };
    assert_eq!(body.scopes.len(), 1);
    // The fake answers an empty object, so only what was sent is checked.
    let _ = api::create_owner_entry_grant(&fake.crew(), &body, &Default::default()).await;
    let sent: serde_json::Value = serde_json::from_str(&fake.seen()[0].body).unwrap();
    assert_eq!(
        sent,
        serde_json::json!({"kind": "entry", "client_name": "CI", "scopes": ["responses:write"]})
    );
}

#[tokio::test]
async fn an_entry_grant_read_from_json_needs_no_type_written() {
    let fake = fake(vec![json("201 Created", serde_json::json!({}))]).await;
    let given = r#"{"kind":"entry","client_name":"CI","scopes":["responses:write"]}"#;
    let body = serde_json::from_str(given).unwrap();
    // The fake answers an empty object, so only what was sent is checked.
    let _ = api::create_owner_entry_grant(&fake.crew(), &body, &Default::default()).await;
    let sent: serde_json::Value = serde_json::from_str(&fake.seen()[0].body).unwrap();
    assert_eq!(sent["client_name"], "CI");
}

#[tokio::test]
async fn an_owner_remote_grant_is_made_by_the_any_kind_call() {
    let fake = fake(vec![json("201 Created", serde_json::json!({}))]).await;
    let given = serde_json::json!(
        {"kind": "owner_remote", "client_name": "CI", "scopes": ["owner:read"]}
    );
    let body: types::CreateGrantRequest = serde_json::from_value(given.clone()).unwrap();
    let _ = api::create_owner_entry_grant_any_kind(&fake.crew(), &body, &Default::default()).await;
    let sent: serde_json::Value = serde_json::from_str(&fake.seen()[0].body).unwrap();
    assert_eq!(sent, given);
}

#[tokio::test]
async fn a_non_stream_total_timeout_is_opt_in_and_covers_the_body() {
    use std::time::Duration;

    for timeout in [Some(Duration::from_millis(50)), None] {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base_url = format!("http://{}", listener.local_addr().unwrap());
        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut request = Vec::new();
            while !request.ends_with(b"\r\n\r\n") {
                request.push(socket.read_u8().await.unwrap());
            }
            let reply = json("200 OK", serde_json::json!({"object": "list", "data": []}));
            let (headers, body) = reply.split_once("\r\n\r\n").unwrap();
            socket
                .write_all(format!("{headers}\r\n\r\n").as_bytes())
                .await
                .unwrap();
            tokio::time::sleep(Duration::from_millis(1500)).await;
            socket.write_all(body.as_bytes()).await.unwrap();
        });
        let mut builder = Crew::builder().base_url(base_url);
        if let Some(timeout) = timeout {
            builder = builder.timeout(timeout);
        }
        let result = api::list_models(&builder.build().unwrap(), &Default::default()).await;
        if timeout.is_some() {
            server.abort();
            assert!(server.await.unwrap_err().is_cancelled());
            assert!(matches!(result, Err(Error::Http(error)) if error.is_timeout()));
        } else {
            server.await.unwrap();
            assert!(result.unwrap().data.is_empty());
        }
    }
}

#[tokio::test]
async fn a_refusal_carries_the_code_request_id_and_retry_after() {
    let body = serde_json::json!({"error": {"code": "rate_limited", "type": "rate_limit_error", "message": "slow down", "request_id": "req_9"}});
    let fake = fake(vec![answer(
        "429 Too Many Requests",
        "application/json",
        "retry-after: 3\r\n",
        &body.to_string(),
    )])
    .await;
    let error = api::list_models(&fake.crew(), &Default::default())
        .await
        .unwrap_err();
    let refusal = error.api().expect("a refusal");
    assert_eq!(refusal.status, 429);
    assert_eq!(refusal.code.as_deref(), Some("rate_limited"));
    assert_eq!(refusal.request_id.as_deref(), Some("req_9"));
    assert_eq!(refusal.retry_after, Some(std::time::Duration::from_secs(3)));
    // The credential is never in an error message or a Debug line.
    assert!(!error.to_string().contains("tok_secret"));
    assert!(!format!("{:?}", fake.crew()).contains("tok_secret"));
}

#[tokio::test]
async fn a_path_parameter_stays_one_segment_and_lists_repeat_in_the_query() {
    let page = serde_json::json!({"object": "list", "data": [], "has_more": false, "next_since": 0, "latest_seq": 0});
    let fake = fake(vec![
        json("404 Not Found", serde_json::json!({})),
        json("200 OK", page),
    ])
    .await;
    let crew = fake.crew();
    let _ = api::get_conversation(&crew, "../crew/owner", &Default::default()).await;
    let params = api::ListEventsParams {
        bot: Some(vec!["a".into(), "b c".into()]),
        since: Some(7),
        ..Default::default()
    };
    let _ = api::list_events(&crew, &params).await;
    let seen = fake.seen();
    assert_eq!(seen[0].target, "/v1/conversations/..%2Fcrew%2Fowner");
    assert_eq!(seen[1].target, "/v1/crew/events?bot=a&bot=b+c&since=7");
}

#[tokio::test]
async fn list_events_resumes_json_with_since_and_no_last_event_id_header() {
    let fake = fake(vec![json(
        "200 OK",
        serde_json::json!({"events": [], "has_more": false, "latest_seq": 7}),
    )])
    .await;
    // List every field so an SSE-only parameter cannot return unnoticed.
    let params = api::ListEventsParams {
        x_request_id: None,
        conversation: None,
        chat: None,
        bot: None,
        since: Some(7),
        limit: None,
        wait: None,
    };
    let page = api::list_events(&fake.crew(), &params).await.unwrap();
    assert_eq!(page.latest_seq, 7);
    let seen = fake.seen();
    assert_eq!(seen.len(), 1);
    assert_eq!(seen[0].method, "GET");
    assert_eq!(seen[0].target, "/v1/crew/events?since=7");
    assert_eq!(seen[0].header("Last-Event-ID"), None);
}

#[tokio::test]
async fn a_redirect_is_handed_back_and_not_followed() {
    let fake = fake(vec![answer(
        "302 Found",
        "text/plain",
        "location: http://example.invalid/steal\r\n",
        "",
    )])
    .await;
    let error = api::list_models(&fake.crew(), &Default::default())
        .await
        .unwrap_err();
    assert_eq!(error.api().map(|e| e.status), Some(302));
    assert_eq!(fake.seen().len(), 1);
}

#[tokio::test]
async fn each_operation_sends_only_the_credential_it_accepts() {
    let fake = fake(vec![
        json(
            "400 Bad Request",
            serde_json::json!({"error": "invalid_grant"}),
        ),
        json("404 Not Found", serde_json::json!({})),
    ])
    .await;
    let crew = Crew::builder()
        .base_url(&fake.base_url)
        .token("tok_secret")
        .build()
        .unwrap();
    // POST /v1/crew/token lists no security scheme: it is how a credential is got.
    let request: types::EntryTokenRequest = serde_json::from_value(serde_json::json!({
        "grant_type": "client_credentials", "client_id": "ent_1", "client_secret": "ecs_s"
    }))
    .unwrap();
    let error = api::create_entry_token(&crew, &request, &Default::default())
        .await
        .unwrap_err();
    assert_eq!(
        error.api().and_then(|e| e.code.as_deref()),
        Some("invalid_grant")
    );
    // The machine owner answers approvals with a Bearer credential.
    let decision: types::OwnerApprovalDecision =
        serde_json::from_value(serde_json::json!({"decision": "allow"})).unwrap();
    let _ = api::decide_owner_approval(&crew, "apr_1", &decision, &Default::default()).await;
    let seen = fake.seen();
    assert_eq!(seen[0].header("authorization"), None);
    assert_eq!(
        seen[0].header("content-type"),
        Some("application/x-www-form-urlencoded")
    );
    assert!(seen[0].body.contains("grant_type=client_credentials"));
    assert!(seen[0].body.contains("client_id=ent_1"));
    assert_eq!(seen[1].header("authorization"), Some("Bearer tok_secret"));
    assert_eq!(seen[1].header("x-crew-embed-credential"), None);
    assert_eq!(seen[1].method, "POST");
    assert_eq!(seen[1].target, "/v1/crew/owner/approvals/apr_1/decision");
}

#[tokio::test]
async fn not_modified_preserves_the_optional_etag() {
    for etag in [None, Some("W/\"v1\"")] {
        let extra = etag.map(|v| format!("ETag: {v}\r\n")).unwrap_or_default();
        let fake = fake(vec![answer("304 Not Modified", "text/plain", &extra, "")]).await;
        let params = api::ListChatsParams {
            if_none_match: Some("\"v1\"".into()),
            ..Default::default()
        };
        let chats = api::list_chats(&fake.crew(), &params).await.unwrap();
        assert!(chats.body.is_none());
        assert_eq!(chats.etag.as_deref(), etag);
        assert_eq!(fake.seen()[0].header("if-none-match"), Some("\"v1\""));
    }
}

#[tokio::test]
async fn chat_list_exposes_the_body_and_etag() {
    let fake = fake(vec![answer(
        "200 OK",
        "application/json",
        "ETag: W/\"v2\"\r\n",
        r#"{"object":"list","data":[],"has_more":false,"instances":[]}"#,
    )])
    .await;
    let chats = api::list_chats(&fake.crew(), &Default::default())
        .await
        .unwrap();
    assert_eq!(chats.etag.as_deref(), Some("W/\"v2\""));
    let body = chats.body.unwrap();
    assert!(body.data.is_empty());
    assert!(!body.has_more);
}

#[tokio::test]
async fn a_chat_closes_and_reopens() {
    let fake = fake(vec![
        json(
            "200 OK",
            serde_json::json!({
                "object": "chat.closed", "id": "chat_1", "already_closed": false,
                "closed_workers": ["chat_w"], "failed_workers": [],
            }),
        ),
        json(
            "200 OK",
            serde_json::json!({"object": "chat.reopened", "id": "chat_1", "already_open": false}),
        ),
    ])
    .await;
    let crew = fake.crew();
    let closed = api::close_chat(&crew, "chat_1", &Default::default())
        .await
        .unwrap();
    assert_eq!(closed.closed_workers, ["chat_w"]);
    let back = api::reopen_chat(&crew, "chat_1", &Default::default())
        .await
        .unwrap();
    assert!(!back.already_open);
    let sent: Vec<String> = fake
        .seen()
        .iter()
        .map(|r| format!("{} {}", r.method, r.target))
        .collect();
    assert_eq!(
        sent,
        [
            "POST /v1/crew/chats/chat_1/close",
            "POST /v1/crew/chats/chat_1/reopen",
        ]
    );
}

#[tokio::test]
async fn a_success_off_the_spec_is_a_decode_error() {
    let fake = fake(vec![json("200 OK", serde_json::json!({"object": "list"}))]).await;
    let error = api::list_models(&fake.crew(), &Default::default())
        .await
        .unwrap_err();
    assert!(
        matches!(error, Error::Decode { status: 200, .. }),
        "{error}"
    );
}

fn event(kind: &str, sequence: u64, extra: &str) -> String {
    format!(
        "event: {kind}\ndata: {{\"type\":\"{kind}\",\"sequence_number\":{sequence}{extra}}}\n\n"
    )
}

#[tokio::test]
async fn a_streamed_turn_is_sent_once_with_stream_true_and_yields_each_event() {
    let frames = [
        ": keep-alive\n\n".to_owned(),
        event("response.output_text.delta", 1, ",\"delta\":\"hel\""),
        event(
            "crew.notice",
            2,
            ",\"level\":\"info\",\"message\":\"a kind this client may not know\"",
        ),
        event("response.output_text.delta", 3, ",\"delta\":\"lo\""),
        "data: [DONE]\n\n".to_owned(),
    ]
    .concat();
    let fake = fake(vec![sse(&frames)]).await;
    let request: types::CreateResponseRequest =
        serde_json::from_value(serde_json::json!({"model": "agent", "input": "hello"})).unwrap();
    let options = StreamOptions {
        idempotency_key: Some("key-1".into()),
    };
    let events: Vec<_> = fake
        .crew()
        .stream_response(&request, options)
        .await
        .unwrap()
        .collect()
        .await;
    let events: Vec<types::ResponseStreamEvent> = events.into_iter().map(Result::unwrap).collect();
    let text: String = events.iter().filter_map(|e| e.delta.clone()).collect();
    assert_eq!(text, "hello");
    assert_eq!(events[1].type_, "crew.notice");
    let seen = &fake.seen()[0];
    assert_eq!(
        (seen.method.as_str(), seen.target.as_str()),
        ("POST", "/v1/responses")
    );
    assert_eq!(seen.header("accept"), Some("text/event-stream"));
    assert_eq!(seen.header("idempotency-key"), Some("key-1"));
    let sent: serde_json::Value = serde_json::from_str(&seen.body).unwrap();
    assert_eq!(sent["stream"], true);
    assert_eq!(sent["model"], "agent");
}

#[tokio::test]
async fn an_event_stream_that_cannot_continue_ends_with_the_refusal() {
    let frames = "event: error\ndata: {\"error\":{\"code\":\"resync_required\",\"type\":\"invalid_request_error\",\"message\":\"gone\"}}\n\n";
    let fake = fake(vec![sse(frames)]).await;
    let mut events = fake
        .crew()
        .stream_events(EventsFilter {
            since: Some(5),
            ..Default::default()
        })
        .await
        .unwrap();
    let error = events.next().await.unwrap().unwrap_err();
    assert_eq!(
        error.api().map(|e| (e.status, e.code.clone())),
        Some((410, Some("resync_required".into())))
    );
    assert!(events.next().await.is_none());
    assert_eq!(fake.seen()[0].target, "/v1/crew/events?since=5");
}

// One complete HTTP chunk followed by an incomplete chunk, not a clean SSE EOF.
fn cut_sse(frames: &str) -> String {
    format!(
        "HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\nconnection: close\r\n\r\n{:x}\r\n{frames}\r\n10\r\nx",
        frames.len()
    )
}

fn crew_event(seq: i64) -> String {
    format!(
        "data: {{\"seq\":{seq},\"event_id\":\"evt_{seq}\",\"created_at\":1,\"type\":\"notice\",\"data\":{{}}}}\n\n"
    )
}

#[tokio::test]
async fn an_id_only_start_frame_survives_a_cut_connection() {
    let fake = fake(vec![cut_sse("id: 42\n\n")]).await;
    let mut events = fake.crew().stream_events(Default::default()).await.unwrap();
    assert_eq!(events.last_event_id(), None);
    assert!(matches!(events.next().await, Some(Err(Error::Http(_)))));
    assert_eq!(events.last_event_id().as_deref(), Some("42"));
    assert!(events.next().await.is_none());
    assert_eq!(events.last_event_id().as_deref(), Some("42"));
}

#[tokio::test]
async fn event_ids_advance_only_as_their_blocks_are_consumed() {
    let frames = format!(
        "id: 40\n\nid: 41\n{}id: 42\n\nid: 43\n{}id: 44\n\nid: 99\n",
        crew_event(41),
        crew_event(43)
    );
    let fake = fake(vec![sse(&frames)]).await;
    let mut events = fake.crew().stream_events(Default::default()).await.unwrap();
    assert_eq!(events.last_event_id(), None);
    assert_eq!(events.next().await.unwrap().unwrap().seq, 41);
    assert_eq!(events.last_event_id().as_deref(), Some("41"));
    assert_eq!(events.next().await.unwrap().unwrap().seq, 43);
    assert_eq!(events.last_event_id().as_deref(), Some("43"));
    assert!(events.next().await.is_none());
    // The trailing id-only block takes effect, but the incomplete block does not.
    assert_eq!(events.last_event_id().as_deref(), Some("44"));
}

#[tokio::test]
async fn event_ids_persist_ignore_nul_and_reset_on_an_empty_id() {
    let frames = format!(
        "id: 41\n\n{}id: bad\0id\n{}id\n{}{}",
        crew_event(42),
        crew_event(43),
        crew_event(44),
        crew_event(45)
    );
    let fake = fake(vec![sse(&frames)]).await;
    let mut events = fake.crew().stream_events(Default::default()).await.unwrap();
    for (seq, id) in [(42, "41"), (43, "41"), (44, ""), (45, "")] {
        assert_eq!(events.next().await.unwrap().unwrap().seq, seq);
        assert_eq!(events.last_event_id().as_deref(), Some(id));
    }
    assert!(events.next().await.is_none());
}

#[tokio::test]
async fn an_events_filter_sends_the_chat_and_repeated_bots() {
    let fake = fake(vec![sse(""), sse("")]).await;
    for filter in [
        EventsFilter {
            chat: Some("chat 1&x".into()),
            bots: vec!["bot_1".into(), "bot_2".into()],
            since: Some(42),
            ..Default::default()
        },
        EventsFilter {
            conversation: Some("conv_1".into()),
            ..Default::default()
        },
    ] {
        let mut events = fake.crew().stream_events(filter).await.unwrap();
        assert!(events.next().await.is_none());
    }
    assert_eq!(
        fake.seen()[0].target,
        "/v1/crew/events?chat=chat+1%26x&bot=bot_1&bot=bot_2&since=42"
    );
    assert_eq!(fake.seen()[1].target, "/v1/crew/events?conversation=conv_1");
}

#[tokio::test]
async fn an_events_filter_sends_since_only_when_set() {
    let cases = [
        (EventsFilter::default(), ""),
        (
            EventsFilter {
                since: Some(42),
                ..Default::default()
            },
            "?since=42",
        ),
        (
            EventsFilter {
                chat: Some("chat_1".into()),
                since: Some(42),
                ..Default::default()
            },
            "?chat=chat_1&since=42",
        ),
    ];
    let fake = fake(vec![sse(""); cases.len()]).await;
    for (i, (filter, query)) in cases.into_iter().enumerate() {
        let mut events = fake.crew().stream_events(filter).await.unwrap();
        assert!(events.next().await.is_none());
        assert_eq!(fake.seen()[i].target, format!("/v1/crew/events{query}"));
    }
}

const QUESTION_ID: &str = "que_00000000000000000000000000000000";

/// A waiting question with the fields every kind has, and `more` on top.
fn question(more: serde_json::Value) -> serde_json::Value {
    let mut body = serde_json::json!({
        "id": QUESTION_ID, "object": "question", "kind": "choice", "state": "pending",
        "ended_reason": null, "chat": "chat_1", "created_at": 1, "expires_at": 2, "ended_at": null
    });
    for (name, value) in more.as_object().unwrap() {
        body[name.as_str()] = value.clone();
    }
    body
}

#[tokio::test]
async fn an_event_stream_yields_question_events_and_a_type_it_does_not_know() {
    // The owner's stream names the chat; a chat's own stream names the turn.
    for (chat, name, place) in [
        (None, "chat", serde_json::json!("chat_1")),
        (Some("chat_1".to_owned()), "turn", serde_json::json!(3)),
    ] {
        let mut requested = serde_json::json!({"question_id": QUESTION_ID, "kind": "choice"});
        requested[name] = place.clone();
        let mut resolved = serde_json::json!({
            "question_id": QUESTION_ID, "state": "expired", "ended_reason": "timeout"
        });
        resolved[name] = place;
        let sent = [
            ("question.requested", requested),
            ("some.future_event", serde_json::json!({"new": [1]})),
            ("question.resolved", resolved),
        ];
        let mut frames = String::new();
        for (seq, (kind, data)) in sent.iter().enumerate() {
            let body = serde_json::json!({
                "seq": seq, "event_id": format!("evt_{seq}"), "type": kind, "created_at": 1, "data": data
            });
            frames.push_str(&format!("event: {kind}\ndata: {body}\n\n"));
        }
        let fake = fake(vec![sse(&frames)]).await;
        let filter = EventsFilter {
            chat,
            ..Default::default()
        };
        let mut events = fake.crew().stream_events(filter).await.unwrap();
        for (kind, data) in sent {
            let event = events.next().await.unwrap().unwrap();
            assert_eq!(event.type_, kind);
            assert_eq!(serde_json::Value::Object(event.data), data);
        }
        assert!(events.next().await.is_none());
    }
}

#[tokio::test]
async fn a_refused_answer_is_a_typed_error_that_says_how_the_question_ended() {
    let answer: types::OwnerQuestionAnswer =
        serde_json::from_value(serde_json::json!({"action": "decline"})).unwrap();
    for (line, status, code, state, ended_reason) in [
        (
            "409 Conflict",
            409,
            "question_already_resolved",
            Some("expired"),
            Some("timeout"),
        ),
        ("409 Conflict", 409, "some_future_code", None, None),
        (
            "422 Unprocessable Content",
            422,
            "some_future_code",
            None,
            None,
        ),
    ] {
        let mut body = serde_json::json!({"error": {
            "type": "conflict_error", "code": code, "message": "no", "param": null, "request_id": "req_1"
        }});
        if let (Some(state), Some(reason)) = (state, ended_reason) {
            body["error"]["state"] = state.into();
            body["error"]["ended_reason"] = reason.into();
        }
        let fake = fake(vec![json(line, body)]).await;
        let error =
            api::answer_owner_question(&fake.crew(), QUESTION_ID, &answer, &Default::default())
                .await
                .unwrap_err();
        let refusal = error.api().expect("a refusal");
        assert_eq!(
            (refusal.status, refusal.code.as_deref()),
            (status, Some(code))
        );
        let inner = &refusal.body.as_ref().unwrap()["error"];
        assert_eq!(inner["state"].as_str(), state);
        assert_eq!(inner["ended_reason"].as_str(), ended_reason);
    }
}

#[tokio::test]
async fn the_owner_question_operations_send_their_method_path_query_and_body() {
    let page = serde_json::json!({
        "object": "list", "data": [question(serde_json::json!({}))], "has_more": false
    });
    let answers = [
        serde_json::json!({"action": "accept", "answers": {"q1": "A, B"}}),
        serde_json::json!({"action": "accept", "content": {"size": 2.5, "tags": ["a"]}}),
        serde_json::json!({"action": "cancel"}),
    ];
    let mut replies = vec![json("200 OK", page.clone()), json("200 OK", page)];
    replies.resize(
        3 + answers.len(),
        json("200 OK", question(serde_json::json!({}))),
    );
    let fake = fake(replies).await;
    let crew = fake.crew();

    let all = api::list_owner_questions(&crew, &Default::default())
        .await
        .unwrap();
    assert_eq!(all.data[0].id, QUESTION_ID);
    let params = api::ListOwnerQuestionsParams {
        state: Some("expired".into()),
        chat: Some("chat_1".into()),
        after: Some(QUESTION_ID.into()),
        limit: Some(5),
        ..Default::default()
    };
    api::list_owner_questions(&crew, &params).await.unwrap();
    api::get_owner_question(&crew, QUESTION_ID, &Default::default())
        .await
        .unwrap();
    for body in &answers {
        let body: types::OwnerQuestionAnswer = serde_json::from_value(body.clone()).unwrap();
        api::answer_owner_question(&crew, QUESTION_ID, &body, &Default::default())
            .await
            .unwrap();
    }

    let root = "/v1/crew/owner/questions";
    let seen = fake.seen();
    let targets: Vec<_> = seen
        .iter()
        .map(|s| (s.method.as_str(), s.target.clone()))
        .collect();
    let answered = ("POST", format!("{root}/{QUESTION_ID}/answer"));
    assert_eq!(
        targets,
        [
            ("GET", root.to_owned()),
            (
                "GET",
                format!("{root}?state=expired&chat=chat_1&after={QUESTION_ID}&limit=5")
            ),
            ("GET", format!("{root}/{QUESTION_ID}")),
            answered.clone(),
            answered.clone(),
            answered,
        ]
    );
    assert!(seen[..3].iter().all(|s| s.body.is_empty()));
    for (request, body) in seen[3..].iter().zip(&answers) {
        let sent: serde_json::Value = serde_json::from_str(&request.body).unwrap();
        assert_eq!(&sent, body);
    }
}

/// The loop of the README's "Waiting questions".
async fn waiting_questions(crew: &Crew) -> Result<Vec<types::OwnerQuestion>, Error> {
    let mut found = Vec::new();
    let mut params = api::ListOwnerQuestionsParams {
        limit: Some(100),
        ..Default::default()
    };
    loop {
        let page = match api::list_owner_questions(crew, &params).await {
            // The question in `after` ended: start again.
            Err(Error::Api(err))
                if params.after.is_some() && err.code.as_deref() == Some("invalid_request") =>
            {
                found.clear();
                params.after = None;
                continue;
            }
            page => page?,
        };
        params.after = page.data.last().map(|question| question.id.clone());
        found.extend(page.data);
        if !page.has_more {
            return Ok(found);
        }
    }
}

#[tokio::test]
async fn a_question_that_ends_between_two_pages_starts_the_read_again() {
    let second_id = format!("que_{}", "1".repeat(32));
    let page = |id: &str, has_more: bool| {
        let row = question(serde_json::json!({"id": id}));
        json(
            "200 OK",
            serde_json::json!({"object": "list", "data": [row], "has_more": has_more}),
        )
    };
    let refused = |code: &str| {
        json(
            "400 Bad Request",
            serde_json::json!({"error": {"type": "invalid_request_error", "code": code, "message": "no"}}),
        )
    };
    let gone = fake(vec![
        page(QUESTION_ID, true),
        refused("invalid_request"),
        page(&second_id, false),
    ])
    .await;
    let waiting = waiting_questions(&gone.crew()).await.unwrap();
    let ids: Vec<_> = waiting.iter().map(|q| q.id.as_str()).collect();
    assert_eq!(ids, [second_id.as_str()]);
    let root = "/v1/crew/owner/questions";
    let targets: Vec<_> = gone.seen().iter().map(|s| s.target.clone()).collect();
    assert_eq!(
        targets,
        [
            format!("{root}?limit=100"),
            format!("{root}?after={QUESTION_ID}&limit=100"),
            format!("{root}?limit=100"),
        ]
    );

    // Any other refusal, and one of the first page, ends the read.
    for replies in [
        vec![page(QUESTION_ID, true), refused("some_future_code")],
        vec![refused("invalid_request")],
    ] {
        let fake = fake(replies).await;
        let read = waiting_questions(&fake.crew()).await;
        assert!(matches!(read, Err(Error::Api(err)) if err.status == 400));
    }
}

#[tokio::test]
async fn every_page_of_the_waiting_questions_is_read_and_one_is_answered() {
    let second_id = format!("que_{}", "1".repeat(32));
    let first = question(serde_json::json!({}));
    let second = question(serde_json::json!({"id": second_id}));
    let page = |row: &serde_json::Value, has_more: bool| {
        json(
            "200 OK",
            serde_json::json!({"object": "list", "data": [row], "has_more": has_more}),
        )
    };
    let fake = fake(vec![
        page(&first, true),
        page(&second, false),
        json("200 OK", second.clone()),
    ])
    .await;
    let crew = fake.crew();

    let waiting = waiting_questions(&crew).await.unwrap();
    let ids: Vec<_> = waiting.iter().map(|q| q.id.as_str()).collect();
    assert_eq!(ids, [QUESTION_ID, second_id.as_str()]);
    let body = types::OwnerQuestionAnswer {
        action: types::OwnerQuestionAnswerAction::Accept,
        answers: Some([("q1".to_owned(), "A".to_owned())].into()),
        content: None,
    };
    api::answer_owner_question(&crew, &waiting[1].id, &body, &Default::default())
        .await
        .unwrap();

    // Whole targets, so a `chat` filter on any request fails here.
    let root = "/v1/crew/owner/questions";
    let seen = fake.seen();
    let sent: Vec<_> = seen
        .iter()
        .map(|s| (s.method.as_str(), s.target.clone()))
        .collect();
    assert_eq!(
        sent,
        [
            ("GET", format!("{root}?limit=100")),
            ("GET", format!("{root}?after={QUESTION_ID}&limit=100")),
            ("POST", format!("{root}/{second_id}/answer")),
        ]
    );
    let answered: serde_json::Value = serde_json::from_str(&seen[2].body).unwrap();
    assert_eq!(
        answered,
        serde_json::json!({"action": "accept", "answers": {"q1": "A"}})
    );
}

#[tokio::test]
async fn an_owner_question_parses_with_every_field_of_its_kind() {
    let bodies = [
        question(serde_json::json!({
            "background": "What led here", "why_you": "Only you know",
            "questions": [{
                "id": "q1", "question": "Which one?", "header": "Pick", "multi_select": true,
                "recommended": "A", "recommended_reason": "It is safe",
                "options": [
                    {"label": "A", "description": "the first", "consequence": "It stays"},
                    {"label": "B", "description": "the second"}
                ]
            }]
        })),
        question(serde_json::json!({
            "kind": "form", "message": "From the server", "mcp_server": "files",
            "tool_name": "open", "tool_call_id": "call_1",
            "fields": [
                {
                    "name": "size", "kind": "number", "required": true, "title": "Size",
                    "description": "How big", "default": 1.5, "minimum": 0.5, "maximum": 9.5
                },
                {
                    "name": "mail", "kind": "string", "required": false,
                    "min_length": 3, "max_length": 40, "format": "email"
                },
                {
                    "name": "tags", "kind": "multi_enum", "required": false,
                    "options": [{"value": "a", "label": "Tag A"}],
                    "default": ["a"], "min_items": 1, "max_items": 2
                }
            ]
        })),
        question(serde_json::json!({
            "kind": "link", "message": "From the server", "mcp_server": "files",
            "tool_name": "open", "tool_call_id": "call_1", "url": "https://example.invalid/sign-in"
        })),
        question(serde_json::json!({
            "kind": "some_future_kind", "state": "some_future_state",
            "ended_reason": "some_future_reason", "ended_at": 2
        })),
    ];
    for body in bodies {
        let fake = fake(vec![json("200 OK", body.clone())]).await;
        let read = api::get_owner_question(&fake.crew(), QUESTION_ID, &Default::default())
            .await
            .unwrap();
        // `extra` holds what the generated type does not declare.
        assert!(read.extra.is_empty(), "{:?}", read.extra);
        for field in read.fields.iter().flatten() {
            assert!(field.extra.is_empty(), "{:?}", field.extra);
        }
        for asked in read.questions.iter().flatten() {
            assert!(asked.extra.is_empty(), "{:?}", asked.extra);
            for option in &asked.options {
                assert!(option.extra.is_empty(), "{:?}", option.extra);
            }
        }
        assert_eq!(serde_json::to_value(&read).unwrap(), body);
    }
}

#[tokio::test]
async fn the_capabilities_say_whether_questions_can_be_answered() {
    for offered in [Some(true), Some(false), None] {
        let mut body = serde_json::json!({"api_version": {"current": "1.0"}, "features": {}});
        if let Some(offered) = offered {
            body["features"]["mid_turn_question"] = offered.into();
        }
        let fake = fake(vec![json("200 OK", body)]).await;
        let found = api::get_capabilities(&fake.crew(), &Default::default())
            .await
            .unwrap();
        assert_eq!(found.features.mid_turn_question, offered);
    }
}

#[tokio::test]
async fn conversation_and_chat_are_refused_without_sending() {
    let fake = fake(vec![]).await;
    let error = fake
        .crew()
        .stream_events(EventsFilter {
            conversation: Some("conv_1".into()),
            chat: Some("chat_1".into()),
            ..Default::default()
        })
        .await
        .unwrap_err();
    assert!(matches!(error, Error::Encode(_)), "{error}");
    assert!(fake.seen().is_empty());
}

#[tokio::test]
async fn a_chat_transport_error_keeps_the_cursor_and_source() {
    use std::error::Error as _;

    let created = ",\"response\":{\"id\":\"resp_1\",\"object\":\"response\",\"created_at\":1,\"status\":\"in_progress\",\"model\":\"agent\",\"output\":[]}";
    let frames = format!(
        "id: 4\n{}id: 5\n{}",
        event("response.created", 4, created),
        event("response.output_text.delta", 5, ",\"delta\":\"x\"")
    );
    let fake = fake(vec![cut_sse(&frames)]).await;
    let mut events = fake.crew().stream_chat("chat_1", None, None).await.unwrap();
    assert!(events.next().await.unwrap().is_ok());
    assert_eq!(events.last_event_id().as_deref(), Some("4"));
    assert!(events.next().await.unwrap().is_ok());
    assert_eq!(events.last_event_id().as_deref(), Some("5"));
    let error = events.next().await.unwrap().unwrap_err();
    assert!(error.source().is_some());
    let Error::StreamClosed(closed) = error else {
        panic!("expected StreamClosed, got {error:?}");
    };
    assert_eq!(closed.response_id.as_deref(), Some("resp_1"));
    assert_eq!(closed.sequence_number, Some(5));
    assert!(closed
        .source()
        .unwrap()
        .downcast_ref::<reqwest::Error>()
        .is_some());
    assert!(closed.clone().source().is_some());
    assert!(events.next().await.is_none());
}

#[tokio::test]
async fn chat_api_and_decode_errors_are_not_stream_closed() {
    let fake = fake(vec![
        sse("event: error\ndata: {\"error\":{\"code\":\"resync_required\"}}\n\n"),
        sse("data: not-json\n\n"),
    ])
    .await;
    for api_error in [true, false] {
        let mut events = fake.crew().stream_chat("chat_1", None, None).await.unwrap();
        let error = events.next().await.unwrap().unwrap_err();
        if api_error {
            assert!(matches!(error, Error::Api(_)), "{error}");
        } else {
            assert!(matches!(error, Error::Decode { .. }), "{error}");
        }
        assert!(events.next().await.is_none());
    }
}

#[tokio::test]
async fn a_chat_stream_reads_crew_message_ids_as_a_list() {
    let created = ",\"response\":{\"id\":\"resp_1\",\"object\":\"response\",\"created_at\":1,\"status\":\"in_progress\",\"model\":\"agent\",\"output\":[],\"metadata\":{\"chat\":\"chat_1\",\"turn\":\"3\"},\"crew\":{\"message_ids\":[\"msg_a\",\"msg_b\"]}}";
    let fake = fake(vec![sse(&event("response.created", 0, created))]).await;
    let mut events = fake.crew().stream_chat("chat_1", None, None).await.unwrap();
    let first = events.next().await.unwrap().unwrap();
    let crew = first.response.unwrap().crew.unwrap();
    assert_eq!(crew.message_ids, Some(vec!["msg_a".into(), "msg_b".into()]));
}

#[tokio::test]
async fn a_chat_stream_cut_off_before_the_turn_ends_says_where_to_resume() {
    let created = ",\"response\":{\"id\":\"resp_1\",\"object\":\"response\",\"created_at\":1,\"status\":\"in_progress\",\"model\":\"agent\",\"output\":[]}";
    let frames = [
        event("response.created", 4, created),
        event("response.output_text.delta", 5, ",\"delta\":\"x\""),
    ]
    .concat();
    let fake = fake(vec![sse(&frames)]).await;
    let items: Vec<_> = fake
        .crew()
        .stream_chat("chat_1", None, None)
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(items.len(), 3);
    match items.last().unwrap() {
        Err(Error::StreamClosed(closed)) => {
            assert_eq!(closed.response_id.as_deref(), Some("resp_1"));
            assert_eq!(closed.sequence_number, Some(5));
            assert!(std::error::Error::source(closed).is_none());
        }
        other => panic!("expected StreamClosed, got {other:?}"),
    }
}

#[tokio::test]
async fn a_chat_stream_ends_after_the_terminal_event() {
    let done = ",\"response\":{\"id\":\"resp_2\",\"object\":\"response\",\"created_at\":1,\"status\":\"completed\",\"model\":\"agent\",\"output\":[]}";
    let fake = fake(vec![sse(&event("response.completed", 9, done))]).await;
    let items: Vec<_> = fake
        .crew()
        .stream_chat("chat_1", Some("resp_2"), Some(8))
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(items.len(), 1);
    assert!(items[0].is_ok());
    assert_eq!(
        fake.seen()[0].target,
        "/v1/crew/chats/chat_1/stream?response_id=resp_2&starting_after=8"
    );
}

#[tokio::test]
async fn a_refused_stream_is_an_error_before_any_event() {
    let body = serde_json::json!({"error": {"code": "turn_not_running", "type": "not_found_error", "message": "idle"}});
    let fake = fake(vec![json("404 Not Found", body)]).await;
    let error = fake
        .crew()
        .stream_chat("chat_1", None, None)
        .await
        .unwrap_err();
    assert_eq!(
        error.api().and_then(|e| e.code.as_deref()),
        Some("turn_not_running")
    );
}

#[tokio::test]
async fn create_response_sends_the_whole_request_as_json_without_stream() {
    let done = serde_json::json!({"id": "resp_3", "object": "response", "created_at": 1, "status": "completed", "model": "agent", "output": []});
    let fake = fake(vec![json("200 OK", done)]).await;
    let request: types::CreateResponseRequest = serde_json::from_value(
        serde_json::json!({"model": "agent", "input": "hello", "stream": true}),
    )
    .unwrap();
    let response = api::create_response(&fake.crew(), &request, &Default::default())
        .await
        .unwrap();
    assert_eq!(response.id, "resp_3");
    let sent: serde_json::Value = serde_json::from_str(&fake.seen()[0].body).unwrap();
    assert_eq!(
        (sent["model"].as_str(), sent["input"].as_str()),
        (Some("agent"), Some("hello"))
    );
    assert!(sent.get("stream").is_none(), "{sent}");
}

#[tokio::test]
async fn create_chat_sends_the_key_and_no_body_and_reads_the_201() {
    let id = format!("chat_{}", "0".repeat(32));
    let row = serde_json::json!({
        "id": id, "object": "chat", "instance": "crew-1", "title": null, "model": "ada",
        "parent_id": null, "conductor": false, "created_at": 1, "last_turn_at": null,
        "last_activity_at": null, "status": "idle", "last_speaker": null
    });
    let fake = fake(vec![json("201 Created", row)]).await;
    let params = api::CreateChatParams {
        idempotency_key: Some("key-1".to_owned()),
        ..Default::default()
    };
    let chat = api::create_chat(&fake.crew(), &params).await.unwrap();
    assert_eq!(chat.model.as_deref(), Some("ada"));
    let seen = &fake.seen()[0];
    assert_eq!(
        (seen.method.as_str(), seen.target.as_str()),
        ("POST", "/v1/crew/chats")
    );
    assert_eq!(seen.header("idempotency-key"), Some("key-1"));
    assert_eq!(seen.body, "");
}

#[tokio::test]
async fn create_chat_with_sends_the_agent_it_names_and_no_other_field() {
    let id = format!("chat_{}", "0".repeat(32));
    let row = serde_json::json!({
        "id": id, "object": "chat", "instance": "crew-1", "title": null, "model": "ada",
        "parent_id": null, "conductor": false, "created_at": 1, "last_turn_at": null,
        "last_activity_at": null, "status": "idle", "last_speaker": null
    });
    let fake = fake(vec![json("201 Created", row)]).await;
    let body = types::CreateChatRequest {
        model: Some("ada".to_owned()),
        ..Default::default()
    };
    api::create_chat_with(&fake.crew(), &body, &Default::default())
        .await
        .unwrap();
    let sent: serde_json::Value = serde_json::from_str(&fake.seen()[0].body).unwrap();
    assert_eq!(sent, serde_json::json!({"model": "ada"}));
}

#[tokio::test]
async fn a_bot_restart_sends_a_body_only_when_it_is_given_one() {
    let refused = || {
        json(
            "409 Conflict",
            serde_json::json!({"error": {"code": "no_chat", "message": "no chat"}}),
        )
    };
    let fake = fake(vec![refused(), refused()]).await;
    let crew = fake.crew();
    let params = Default::default();
    let body = types::OwnerBotRestartRequest {
        conversation: Some(types::OwnerBotRestartRequestConversation::New),
    };
    api::create_owner_bot_restart(&crew, "ada", &params)
        .await
        .unwrap_err();
    api::create_owner_bot_restart_with(&crew, "ada", &body, &params)
        .await
        .unwrap_err();
    let seen = fake.seen();
    assert_eq!(seen[0].body, "");
    assert_eq!(seen[1].target, "/v1/crew/owner/bots/ada/restart");
    assert_eq!(seen[1].body, r#"{"conversation":"new"}"#);
}

#[tokio::test]
async fn create_inbound_webhook_sends_the_target_and_reads_the_token_of_the_201() {
    let webhook = serde_json::json!({
        "id": "wht_1", "object": "inbound_webhook", "label": "CI", "url": "http://crew.test/api/hooks/send",
        "target": {"kind": "chat", "id": "chat_1", "label": null}, "instruction": "", "enabled": true,
        "require_signature": false, "created_by": "owner", "created_at": 1, "last_used_at": null,
        "expires_at": null, "rotated_at": null, "previous_token_expires_at": null
    });
    let answer =
        serde_json::json!({"webhook": webhook, "token": "tok-new", "signing_secret": null});
    let fake = fake(vec![json("201 Created", answer)]).await;
    let sent = serde_json::json!({"label": "CI", "target": {"kind": "chat", "id": "chat_1"}});
    let request: types::CreateInboundWebhookRequest = serde_json::from_value(sent).unwrap();
    let made = api::create_inbound_webhook(&fake.crew(), &request, &Default::default())
        .await
        .unwrap();
    assert_eq!(made.token, "tok-new");
    assert_eq!(made.webhook.target.id.as_deref(), Some("chat_1"));
    let seen = &fake.seen()[0];
    assert_eq!(
        (seen.method.as_str(), seen.target.as_str()),
        ("POST", "/v1/crew/inbound-webhooks")
    );
    assert!(seen.body.contains("\"chat_1\""));
}

#[tokio::test]
async fn create_chat_message_sends_the_text_and_the_key_and_reads_the_202() {
    let answer = serde_json::json!({"id": "msg_1", "object": "chat.message", "chat": "chat_1", "status": "queued", "response_id": null});
    let fake = fake(vec![json("202 Accepted", answer)]).await;
    let request: types::ChatMessageRequest =
        serde_json::from_value(serde_json::json!({"text": "hello"})).unwrap();
    let params = api::CreateChatMessageParams {
        idempotency_key: Some("key-1".to_owned()),
        ..Default::default()
    };
    let message = api::create_chat_message(&fake.crew(), "chat_1", &request, &params)
        .await
        .unwrap();
    assert_eq!(
        (message.status.as_str(), message.response_id),
        ("queued", None)
    );
    let seen = &fake.seen()[0];
    assert_eq!(
        (seen.method.as_str(), seen.target.as_str()),
        ("POST", "/v1/crew/chats/chat_1/messages")
    );
    assert_eq!(seen.header("idempotency-key"), Some("key-1"));
    assert_eq!(seen.body, r#"{"text":"hello"}"#);
}

#[tokio::test]
async fn a_message_can_wait_and_be_taken_back() {
    let queued = serde_json::json!({"id": "msg_1", "object": "chat.message", "chat": "chat_1", "status": "queued", "response_id": null});
    let deleted =
        serde_json::json!({"id": "msg_1", "object": "chat.queued_message", "deleted": true});
    let fake = fake(vec![json("202 Accepted", queued), json("200 OK", deleted)]).await;
    let request: types::ChatMessageRequest =
        serde_json::from_value(serde_json::json!({"text": "hello", "when_busy": "queue"})).unwrap();
    api::create_chat_message(&fake.crew(), "chat_1", &request, &Default::default())
        .await
        .unwrap();
    api::delete_queued_chat_message(&fake.crew(), "chat_1", "msg_1", &Default::default())
        .await
        .unwrap();
    let seen = fake.seen();
    assert_eq!(seen[0].body, r#"{"text":"hello","when_busy":"queue"}"#);
    assert_eq!(
        (seen[1].method.as_str(), seen[1].target.as_str()),
        ("DELETE", "/v1/crew/chats/chat_1/queue/msg_1")
    );
}

#[tokio::test]
async fn cancel_chat_turn_names_the_turn_and_reads_the_200() {
    let turn = format!("resp_{}", "0".repeat(32));
    let answer = serde_json::json!({"object": "chat.cancel", "chat": "chat_1", "response_id": turn, "status": "cancelling"});
    let fake = fake(vec![json("200 OK", answer)]).await;
    let request: types::ChatCancelRequest =
        serde_json::from_value(serde_json::json!({"response_id": turn})).unwrap();
    let stopped = api::cancel_chat_turn(&fake.crew(), "chat_1", &request, &Default::default())
        .await
        .unwrap();
    assert_eq!(stopped.status.as_str(), "cancelling");
    let seen = &fake.seen()[0];
    assert_eq!(
        (seen.method.as_str(), seen.target.as_str()),
        ("POST", "/v1/crew/chats/chat_1/cancel")
    );
    assert_eq!(seen.body, format!(r#"{{"response_id":"{turn}"}}"#));
}

#[tokio::test]
async fn a_dot_path_parameter_is_refused_before_sending() {
    let fake = fake(vec![]).await;
    for id in ["", ".", ".."] {
        let error = api::resume_owner_grant(&fake.crew(), id, &Default::default())
            .await
            .unwrap_err();
        assert!(matches!(error, Error::Encode(_)), "{id:?}: {error}");
    }
    assert!(fake.seen().is_empty());
}

#[tokio::test]
async fn a_retry_after_too_large_for_a_duration_is_left_unset() {
    let fake = fake(vec![answer(
        "503 Service Unavailable",
        "application/json",
        "retry-after: 1e20\r\n",
        "{}",
    )])
    .await;
    let error = api::list_models(&fake.crew(), &Default::default())
        .await
        .unwrap_err();
    assert_eq!(
        error.api().map(|e| (e.status, e.retry_after)),
        Some((503, None))
    );
}

#[tokio::test]
async fn a_stream_request_answered_with_json_is_an_error_not_an_empty_stream() {
    let fake = fake(vec![json("200 OK", serde_json::json!({"id": "resp_4"}))]).await;
    let request: types::CreateResponseRequest =
        serde_json::from_value(serde_json::json!({"model": "agent", "input": "hello"})).unwrap();
    let error = fake
        .crew()
        .stream_response(&request, Default::default())
        .await
        .unwrap_err();
    assert!(
        matches!(error, Error::Decode { status: 200, .. }),
        "{error}"
    );
}

#[tokio::test]
async fn an_event_cut_off_mid_line_is_dropped_and_the_chat_stream_says_where_to_resume() {
    let frames = format!(
        "{}data: {{\"type\":\"response.output_te",
        event("response.output_text.delta", 5, ",\"delta\":\"x\"")
    );
    let fake = fake(vec![sse(&frames)]).await;
    let items: Vec<_> = fake
        .crew()
        .stream_chat("chat_1", Some("resp_1"), Some(4))
        .await
        .unwrap()
        .collect()
        .await;
    assert_eq!(items.len(), 2);
    match &items[1] {
        Err(Error::StreamClosed(closed)) => assert_eq!(closed.sequence_number, Some(5)),
        other => panic!("expected StreamClosed, got {other:?}"),
    }
}

#[test]
fn streamed_output_items_keep_unknown_fields_and_their_variant() {
    let payload = serde_json::json!({
        "type": "response.output_item.done", "sequence_number": 1,
        "item": {
            "type": "mcp_call", "id": "call_1", "server_label": "builtin",
            "name": "example_tool", "status": "incomplete", "approval_request_id": "apr_1"
        }
    });
    let event: types::ResponseStreamEvent = serde_json::from_value(payload.clone()).unwrap();
    let Some(types::OutputItem::McpCallItem(item)) = &event.item else {
        panic!("expected McpCallItem, got {:?}", event.item);
    };
    assert_eq!(item.status.as_deref(), Some("incomplete"));
    assert_eq!(item.extra["approval_request_id"], "apr_1");
    assert_eq!(serde_json::to_value(&event).unwrap(), payload);

    // Even with every MessageItem field, the required type still selects McpCallItem.
    let mut overlapping = payload;
    overlapping["item"]["role"] = serde_json::json!("assistant");
    overlapping["item"]["content"] = serde_json::json!([]);
    let event: types::ResponseStreamEvent = serde_json::from_value(overlapping).unwrap();
    assert!(matches!(
        event.item,
        Some(types::OutputItem::McpCallItem(_))
    ));

    let message = serde_json::json!({
        "type": "response.output_item.done", "sequence_number": 2,
        "item": {
            "type": "message", "id": "msg_1", "role": "assistant",
            "content": [], "status": "completed", "future_field": true
        }
    });
    let event: types::ResponseStreamEvent = serde_json::from_value(message.clone()).unwrap();
    assert!(matches!(
        &event.item,
        Some(types::OutputItem::MessageItem(_))
    ));
    assert_eq!(serde_json::to_value(&event).unwrap(), message);
}

#[test]
fn a_bot_health_with_values_added_later_is_read() {
    let payload = serde_json::json!({
        "object": "bot.health", "bot": "scout", "status": "later_status", "engine": "later_engine",
        "queued": 0, "stall_after_seconds": 600,
        "turn": {"started_at": 1, "last_activity_at": 2, "waiting_for": "later_wait", "stalled": false}
    });
    let health: types::OwnerBotHealth = serde_json::from_value(payload.clone()).unwrap();
    assert_eq!(health.status, "later_status");
    assert_eq!(serde_json::to_value(&health).unwrap(), payload);
}

#[test]
fn inline_artifact_comments_keep_unknown_timestamps() {
    let payload = serde_json::json!({
        "comments": [{
            "id": "comment_1", "body": "Looks good", "from_app": true, "status": "open",
            "created_at": "2026-12-18T10:00:00Z", "updated_at": "2026-12-18T10:01:00Z"
        }],
        "remote_sync_error": null
    });
    let comments: types::OwnerArtifactComments = serde_json::from_value(payload.clone()).unwrap();
    let item = &comments.comments[0];
    assert_eq!(item.extra["created_at"], "2026-12-18T10:00:00Z");
    assert_eq!(item.extra["updated_at"], "2026-12-18T10:01:00Z");
    assert_eq!(serde_json::to_value(&comments).unwrap(), payload);
}

#[test]
fn a_bots_servers_decode_whatever_an_app_registered() {
    let payload = serde_json::json!({"object": "list", "revision": "r1", "data": [
        {"object": "crew.bot_mcp_server", "name": "notes:args", "revision": "r1",
         "command": "/n", "args": [], "env": {}, "status": {"state": "not_checked"}},
        {"object": "crew.bot_mcp_server", "name": "notes:text", "revision": "r1",
         "command": "/n", "args": ["80"],
         "env": {"PORT": {"set": true, "stored_in": "app_registration"}},
         "status": {"state": "not_checked"}},
        {"object": "crew.bot_mcp_server", "name": "notes:none", "revision": "r1",
         "status": {"state": "not_checked"}},
        {"object": "crew.bot_mcp_server", "name": "later", "revision": "r1",
         "url": "https://a.example.com/",
         "headers": {"A": {"set": true, "stored_in": "somewhere_new"}},
         "status": {"state": "not_checked"}}
    ]});
    let listed: types::OwnerBotMcpServerList = serde_json::from_value(payload.clone()).unwrap();
    assert_eq!(listed.data.len(), 4);
    assert!(listed.data[2].command.is_none());
    assert_eq!(
        serde_json::to_value(&listed.data[1]).unwrap(),
        payload["data"][1]
    );
    assert_eq!(
        serde_json::to_value(&listed.data[3]).unwrap(),
        payload["data"][3]
    );
}

#[test]
fn a_credential_in_a_response_type_is_not_printed_by_debug() {
    let token: types::EntryToken = serde_json::from_value(serde_json::json!({
        "access_token": "tok_secret", "token_type": "Bearer", "expires_in": 300, "grant_id": "grt_1",
        "scope": "models:read", "crew_endpoint": "https://example.invalid"
    }))
    .unwrap();
    let shown = format!("{token:?}");
    assert!(
        !shown.contains("tok_secret") && shown.contains("<redacted>"),
        "{shown}"
    );
    // The wire form still carries it.
    assert_eq!(
        serde_json::to_value(&token).unwrap()["access_token"],
        "tok_secret"
    );
}

#[test]
fn an_empty_list_is_sent_and_a_missing_one_is_left_out() {
    // In an approval, `scopes: []` is refused (400 invalid_scope); leaving it out gives the requested ones.
    let none: types::GrantRequestDecision =
        serde_json::from_value(serde_json::json!({"decision": "approve"})).unwrap();
    let empty: types::GrantRequestDecision =
        serde_json::from_value(serde_json::json!({"decision": "approve", "scopes": []})).unwrap();
    assert!(serde_json::to_value(&none).unwrap().get("scopes").is_none());
    assert_eq!(
        serde_json::to_value(&empty).unwrap()["scopes"],
        serde_json::json!([])
    );
}

#[test]
fn the_address_must_be_http() {
    assert!(matches!(
        Crew::new("ftp://127.0.0.1", "t"),
        Err(Error::InvalidBaseUrl(_))
    ));
    assert!(matches!(
        Crew::new("not a url", "t"),
        Err(Error::InvalidBaseUrl(_))
    ));
    let crew = Crew::new("http://127.0.0.1:5476///", "t").unwrap();
    assert_eq!(crew.base_url(), "http://127.0.0.1:5476");
}

#[tokio::test]
async fn normalised_addresses_reach_the_gateway_and_keep_the_path_prefix() {
    for (scheme, suffix, prefix) in [
        ("http", " ", ""),
        ("HTTP", "/", ""),
        ("http", "/prefix/// ", "/prefix"),
    ] {
        let fake = fake(vec![json(
            "200 OK",
            serde_json::json!({"object": "list", "data": []}),
        )])
        .await;
        let address = format!(
            "{scheme}://{}{suffix}",
            fake.base_url.strip_prefix("http://").unwrap()
        );
        let crew = Crew::builder().base_url(address).build().unwrap();
        assert_eq!(crew.base_url(), format!("{}{prefix}", fake.base_url));
        let models = api::list_models(&crew, &Default::default()).await.unwrap();
        assert!(models.data.is_empty());
        assert_eq!(fake.seen()[0].target, format!("{prefix}/v1/models"));
    }
}

#[test]
fn invalid_addresses_never_echo_credentials() {
    for address in [
        "http://user:secret_password@localhost",
        "http://secret_password@localhost",
        "http://:secret_password@localhost",
        "http://user:secret_password@localhost:invalid",
        "ftp://user:secret_password@localhost",
        "http://localhost/?secret_password",
        "http://localhost/#secret_password",
    ] {
        let error = Crew::new(address, "t").unwrap_err();
        assert!(matches!(error, Error::InvalidBaseUrl(_)));
        for text in [error.to_string(), format!("{error:?}")] {
            assert!(!text.contains("secret_password"));
            assert!(!text.contains(address));
        }
    }
}

#[test]
fn browser_only_approval_decisions_are_not_in_the_native_api() {
    assert!(!api::OPERATIONS
        .iter()
        .any(|op| op.name == "decide_approval"));
    assert!(
        !include_str!("../src/generated/operations.rs").contains("pub async fn decide_approval(")
    );
    assert!(api::OPERATIONS
        .iter()
        .any(|op| op.name == "decide_owner_approval"));
}

#[test]
fn every_operation_is_listed_once() {
    let mut names: Vec<_> = api::OPERATIONS.iter().map(|op| op.name).collect();
    let count = names.len();
    names.sort_unstable();
    names.dedup();
    assert_eq!(names.len(), count);
    let responses = api::OPERATIONS
        .iter()
        .find(|op| op.name == "create_response")
        .unwrap();
    assert_eq!(responses.stream_event, Some("ResponseStreamEvent"));
}
