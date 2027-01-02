//! The Rust client for the Crew API of a Kiro Crew. PREVIEW.
//!
//! ```no_run
//! # async fn run() -> Result<(), kiro_crew::Error> {
//! use futures_util::StreamExt;
//! use kiro_crew::{api, types, Crew};
//!
//! let crew = Crew::builder().base_url("http://127.0.0.1:5476").token("<token>").build()?;
//! for model in api::list_models(&crew, &Default::default()).await?.data {
//!     println!("{}", model.id);
//! }
//!
//! let request: types::CreateResponseRequest =
//!     serde_json::from_value(serde_json::json!({"model": "agent", "input": "hello"}))
//!         .expect("a request the spec allows");
//! let mut events = crew.stream_response(&request, Default::default()).await?;
//! while let Some(event) = events.next().await {
//!     println!("{}", event?.type_);
//! }
//! # Ok(())
//! # }
//! ```
//!
//! Everything under `generated` comes from the Crew API spec and is never
//! edited by hand: [`types`] holds the request and response types, and [`api`]
//! one async function per native-callable operation. This crate's own code is the address, the
//! credential, the declared API version, the errors and streaming.
//!
//! No call is retried. A refusal carries `Retry-After` in
//! [`CrewApiError::retry_after`], and the caller decides; a second
//! `POST /v1/responses` would run, and charge for, a second turn.

#![forbid(unsafe_code)]
#![warn(missing_docs)]

use std::fmt;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Duration;

#[rustfmt::skip]
#[allow(missing_docs, clippy::all, clippy::pedantic)]
mod generated;
mod stream;
mod transport;

pub use generated::types;
pub use stream::{EventStream, EventsFilter, StreamOptions};

/// One async function per native-callable Crew API operation. Each takes the [`Crew`] first.
pub mod api {
    pub use crate::generated::operations::*;
}

/// The Crew API version this client was generated from. Sent as `Crew-API-Version`.
pub const CREW_API_VERSION: &str = "1.0";
/// The gateway on this machine.
pub const DEFAULT_BASE_URL: &str = "http://127.0.0.1:5476";
/// How long establishing a connection may take.
pub const CONNECT_TIMEOUT: Duration = Duration::from_secs(60);
/// How long a stream may stay silent. The gateway sends a keep-alive comment
/// every 15 seconds. Non-stream calls have no read timeout.
pub const STREAM_IDLE_TIMEOUT: Duration = Duration::from_secs(60);

/// A response that carries a cache validator for a conditional request.
#[derive(Debug, Clone)]
pub struct Conditional<T> {
    /// `None` on 304 Not Modified: the caller's cached copy is current.
    pub body: Option<T>,
    /// The value to send as `If-None-Match` next time. On 304, this is the
    /// server's ETag if sent; it does not fall back to the request's validator.
    pub etag: Option<String>,
}

type TokenFuture = Pin<Box<dyn Future<Output = Option<String>> + Send>>;

#[derive(Clone)]
enum Token {
    None,
    Fixed(String),
    Source(Arc<dyn Fn() -> TokenFuture + Send + Sync>),
}

/// A connection to one Kiro Crew. Pass it as the first argument of every
/// [`api`] function. Cloning it is cheap and shares the connection pool.
#[derive(Clone)]
pub struct Crew {
    http: reqwest::Client,
    stream_http: reqwest::Client,
    base_url: String,
    token: Token,
    api_version: Option<String>,
    timeout: Option<Duration>,
}

impl fmt::Debug for Crew {
    // The credentials stay out: a Debug line ends up in logs.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Crew")
            .field("base_url", &self.base_url)
            .field("api_version", &self.api_version)
            .finish_non_exhaustive()
    }
}

impl Crew {
    /// A builder; [`CrewBuilder::build`] makes the connection.
    pub fn builder() -> CrewBuilder {
        CrewBuilder::default()
    }

    /// A connection to `base_url` with a fixed Bearer credential.
    pub fn new(base_url: impl Into<String>, token: impl Into<String>) -> Result<Self, Error> {
        Self::builder().base_url(base_url).token(token).build()
    }

    /// The address, with no `/` at the end.
    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    /// The current Bearer credential, when there is one.
    pub async fn bearer(&self) -> Option<String> {
        match &self.token {
            Token::None => None,
            Token::Fixed(token) => Some(token.clone()),
            Token::Source(source) => source().await,
        }
    }

    /// The address and key for an OpenAI-compatible client: only these two differ.
    /// The key is read once, here.
    pub async fn openai_options(&self) -> (String, String) {
        (
            format!("{}/v1", self.base_url),
            self.bearer().await.unwrap_or_default(),
        )
    }
}

