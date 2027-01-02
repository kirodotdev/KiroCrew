//! Slack Web API client: the same retries the Python server gives its calls
//! (an HTTP 429 waits its `Retry-After` and retries up to 3 times; a dropped
//! connection retries twice) and the same body rules (form for the read methods
//! real Slack accepts only that way, JSON for the rest). Redirects are refused.
//! A post or edit (`call_may`) asks Kiro Crew's policy again before each resend,
//! after a 429 or a dropped connection.

use std::future::Future;
use std::pin::Pin;
use std::time::Duration;

use reqwest::header::{AUTHORIZATION, HeaderMap};
use serde_json::{Map, Value};

pub const REAL_BASE: &str = "https://slack.com/api/";
const RATE_RETRIES: u32 = 3;
const CONNECT_RETRIES: u32 = 2;

/// Methods sent as a form body.
fn is_form(method: &str) -> bool {
    matches!(
        method,
        "conversations.history"
            | "conversations.replies"
            | "search.messages"
            | "users.conversations"
            | "users.info"
            | "conversations.info"
            | "auth.test"
            | "apps.connections.open"
            | "files.info"
            | "files.getUploadURLExternal"
            | "files.completeUploadExternal"
    )
}

/// Why a call failed: Slack's own error code, or a transport failure name.
#[derive(Debug)]
pub struct ApiError(pub String);

/// The error `call_may` gives when Kiro Crew's policy said no before a resend.
pub const REVOKED_ERROR: &str = "posting_revoked";

/// Asks Kiro Crew's policy whether a further write may go out.
pub type May<'a> = &'a (dyn Fn() -> Pin<Box<dyn Future<Output = bool> + Send + 'a>> + Sync);

#[derive(Clone)]
pub struct Slack {
    http: reqwest::Client,
    base: String,
    token: String,
    rate_retries: u32,
}

/// `timeout_s` bounds the connect and each read, as slack_sdk's and urllib's
/// socket timeouts do, never the whole transfer: a large file on a slow link may
/// take longer than that and still finish. `idle`: kept-open connections per host. 0 opens one per call, as slack_sdk's
/// urllib did; the loopback fake Slack needs that, because its http.server sends
/// headers and body as two segments and a kept-open connection then waits ~40 ms
/// on the client's delayed ACK.
pub fn http_client(timeout_s: u64, idle: usize) -> reqwest::Client {
    reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(timeout_s))
        .read_timeout(Duration::from_secs(timeout_s))
        .pool_max_idle_per_host(idle)
        .tcp_nodelay(true)
        .build()
        .expect("http client")
}

fn form_value(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Bool(b) => (if *b { "true" } else { "false" }).into(),
        other => other.to_string(),
    }
}

fn transport_name(e: &reqwest::Error) -> String {
    if e.is_timeout() {
        "TimeoutError".into()
    } else if e.is_connect() {
        "ConnectionError".into()
    } else {
        "URLError".into()
    }
}

impl Slack {
    pub fn new(base: &str, token: &str, keep_alive: bool) -> Self {
        Slack {
            http: http_client(45, if keep_alive { 2 } else { 0 }),
            base: format!("{}/", base.trim_end_matches('/')),
            token: token.into(),
            rate_retries: RATE_RETRIES,
        }
    }

    /// The same client, whose calls give an HTTP 429 back at once.
    pub fn no_rate_wait(&self) -> Self {
        Slack {
            rate_retries: 0,
            ..self.clone()
        }
    }

    /// One call with *token* (the bot's unless given); `None` values are dropped.
    pub async fn call_as(
        &self,
        token: &str,
        method: &str,
        body: Map<String, Value>,
    ) -> Result<(Value, HeaderMap), ApiError> {
        self.call_inner(token, method, body, None).await
    }

    /// A post or edit: an HTTP 429 or a dropped connection is waited out and resent
    /// only while `may` (Kiro Crew's policy, asked again after each wait) says yes;
    /// otherwise [`REVOKED_ERROR`].
    pub async fn call_may(
        &self,
        method: &str,
        body: Map<String, Value>,
        may: May<'_>,
    ) -> Result<Value, ApiError> {
        self.call_inner(&self.token, method, body, Some(may))
            .await
            .map(|(v, _)| v)
    }

