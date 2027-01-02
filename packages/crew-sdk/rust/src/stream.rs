//! Event streams: a turn of `POST /v1/responses`, a turn picked up again, the
//! instance's events, and a dashboard chat's running turn.
//!
//! Each request is sent once and never retried: sending `POST /v1/responses`
//! again would run, and charge for, a second turn.

use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll};

use futures_util::{Stream, StreamExt};
use serde::de::DeserializeOwned;

use crate::transport::{api_error, refusal, Auth, Body, Call};
use crate::{types, Crew, Error, StreamClosedError};

const AUTH: &[Auth] = &[Auth::Bearer];
const TERMINAL_EVENTS: [&str; 3] = [
    "response.completed",
    "response.failed",
    "response.incomplete",
];

/// Options for a stream request.
#[derive(Debug, Clone, Default)]
pub struct StreamOptions {
    /// Sent as `Idempotency-Key`: a retry with the same key gets the first
    /// turn's events instead of running a new turn.
    pub idempotency_key: Option<String>,
}

/// Filters for `GET /v1/crew/events`.
#[derive(Debug, Clone, Default)]
pub struct EventsFilter {
    /// Read this conversation's events. Cannot be combined with `chat`.
    pub conversation: Option<String>,
    /// Read this dashboard chat's events. Cannot be combined with `conversation`.
    pub chat: Option<String>,
    /// Sent as the `bot` query parameter. The gateway does not read it yet,
    /// so events are not filtered by Bot today.
    pub bots: Vec<String>,
    /// Resume after this cursor, from [`EventStream::last_event_id`].
    pub since: Option<i64>,
}

/// Events as they arrive. Ends after the last one; an item is an error when the
/// server ends the stream with a refusal or sends an event that does not parse.
pub struct EventStream<T> {
    inner: Pin<Box<dyn Stream<Item = Result<T, Error>> + Send>>,
    last_event_id: Arc<Mutex<Option<String>>>,
}

impl<T> EventStream<T> {
    /// The last SSE id reached while consuming the stream, including id-only
    /// blocks. `None` means no id has arrived; an empty id resets the cursor.
    /// For [`Crew::stream_events`], parse a nonempty id as `i64` and pass it as
    /// [`EventsFilter::since`] to resume, even if no data event arrived.
    pub fn last_event_id(&self) -> Option<String> {
        self.last_event_id.lock().unwrap().clone()
    }
}

impl<T> Stream for EventStream<T> {
    type Item = Result<T, Error>;

    fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        self.inner.as_mut().poll_next(cx)
    }
}

impl<T> std::fmt::Debug for EventStream<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("EventStream")
    }
}

/// A dispatched block; id-only blocks update the cursor without yielding data.
#[derive(Debug, PartialEq, Eq)]
struct SseBlock {
    event: String,
    data: Option<String>,
    id: Option<String>,
}

/// Turns the lines of an event stream into blocks in wire order.
#[derive(Default)]
struct SseReader {
    buffer: Vec<u8>,
    event: String,
    data: Vec<String>,
    id: Option<String>,
}

impl SseReader {
    /// Every whole event in `chunk` and the chunks before it.
    fn feed(&mut self, chunk: &[u8]) -> Vec<SseBlock> {
        self.buffer.extend_from_slice(chunk);
        let mut found = Vec::new();
        // A line ends at \n, \r\n or \r. A \r at the very end may be half of a \r\n.
        while let Some(end) = self.buffer.iter().position(|b| *b == b'\n' || *b == b'\r') {
            if self.buffer[end] == b'\r' && end + 1 == self.buffer.len() {
                break;
            }
            let skip = if self.buffer[end] == b'\r' && self.buffer.get(end + 1) == Some(&b'\n') {
                2
            } else {
                1
            };
            let line = String::from_utf8_lossy(&self.buffer[..end]).into_owned();
            self.buffer.drain(..end + skip);
            if let Some(event) = self.line(&line) {
                found.push(event);
            }
        }
        found
    }