/// Builds a [`Crew`].
#[derive(Default)]
pub struct CrewBuilder {
    base_url: Option<String>,
    token: Option<Token>,
    api_version: Option<Option<String>>,
    timeout: Option<Duration>,
}

impl CrewBuilder {
    /// Where the Kiro Crew is. Default: [`DEFAULT_BASE_URL`].
    pub fn base_url(mut self, base_url: impl Into<String>) -> Self {
        self.base_url = Some(base_url.into());
        self
    }

    /// A fixed Bearer credential. It is never logged or put in an error message.
    pub fn token(mut self, token: impl Into<String>) -> Self {
        self.token = Some(Token::Fixed(token.into()));
        self
    }

    /// A function that returns the current Bearer credential, called before each
    /// request. Local access tokens last 5 minutes, so an app that refreshes
    /// passes one.
    pub fn token_source<F, Fut>(mut self, source: F) -> Self
    where
        F: Fn() -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Option<String>> + Send + 'static,
    {
        self.token = Some(Token::Source(Arc::new(move || Box::pin(source()))));
        self
    }

    /// The Crew API version to declare; `None` sends no `Crew-API-Version`.
    /// Default: [`CREW_API_VERSION`].
    pub fn api_version(mut self, version: Option<String>) -> Self {
        self.api_version = Some(version);
        self
    }

    /// Set an optional total time limit for non-stream calls, including reading
    /// the response body. By default there is no total or read timeout for these
    /// calls. This does not change the connect timeout or stream idle timeout.
    pub fn timeout(mut self, timeout: Duration) -> Self {
        self.timeout = Some(timeout);
        self
    }

    /// Make the connection. Requires an http or https URL without userinfo, a query or a fragment.
    pub fn build(self) -> Result<Crew, Error> {
        let mut base_url = self.base_url.unwrap_or_else(|| DEFAULT_BASE_URL.to_owned());
        while base_url.ends_with('/') {
            base_url.pop();
        }
        let parsed = reqwest::Url::parse(&base_url)
            .map_err(|_| Error::InvalidBaseUrl("the address could not be parsed"))?;
        if !matches!(parsed.scheme(), "http" | "https")
            || parsed.query().is_some()
            || parsed.fragment().is_some()
        {
            return Err(Error::InvalidBaseUrl(
                "expected http or https without a query or fragment",
            ));
        }
        if !parsed.username().is_empty() || parsed.password().is_some() {
            return Err(Error::InvalidBaseUrl("userinfo is not allowed"));
        }
        // A Kiro Crew on this machine is plain HTTP: a proxy from the environment
        // would receive the credential, so a loopback address never uses one.
        let loopback = is_loopback_host(parsed.host_str().unwrap_or(""));
        // Both clients enforce the same redirect and proxy rules.
        let client_builder = || {
            let mut builder = reqwest::Client::builder()
                // Never forward a credential to a redirect destination.
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(CONNECT_TIMEOUT);
            if loopback {
                builder = builder.no_proxy();
            }
            builder
        };
        let http = client_builder().build().map_err(Error::Http)?;
        let stream_http = client_builder()
            .read_timeout(STREAM_IDLE_TIMEOUT)
            .build()
            .map_err(Error::Http)?;
        Ok(Crew {
            http,
            stream_http,
            base_url: parsed.as_str().trim_end_matches('/').to_owned(),
            token: self.token.unwrap_or(Token::None),
            api_version: self
                .api_version
                .unwrap_or_else(|| Some(CREW_API_VERSION.to_owned())),
            timeout: self.timeout,
        })
    }
}

fn is_loopback_host(host: &str) -> bool {
    let lower = host.to_ascii_lowercase();
    let lower = lower.strip_suffix('.').unwrap_or(&lower);
    lower == "localhost"
        || lower.ends_with(".localhost")
        || host
            .trim_start_matches('[')
            .trim_end_matches(']')
            .parse::<std::net::IpAddr>()
            .is_ok_and(|ip| match ip {
                std::net::IpAddr::V4(ip) => ip.is_loopback(),
                std::net::IpAddr::V6(ip) => {
                    ip.is_loopback() || ip.to_ipv4_mapped().is_some_and(|ip| ip.is_loopback())
                }
            })
}

