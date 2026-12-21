# kiro-crew

The Rust client for the Crew API of a Kiro Crew: the HTTP API that apps call
to list a Kiro Crew's models, run turns on it and read its events.

## Preview

The Crew API is a preview, and so is this client. Names, fields and behaviour
may change between releases without notice. The client covers the native-callable operations
the gateway serves today. Once a maintainer has published it to crates.io, it
is a pre-release there, which Cargo picks only when it is named exactly:

```toml
[dependencies]
kiro-crew = "=1.0.0-preview.0"
```

Until that version is on crates.io, or to use changes that are not released,
depend on this repository instead:
`kiro-crew = { git = "https://github.com/kirodotdev/KiroCrew" }`.

Rust 1.85 or newer, on a tokio runtime.

## Use

```rust
use futures_util::StreamExt;
use kiro_crew::{api, types, Crew};

let crew = Crew::new("http://127.0.0.1:5476", token)?;
for model in api::list_models(&crew, &Default::default()).await?.data {
    println!("{}", model.id);
}

let request: types::CreateResponseRequest =
    serde_json::from_value(serde_json::json!({"model": "agent", "input": "hello"}))?;
let mut events = crew.stream_response(&request, Default::default()).await?;
while let Some(event) = events.next().await {
    println!("{}", event?.type_);
}
```

Each operation is one async function in `api` that takes the `Crew` first,
then the path parameters, then the body, then a `...Params` struct of the
optional parameters (`&Default::default()` for none). It returns the
operation's type from `types`, or an `Error`. `Error::Api` holds a
`CrewApiError` with the status, the Crew API error code, the request id and
`Retry-After`; the set of codes is open, so fall back on the status.

Approvals are answered by the machine owner with `api::decide_owner_approval`.

`Crew::builder().token_source(...)` takes a function that returns the current
credential, for a token that expires. The credential is never logged or put in
an error message, and a redirect is handed back, never followed.

No call is retried. `stream_response` sends its request once, because a second
`POST /v1/responses` runs a second turn; pass `StreamOptions::idempotency_key`
to make a retry safe. `resume_response`, `stream_events` and `stream_chat` pick
a stream up again; `stream_chat` ends with `Error::StreamClosed` when the
stream closes before the turn ends.

Non-stream calls have no total or read timeout by default, so a long-running
turn can finish. Set `Crew::builder().timeout(duration)` to opt into a total
limit for non-stream calls, including reading the response body. Both clients
use a 60-second connect timeout (`CONNECT_TIMEOUT`). Streams have no total
limit and a 60-second read timeout (`STREAM_IDLE_TIMEOUT`); the gateway sends
a keep-alive comment every 15 seconds.

## Features

| Feature | What it does |
|---|---|
| `rustls` (default) | TLS through rustls |
| `native-tls` | TLS through the platform's own library |

A Kiro Crew on `127.0.0.1` is plain HTTP and needs neither
(`default-features = false`).

## Test

```bash
cargo test                                   # offline: against a fake gateway on 127.0.0.1
CREW_BASE_URL=http://127.0.0.1:<port> CREW_OWNER_TOKEN=<token> cargo test --test live
```

Set `CREW_LIVE_MODEL` as well to stream one turn with that model.

## Source

`src/generated/` is generated from the Crew API spec by
`packages/crew-sdk/tools/regenerate.sh` and never edited by hand. The source,
the OpenAPI it is generated from and the issue tracker are in
[kirodotdev/KiroCrew](https://github.com/kirodotdev/KiroCrew/tree/main/packages/crew-sdk).