    fn line(&mut self, line: &str) -> Option<SseBlock> {
        if line.is_empty() {
            return self.flush();
        }
        if line.starts_with(':') {
            return None; // a comment line; the gateway sends one as keep-alive
        }
        let (field, value) = line.split_once(':').unwrap_or((line, ""));
        let value = value.strip_prefix(' ').unwrap_or(value);
        match field {
            "event" => self.event = value.to_owned(),
            "data" => self.data.push(value.to_owned()),
            "id" if !value.contains('\0') => self.id = Some(value.to_owned()),
            _ => {}
        }
        None
    }

    /// The event in progress, at its closing blank line.
    fn flush(&mut self) -> Option<SseBlock> {
        let event = std::mem::take(&mut self.event);
        let id = self.id.take();
        if self.data.is_empty() && id.is_none() {
            return None;
        }
        let data = (!self.data.is_empty()).then(|| std::mem::take(&mut self.data).join("\n"));
        Some(SseBlock {
            event: if event.is_empty() {
                "message".to_owned()
            } else {
                event
            },
            data,
            id,
        })
    }
}

/// One event, or the refusal a stream ends with, or [`Error::Decode`] for a body off the spec.
///
/// `/v1/crew/events` ends a stream it cannot continue with an `error` event whose
/// data is the error envelope (410 `resync_required`). A Responses stream's
/// `error` event has no envelope (`{"type": "error", ...}`) and is an event like
/// any other.
fn parse<T: DeserializeOwned>(event: &str, data: &str, path: &str) -> Result<T, Error> {
    let raw: serde_json::Value = serde_json::from_str(data).map_err(|e| Error::Decode {
        status: 200,
        detail: format!("an event is not JSON: {e}"),
    })?;
    if event == "error" && raw.get("error").is_some_and(|e| e.is_object()) {
        return Err(Error::Api(Box::new(api_error(
            410,
            "GET",
            path,
            Some(raw),
            None,
            None,
        ))));
    }
    serde_json::from_value(raw).map_err(|e| Error::Decode {
        status: 200,
        detail: e.to_string(),
    })
}

struct State {
    bytes: Pin<Box<dyn Stream<Item = reqwest::Result<Vec<u8>>> + Send>>,
    reader: SseReader,
    pending: std::collections::VecDeque<SseBlock>,
    last_event_id: Arc<Mutex<Option<String>>>,
    path: String,
    done: bool,
}

fn events<T: DeserializeOwned + Send + 'static>(
    response: reqwest::Response,
    path: String,
) -> EventStream<T> {
    let bytes = response
        .bytes_stream()
        .map(|chunk| chunk.map(|b| b.to_vec()));
    let last_event_id = Arc::new(Mutex::new(None));
    let state = State {
        last_event_id: last_event_id.clone(),
        bytes: Box::pin(bytes),
        reader: SseReader::default(),
        pending: Default::default(),
        path,
        done: false,
    };
    let stream = futures_util::stream::unfold(state, |mut state| async move {
        loop {
            if let Some(block) = state.pending.pop_front() {
                if let Some(id) = block.id {
                    *state.last_event_id.lock().unwrap() = Some(id);
                }
                let Some(data) = block.data else {
                    continue;
                };
                if data == "[DONE]" {
                    return None; // the OpenAI end mark
                }
                let parsed = parse::<T>(&block.event, &data, &state.path);
                if parsed.is_err() {
                    state.pending.clear();
                    state.done = true;
                }
                return Some((parsed, state));
            }
            if state.done {
                return None;
            }
            match state.bytes.next().await {
                Some(Ok(chunk)) => {
                    let found = state.reader.feed(&chunk);
                    state.pending.extend(found);
                }
                Some(Err(error)) => {
                    state.done = true;
                    return Some((Err(Error::Http(error)), state));
                }
                None => {
                    // An event with no blank line after it is cut off: it is dropped,
                    // as the event-stream format says.
                    state.done = true;
                }
            }
        }
    });
    EventStream {
        inner: Box::pin(stream),
        last_event_id,
    }
}