/// Every error this crate returns.
#[derive(Debug)]
#[non_exhaustive]
pub enum Error {
    /// The Kiro Crew answered with a refusal, or a status the operation does not document.
    Api(Box<CrewApiError>),
    /// A chat stream closed before its turn ended.
    StreamClosed(StreamClosedError),
    /// A success answer that does not match the spec: the client and the Kiro Crew disagree.
    Decode {
        /// The HTTP status of the answer.
        status: u16,
        /// What did not match.
        detail: String,
    },
    /// The request could not be sent, or the answer could not be read.
    Http(reqwest::Error),
    /// A request body could not be written as JSON or as a form.
    Encode(serde_json::Error),
    /// The base address is invalid. Carries a reason, never the address.
    InvalidBaseUrl(&'static str),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Api(error) => error.fmt(f),
            Error::StreamClosed(error) => error.fmt(f),
            Error::Decode { status, detail } => {
                write!(f, "the answer ({status}) does not match the spec: {detail}")
            }
            Error::Http(error) => write!(f, "the request failed: {error}"),
            Error::Encode(error) => write!(f, "the request body could not be written: {error}"),
            Error::InvalidBaseUrl(reason) => write!(f, "invalid base address: {reason}"),
        }
    }
}

impl std::error::Error for Error {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Error::Http(error) => Some(error),
            Error::StreamClosed(error) => Some(error),
            Error::Encode(error) => Some(error),
            _ => None,
        }
    }
}

impl Error {
    /// The refusal, when this error is one.
    pub fn api(&self) -> Option<&CrewApiError> {
        match self {
            Error::Api(error) => Some(error),
            _ => None,
        }
    }
}

/// A refusal: the status, and what the error body says when it parses.
#[derive(Debug, Clone)]
pub struct CrewApiError {
    /// The HTTP status.
    pub status: u16,
    /// The Crew API error code, or the OAuth error name. The set is open: fall back on `status`.
    pub code: Option<String>,
    /// The error type, `oauth_error` for an OAuth error body.
    pub type_: Option<String>,
    /// The message the server wrote.
    pub message: Option<String>,
    /// The request id, from the body or `X-Request-Id`.
    pub request_id: Option<String>,
    /// From `Retry-After`, when it is a number of seconds.
    pub retry_after: Option<Duration>,
    /// The decoded JSON body, when there was one.
    pub body: Option<serde_json::Value>,
    method: String,
    path: String,
}

impl fmt::Display for CrewApiError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} {} -> {}", self.method, self.path, self.status)?;
        if let Some(code) = &self.code {
            write!(f, " {code}")?;
        }
        if let Some(message) = &self.message {
            write!(f, ": {message}")?;
        }
        if let Some(request_id) = &self.request_id {
            write!(f, " (request {request_id})")?;
        }
        Ok(())
    }
}

impl std::error::Error for CrewApiError {}

/// A chat stream closed before its turn's terminal event (`response.completed`,
/// `response.failed` or `response.incomplete`): the reply it carried is cut off.
/// The server closes a chat stream that way when the chat leaves the list or the
/// credential fails its check. Resume with `response_id` and
/// `starting_after = sequence_number`.
#[derive(Debug, Clone)]
pub struct StreamClosedError {
    /// The Response id of this run, when the stream named it or the caller passed it.
    pub response_id: Option<String>,
    /// The `sequence_number` of the last event read, when any was.
    pub sequence_number: Option<i64>,
    /// The transport error, when the response body could not be read.
    pub source: Option<Arc<reqwest::Error>>,
}

impl fmt::Display for StreamClosedError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("the chat stream closed before the turn ended")?;
        if let Some(id) = &self.response_id {
            match self.sequence_number {
                Some(n) => write!(f, " (response {id}, after event {n})")?,
                None => write!(f, " (response {id}, after event none)")?,
            }
        }
        Ok(())
    }
}

impl std::error::Error for StreamClosedError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        self.source.as_deref().map(|error| error as _)
    }
}

#[cfg(test)]
mod tests {
    use super::is_loopback_host;

    #[test]
    fn loopback_hosts_are_classified_without_dns() {
        for host in [
            "localhost",
            "LOCALHOST",
            "localhost.",
            "crew.localhost",
            "crew.localhost.",
            "127.0.0.1",
            "127.1.2.3",
            "[::1]",
            "[::ffff:127.0.0.1]",
        ] {
            assert!(is_loopback_host(host), "expected loopback: {host:?}");
        }
        for host in [
            "example.com",
            "localhost.example.com",
            "10.0.0.1",
            "[::ffff:10.0.0.1]",
            "",
        ] {
            assert!(!is_loopback_host(host), "expected non-loopback: {host:?}");
        }
    }
}