    async fn call_inner(
        &self,
        token: &str,
        method: &str,
        body: Map<String, Value>,
        may: Option<May<'_>>,
    ) -> Result<(Value, HeaderMap), ApiError> {
        let mut clean: Map<String, Value> =
            body.into_iter().filter(|(_, v)| !v.is_null()).collect();
        if matches!(method, "chat.postMessage" | "chat.update") {
            // Slack fetches a link it unfurls with no one clicking it, so a URL the
            // bot was talked into posting would carry its query to that host.
            clean.insert("unfurl_links".into(), Value::Bool(false));
            clean.insert("unfurl_media".into(), Value::Bool(false));
        }
        let url = format!("{}{}", self.base, method);
        let (mut rate, mut conn) = (0u32, 0u32);
        loop {
            let req = self
                .http
                .post(&url)
                .header(AUTHORIZATION, format!("Bearer {token}"));
            let req = if is_form(method) {
                let pairs: Vec<(String, String)> = clean
                    .iter()
                    .map(|(k, v)| (k.clone(), form_value(v)))
                    .collect();
                req.form(&pairs)
            } else {
                req.json(&clean)
            };
            let resp = match req.send().await {
                Ok(r) => r,
                Err(e) if (e.is_connect() || e.is_request()) && conn < CONNECT_RETRIES => {
                    conn += 1;
                    tokio::time::sleep(Duration::from_millis(500)).await;
                    if let Some(may) = may
                        && !may().await
                    {
                        return Err(ApiError(REVOKED_ERROR.into()));
                    }
                    continue;
                }
                Err(e) => return Err(ApiError(transport_name(&e))),
            };
            if resp.status().as_u16() == 429 {
                if rate < self.rate_retries {
                    rate += 1;
                    let wait = resp
                        .headers()
                        .get("retry-after")
                        .and_then(|v| v.to_str().ok())
                        .and_then(|v| v.trim().parse::<u64>().ok())
                        .unwrap_or(1);
                    tokio::time::sleep(Duration::from_secs(wait.min(120))).await;
                    if let Some(may) = may
                        && !may().await
                    {
                        return Err(ApiError(REVOKED_ERROR.into()));
                    }
                    continue;
                }
                return Err(ApiError("ratelimited".into()));
            }
            let headers = resp.headers().clone();
            let data: Value = match resp.json().await {
                Ok(v) => v,
                Err(e) => return Err(ApiError(transport_name(&e))),
            };
            if data.get("ok").and_then(Value::as_bool) != Some(true) {
                let err = data
                    .get("error")
                    .and_then(Value::as_str)
                    .unwrap_or("failed")
                    .to_string();
                return Err(ApiError(err));
            }
            return Ok((data, headers));
        }
    }

    /// True for a loopback fake Slack (never real Slack).
    pub fn is_loopback(&self) -> bool {
        self.base.starts_with("http://127.0.0.1:") || self.base.starts_with("http://localhost:")
    }

    pub async fn call(&self, method: &str, body: Map<String, Value>) -> Result<Value, ApiError> {
        self.call_as(&self.token, method, body)
            .await
            .map(|(v, _)| v)
    }

    /// `auth.test`, with the headers (for `x-oauth-scopes`).
    pub async fn auth_test(&self) -> Result<(Value, HeaderMap), ApiError> {
        self.call_as(&self.token, "auth.test", Map::new()).await
    }

    /// Raw bytes to an upload URL Slack handed out (no token, like slack_sdk).
    pub async fn put_upload(&self, url: &str, data: Vec<u8>) -> Result<u16, ApiError> {
        let r = self
            .http
            .post(url)
            .body(data)
            .send()
            .await
            .map_err(|e| ApiError(transport_name(&e)))?;
        Ok(r.status().as_u16())
    }
}

/// `json!`-style object builder that keeps only the given keys.
#[macro_export]
macro_rules! obj {
    ($($k:expr => $v:expr),* $(,)?) => {{
        let mut m = serde_json::Map::new();
        $( m.insert($k.to_string(), serde_json::json!($v)); )*
        m
    }};
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    #[tokio::test]
    async fn no_rate_wait_gives_a_429_back_without_a_second_ask() {
        let srv = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}/api", srv.local_addr().unwrap());
        // One answer only: a second ask would find the listener gone.
        let served = tokio::spawn(async move {
            let (mut c, _) = srv.accept().await.unwrap();
            let _ = c.read(&mut [0u8; 4096]).await.unwrap();
            c.write_all(
                b"HTTP/1.1 429 X\r\nRetry-After: 3600\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
            )
            .await
            .unwrap();
        });
        let slack = Slack::new(&base, "xoxb-fake", false).no_rate_wait();
        let err = slack.call("files.info", Map::new()).await.unwrap_err();
        assert_eq!(err.0, "ratelimited");
        served.await.unwrap();
    }
}