impl Crew {
    async fn open<T: DeserializeOwned + Send + 'static>(
        &self,
        call: Call,
    ) -> Result<EventStream<T>, Error> {
        let (method, path) = (call.method(), call.path().to_owned());
        let response = self.request(call.streaming()).await?;
        if response.status().as_u16() != 200 {
            return Err(refusal(response, method, &path).await);
        }
        let is_stream = response
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .is_some_and(|v| v.starts_with("text/event-stream"));
        if !is_stream {
            // Read as a stream, it would end at once with no event and no error.
            return Err(Error::Decode {
                status: 200,
                detail: "the answer is not text/event-stream".into(),
            });
        }
        Ok(events(response, path))
    }

    /// `POST /v1/responses` with `stream: true`; yields each event as it arrives.
    pub async fn stream_response(
        &self,
        body: &types::CreateResponseRequest,
        options: StreamOptions,
    ) -> Result<EventStream<types::ResponseStreamEvent>, Error> {
        let mut value = serde_json::to_value(body).map_err(Error::Encode)?;
        if let Some(object) = value.as_object_mut() {
            object.insert("stream".into(), serde_json::Value::Bool(true));
        }
        let mut call = Call::new("POST", "/v1/responses", vec![], AUTH);
        call.body = Body::Json(value);
        if let Some(key) = options.idempotency_key {
            call.headers.push(("Idempotency-Key", key));
        }
        self.open(call).await
    }

    /// `GET /v1/responses/{id}?stream=true`: pick a stream up after event `starting_after`.
    /// A stream that starts with `response.created` (or at a `sequence_number` not past
    /// `starting_after`) is the whole stream again, as the server sends for a cursor taken
    /// after a tool call: drop the text gathered so far and rebuild it from this one.
    pub async fn resume_response(
        &self,
        response_id: &str,
        starting_after: Option<i64>,
    ) -> Result<EventStream<types::ResponseStreamEvent>, Error> {
        let mut call = Call::new(
            "GET",
            "/v1/responses/{response_id}",
            vec![("response_id", response_id.into())],
            AUTH,
        );
        call.query.push(("stream", "true".into()));
        if let Some(after) = starting_after {
            call.query.push(("starting_after", after.to_string()));
        }
        self.open(call).await
    }

    /// `GET /v1/crew/events` as an event stream: a conversation's or dashboard
    /// chat's events when selected, else the instance's events. `bots` filters
    /// replies. Resume with [`EventStream::last_event_id`] parsed as `since`.
    /// Combining `conversation` and `chat` returns [`Error::Encode`] without sending.
    pub async fn stream_events(
        &self,
        filter: EventsFilter,
    ) -> Result<EventStream<types::Event>, Error> {
        if filter.conversation.is_some() && filter.chat.is_some() {
            return Err(Error::Encode(serde::ser::Error::custom(
                "conversation and chat cannot be combined",
            )));
        }
        let mut call = Call::new("GET", "/v1/crew/events", vec![], AUTH);
        if let Some(conversation) = filter.conversation {
            call.query.push(("conversation", conversation));
        }
        if let Some(chat) = filter.chat {
            call.query.push(("chat", chat));
        }
        for bot in filter.bots {
            call.query.push(("bot", bot));
        }
        if let Some(since) = filter.since {
            call.query.push(("since", since.to_string()));
        }
        self.open(call).await
    }

    /// `GET /v1/crew/chats/{chat_id}/stream`: a dashboard chat's running turn,
    /// for the machine owner. Omit `response_id` and `starting_after` to start
    /// from the turn's first event. An idle chat is a 404 `turn_not_running`.
    ///
    /// The stream ends after the turn's terminal event. When it closes before
    /// one, its last item is [`Error::StreamClosed`], with the ids to resume from.
    pub async fn stream_chat(
        &self,
        chat_id: &str,
        response_id: Option<&str>,
        starting_after: Option<i64>,
    ) -> Result<EventStream<types::ResponseStreamEvent>, Error> {
        let mut call = Call::new(
            "GET",
            "/v1/crew/chats/{chat_id}/stream",
            vec![("chat_id", chat_id.into())],
            AUTH,
        );
        if let Some(id) = response_id {
            call.query.push(("response_id", id.into()));
        }
        if let Some(after) = starting_after {
            call.query.push(("starting_after", after.to_string()));
        }
        let inner: EventStream<types::ResponseStreamEvent> = self.open(call).await?;
        let last_event_id = inner.last_event_id.clone();
        let cursor = Cursor {
            inner,
            response_id: response_id.map(str::to_owned),
            sequence_number: starting_after,
            finished: false,
        };
        let stream = futures_util::stream::unfold(cursor, |mut cursor| async move {
            if cursor.finished {
                return None;
            }
            match cursor.inner.next().await {
                Some(Ok(event)) => {
                    if let Some(response) = &event.response {
                        cursor.response_id = Some(response.id.clone());
                    }
                    cursor.sequence_number = i64::try_from(event.sequence_number).ok();
                    cursor.finished = TERMINAL_EVENTS.contains(&event.type_.as_str());
                    Some((Ok(event), cursor))
                }
                Some(Err(error)) => {
                    cursor.finished = true;
                    let error = match error {
                        Error::Http(source) => Error::StreamClosed(StreamClosedError {
                            response_id: cursor.response_id.clone(),
                            sequence_number: cursor.sequence_number,
                            source: Some(Arc::new(source)),
                        }),
                        other => other,
                    };
                    Some((Err(error), cursor))
                }
                None => {
                    cursor.finished = true;
                    let closed = StreamClosedError {
                        response_id: cursor.response_id.clone(),
                        sequence_number: cursor.sequence_number,
                        source: None,
                    };
                    Some((Err(Error::StreamClosed(closed)), cursor))
                }
            }
        });
        Ok(EventStream {
            inner: Box::pin(stream),
            last_event_id,
        })
    }
}

