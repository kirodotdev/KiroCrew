//! The part every generated operation calls through: it builds the request
//! (address, credential, declared version), sends it once, and turns the
//! answer into the operation's type or an [`Error`].

use std::time::Duration;

use reqwest::header::{HeaderMap, HeaderValue, ACCEPT, AUTHORIZATION, CONTENT_TYPE, RETRY_AFTER};
use serde::de::DeserializeOwned;

use crate::{Crew, CrewApiError, Error};

const VERSION_HEADER: &str = "Crew-API-Version";

/// A way an operation accepts a credential, from the security schemes it lists.
#[derive(Debug, Clone, Copy)]
pub(crate) enum Auth {
    /// `Authorization: Bearer <token>`.
    Bearer,
}

pub(crate) enum Body {
    None,
    Json(serde_json::Value),
    Form(serde_json::Value),
    Multipart(reqwest::multipart::Form),
}

/// One request, as a generated operation describes it.
pub(crate) struct Call {
    method: &'static str,
    path: &'static str,
    path_params: Vec<(&'static str, String)>,
    auth: &'static [Auth],
    pub(crate) query: Vec<(&'static str, String)>,
    pub(crate) headers: Vec<(&'static str, String)>,
    pub(crate) body: Body,
    stream: bool,
}

impl Call {
    pub(crate) fn new(
        method: &'static str,
        path: &'static str,
        path_params: Vec<(&'static str, String)>,
        auth: &'static [Auth],
    ) -> Self {
        Call {
            method,
            path,
            path_params,
            auth,
            query: Vec::new(),
            headers: Vec::new(),
            body: Body::None,
            stream: false,
        }
    }

    pub(crate) fn method(&self) -> &'static str {
        self.method
    }

    /// The path as the spec writes it, before the parameters are filled in.
    pub(crate) fn path(&self) -> &'static str {
        self.path
    }

    /// The same request, asking for an event stream: `Accept: text/event-stream`
    /// and no limit on how long the whole answer takes.
    pub(crate) fn streaming(mut self) -> Self {
        self.stream = true;
        self
    }
}

/// The statuses an operation documents as success, and what each carries.
pub(crate) enum Expect {
    /// A JSON body of the operation's type.
    Json(&'static [u16]),
    /// A JSON body on the first list, no body on the second (such as 304).
    JsonOrEmpty(&'static [u16], &'static [u16]),
    /// The answer as it came: no body, or one the spec does not type.
    Raw(&'static [u16]),
}

/// A success answer, before its body is read.
pub(crate) struct Answer {
    response: reqwest::Response,
    empty: bool,
}

impl Answer {
    pub(crate) async fn json<T: DeserializeOwned>(self) -> Result<T, Error> {
        let status = self.response.status().as_u16();
        let is_json = self
            .response
            .headers()
            .get(CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .is_some_and(|v| v.contains("json"));
        if !is_json {
            // For example a streamed answer to an operation typed to return JSON.
            return Err(Error::Decode {
                status,
                detail: "the answer is not application/json".into(),
            });
        }
        let bytes = self.response.bytes().await.map_err(Error::Http)?;
        serde_json::from_slice(&bytes).map_err(|e| Error::Decode {
            status,
            detail: e.to_string(),
        })
    }

    pub(crate) async fn json_or_none<T: DeserializeOwned>(self) -> Result<Option<T>, Error> {
        if self.empty {
            return Ok(None);
        }
        self.json().await.map(Some)
    }

    pub(crate) async fn conditional<T: DeserializeOwned>(
        self,
    ) -> Result<crate::Conditional<T>, Error> {
        let etag = self
            .response
            .headers()
            .get(reqwest::header::ETAG)
            .and_then(|v| v.to_str().ok())
            .map(str::to_owned);
        let body = self.json_or_none().await?;
        Ok(crate::Conditional { body, etag })
    }

    pub(crate) fn into_response(self) -> reqwest::Response {
        self.response
    }
}

/// Percent-encode one path segment: everything but the unreserved characters.
fn encode_segment(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for byte in value.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~') {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// A JSON body without its `stream` field: a generated operation reads JSON only,
/// and the helpers in stream.rs ask for a stream.
pub(crate) fn without_stream(mut body: serde_json::Value) -> serde_json::Value {
    if let Some(object) = body.as_object_mut() {
        object.remove("stream");
    }
    body
}

/// A form body's fields: strings as they are, other scalars as JSON text, nulls left out.
fn form_fields(body: &serde_json::Value) -> Result<Vec<(String, String)>, Error> {
    let Some(object) = body.as_object() else {
        return Err(Error::Encode(serde::ser::Error::custom(
            "a form body is an object",
        )));
    };
    let mut fields = Vec::with_capacity(object.len());
    for (name, value) in object {
        match value {
            serde_json::Value::Null => {}
            serde_json::Value::String(text) => fields.push((name.clone(), text.clone())),
            serde_json::Value::Array(_) | serde_json::Value::Object(_) => {
                return Err(Error::Encode(serde::ser::Error::custom(format!(
                    "form field {name} is not a single value"
                ))))
            }
            other => fields.push((name.clone(), other.to_string())),
        }
    }
    Ok(fields)
}

impl Crew {
    pub(crate) async fn request(&self, call: Call) -> Result<reqwest::Response, Error> {
        let mut path = call.path.to_owned();
        for (name, value) in &call.path_params {
            // A URL parser resolves `.` and `..` (also percent-encoded), which would
            // send the request, and its credential, to another route.
            if value.is_empty() || value == "." || value == ".." {
                return Err(Error::Encode(serde::ser::Error::custom(format!(
                    "path parameter {name} cannot be empty, . or .."
                ))));
            }
            path = path.replace(&format!("{{{name}}}"), &encode_segment(value));
        }
        let mut url = reqwest::Url::parse(&format!("{}{}", self.base_url, path))
            .map_err(|_| Error::InvalidBaseUrl("the request address could not be parsed"))?;
        if !call.query.is_empty() {
            let mut pairs = url.query_pairs_mut();
            for (name, value) in &call.query {
                pairs.append_pair(name, value);
            }
        }

        let mut headers = HeaderMap::new();
        if let Some(version) = &self.api_version {
            headers.insert(VERSION_HEADER, header_value(version)?);
        }
        for (name, value) in &call.headers {
            headers.append(*name, header_value(value)?);
        }
        if call.stream {
            headers.insert(ACCEPT, HeaderValue::from_static("text/event-stream"));
        }
        // The first way the operation accepts that this connection has a credential for.
        for way in call.auth {
            match way {
                Auth::Bearer => {
                    if let Some(token) = self.bearer().await.filter(|t| !t.is_empty()) {
                        let mut value = header_value(&format!("Bearer {token}"))?;
                        value.set_sensitive(true);
                        headers.insert(AUTHORIZATION, value);
                        break;
                    }
                }
            }
        }

        let method =
            reqwest::Method::from_bytes(call.method.as_bytes()).expect("a generated method name");
        let http = if call.stream {
            &self.stream_http
        } else {
            &self.http
        };
        let mut builder = http.request(method, url).headers(headers);
        if !call.stream {
            if let Some(timeout) = self.timeout {
                builder = builder.timeout(timeout);
            }
        }
        builder = match call.body {
            Body::None => builder,
            Body::Json(value) => builder
                .header(CONTENT_TYPE, "application/json")
                .body(value.to_string()),
            Body::Form(value) => builder.form(&form_fields(&value)?),
            Body::Multipart(form) => builder.multipart(form),
        };
        builder.send().await.map_err(Error::Http)
    }

    pub(crate) async fn send(&self, call: Call, expect: Expect) -> Result<Answer, Error> {
        let (method, path) = (call.method, call.path);
        let response = self.request(call).await?;
        let status = response.status().as_u16();
        let (with_body, empty): (&[u16], &[u16]) = match expect {
            Expect::Json(ok) | Expect::Raw(ok) => (ok, &[]),
            Expect::JsonOrEmpty(ok, empty) => (ok, empty),
        };
        if with_body.contains(&status) || empty.contains(&status) {
            return Ok(Answer {
                response,
                empty: empty.contains(&status),
            });
        }
        Err(refusal(response, method, path).await)
    }
}

fn header_value(value: &str) -> Result<HeaderValue, Error> {
    HeaderValue::from_str(value).map_err(|_| {
        Error::Encode(serde::ser::Error::custom(
            "a header value holds a character HTTP does not allow",
        ))
    })
}

/// Turn a refusal into an [`Error::Api`], with what the error body says when it parses.
pub(crate) async fn refusal(response: reqwest::Response, method: &str, path: &str) -> Error {
    let status = response.status().as_u16();
    let header_request_id = response
        .headers()
        .get("x-request-id")
        .and_then(|v| v.to_str().ok())
        .map(str::to_owned);
    let retry_after = response
        .headers()
        .get(RETRY_AFTER)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.trim().parse::<f64>().ok())
        .and_then(|s| Duration::try_from_secs_f64(s).ok());
    let body: Option<serde_json::Value> = match response.bytes().await {
        Ok(bytes) => serde_json::from_slice(&bytes).ok(),
        Err(_) => None,
    };
    Error::Api(Box::new(api_error(
        status,
        method,
        path,
        body,
        header_request_id,
        retry_after,
    )))
}

pub(crate) fn api_error(
    status: u16,
    method: &str,
    path: &str,
    body: Option<serde_json::Value>,
    header_request_id: Option<String>,
    retry_after: Option<Duration>,
) -> CrewApiError {
    let text = |v: Option<&serde_json::Value>| v.and_then(|v| v.as_str()).map(str::to_owned);
    let (mut code, mut type_, mut message, mut request_id) = (None, None, None, None);
    match body.as_ref().and_then(|b| b.get("error")) {
        Some(inner @ serde_json::Value::Object(_)) => {
            // The Crew API error body.
            code = text(inner.get("code"));
            type_ = text(inner.get("type"));
            message = text(inner.get("message"));
            request_id = text(inner.get("request_id"));
        }
        Some(serde_json::Value::String(error)) => {
            let sibling = text(body.as_ref().and_then(|b| b.get("code")));
            if let Some(sibling) = sibling.filter(|c| c != error) {
                // A gateway refusal outside the contract: a message, and its code beside it.
                code = Some(sibling);
                message = Some(error.clone());
            } else {
                // The OAuth error body (the local authorization routes repeat `error` as `code`).
                code = Some(error.clone());
                type_ = Some("oauth_error".into());
                message = text(body.as_ref().and_then(|b| b.get("error_description")));
            }
        }
        _ => {}
    }
    CrewApiError {
        status,
        code,
        type_,
        message,
        request_id: request_id.or(header_request_id),
        retry_after,
        body,
        method: method.to_owned(),
        path: path.to_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_segment_cannot_leave_its_place() {
        assert_eq!(encode_segment("conv_1"), "conv_1");
        assert_eq!(encode_segment("../x?y#z"), "..%2Fx%3Fy%23z");
        assert_eq!(encode_segment("a b/é"), "a%20b%2F%C3%A9");
    }

    #[test]
    fn a_huge_retry_after_is_dropped_not_a_panic() {
        assert_eq!(Duration::try_from_secs_f64(1e20).ok(), None);
        assert_eq!(
            without_stream(serde_json::json!({"stream": true, "model": "m"})),
            serde_json::json!({"model": "m"})
        );
    }

    #[test]
    fn a_form_body_is_flat_and_skips_nulls() {
        let body = serde_json::json!({"grant_type": "x", "n": 3, "skip": null});
        let mut fields = form_fields(&body).unwrap();
        fields.sort();
        assert_eq!(
            fields,
            vec![("grant_type".into(), "x".into()), ("n".into(), "3".into())]
        );
        assert!(form_fields(&serde_json::json!({"a": [1]})).is_err());
    }

    #[test]
    fn the_error_body_names_the_code_and_request() {
        let body = serde_json::json!({"error": {"code": "insufficient_scope", "type": "permission_error",
            "message": "no", "request_id": "req_1"}});
        let error = api_error(
            403,
            "GET",
            "/v1/models",
            Some(body),
            Some("req_h".into()),
            None,
        );
        assert_eq!(error.code.as_deref(), Some("insufficient_scope"));
        assert_eq!(error.request_id.as_deref(), Some("req_1"));
        assert_eq!(
            error.to_string(),
            "GET /v1/models -> 403 insufficient_scope: no (request req_1)"
        );

        let oauth = serde_json::json!({"error": "invalid_grant", "error_description": "used"});
        let error = api_error(
            400,
            "POST",
            "/v1/crew/token",
            Some(oauth),
            Some("req_h".into()),
            None,
        );
        assert_eq!(error.code.as_deref(), Some("invalid_grant"));
        assert_eq!(error.type_.as_deref(), Some("oauth_error"));
        assert_eq!(error.request_id.as_deref(), Some("req_h"));
    }

    #[test]
    fn a_refusal_message_with_its_code_beside_it_is_no_oauth_error() {
        let prune = serde_json::json!({"error": "Bots are being tidied; retry shortly.",
            "code": "prune_in_progress"});
        let error = api_error(
            503,
            "POST",
            "/v1/responses",
            Some(prune.clone()),
            None,
            None,
        );
        assert_eq!(error.code.as_deref(), Some("prune_in_progress"));
        assert_eq!(error.type_, None);
        assert_eq!(
            error.message.as_deref(),
            Some("Bots are being tidied; retry shortly.")
        );
        assert_eq!(error.body, Some(prune));

        // The local authorization routes repeat the OAuth error name as `code`.
        let oauth = serde_json::json!({"error": "invalid_grant", "error_description": "used",
            "code": "invalid_grant"});
        let error = api_error(400, "POST", "/oauth/token", Some(oauth), None, None);
        assert_eq!(error.code.as_deref(), Some("invalid_grant"));
        assert_eq!(error.type_.as_deref(), Some("oauth_error"));
        assert_eq!(error.message.as_deref(), Some("used"));
    }
}