struct Cursor {
    inner: EventStream<types::ResponseStreamEvent>,
    response_id: Option<String>,
    sequence_number: Option<i64>,
    finished: bool,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn events_split_across_chunks_and_line_endings() {
        let mut reader = SseReader::default();
        assert!(reader.feed(b": keep-alive\n\nevent: a\r").is_empty());
        assert!(reader.feed(b"\ndata: {\"x\":").is_empty());
        assert_eq!(
            reader.feed(b"1}\r\n\r\ndata: 2\rdata: 3\n\n"),
            vec![
                SseBlock {
                    event: "a".into(),
                    data: Some("{\"x\":1}".into()),
                    id: None
                },
                SseBlock {
                    event: "message".into(),
                    data: Some("2\n3".into()),
                    id: None
                },
            ]
        );
    }

    #[test]
    fn a_multibyte_character_may_split_across_chunks() {
        let mut reader = SseReader::default();
        let text = "data: é\n\n".as_bytes();
        assert!(reader.feed(&text[..7]).is_empty());
        assert_eq!(
            reader.feed(&text[7..]),
            vec![SseBlock {
                event: "message".into(),
                data: Some("é".into()),
                id: None
            }]
        );
    }

    #[test]
    fn an_error_envelope_ends_an_event_stream_but_a_responses_error_is_an_event() {
        let refusal = parse::<serde_json::Value>(
            "error",
            r#"{"error":{"code":"resync_required"}}"#,
            "/v1/crew/events",
        );
        let Err(Error::Api(error)) = refusal else {
            panic!("expected a refusal")
        };
        assert_eq!(
            (error.status, error.code.as_deref()),
            (410, Some("resync_required"))
        );
        let event =
            parse::<serde_json::Value>("error", r#"{"type":"error","code":"x"}"#, "/v1/responses")
                .unwrap();
        assert_eq!(event["type"], "error");
    }
}
