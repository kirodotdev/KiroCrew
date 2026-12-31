# kiro-crew

The Rust client for the Crew API of a Kiro Crew: the HTTP API that apps call
to list a Kiro Crew's models, run turns on it and read its events.

## Preview

The Crew API is a preview, and so is this client. Names, fields and behaviour
may change between releases without notice. The client covers the native-callable operations
the gateway serves today. It is a pre-release on crates.io, which Cargo picks
only when it is named exactly:

```toml
[dependencies]
kiro-crew = "=1.0.0-preview.1"
```

To use changes that are not released, depend on this repository instead:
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

`403 trusted_front_refused` comes from the gateway's
[trusted-front port](https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/configuration.md#trusted-front),
which did not accept the credential; it may have expired. Get a new credential
and call once more; if the answer is the same, stop. This client sends the
credential only as `Authorization: Bearer`, so the port's verifier must read that
header. It sends no `Origin` or `Referer`, so on that port it can only read.

Approvals are answered by the machine owner with `api::decide_owner_approval`.

With the machine owner's credential, `api::create_chat_message` sends a message
to an existing dashboard chat, `crew.stream_chat` follows its turn and
`api::cancel_chat_turn` stops that turn by its `response_id`. The gateway can
stop a turn when `features.chat_cancel` is `true` in the answer of
`api::get_capabilities`.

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

## Waiting questions

A client with the machine owner's credential can show the questions that chats
wait on, and answer them. Read the whole list, with `limit` 100 and no
`chat` filter, every 20 to 30 seconds:

```rust
use std::{collections::HashMap, time::Duration};

use kiro_crew::{api, types, Crew, Error};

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

// Your UI calls this when the person chooses.
async fn answer(crew: &Crew, id: &str, answers: HashMap<String, String>) -> Result<(), Error> {
    let body = types::OwnerQuestionAnswer {
        action: types::OwnerQuestionAnswerAction::Accept,
        answers: Some(answers),
        content: None,
    };
    api::answer_owner_question(crew, id, &body, &Default::default()).await?;
    Ok(())
}

let crew = Crew::new("http://127.0.0.1:5476", owner_token)?;
loop {
    for question in waiting_questions(&crew).await? {
        show(question); // your UI; it returns at once, so the reads go on
    }
    tokio::time::sleep(Duration::from_secs(25)).await;
}
```

`answers` has one text per entry of `question.questions`, keyed by its `id`,
such as `q1`. A `form` takes `content` instead, and a `link` takes neither.
`409 question_already_resolved` means the question has already ended. If the
question in `after` ends between two pages, the next page is
`400 invalid_request`, and the loop reads again from the start.

While the client keeps reading, a question card can open with no dashboard open;
when it stops, one can still open for up to 60 seconds, and an open one waits
until it is answered or expires. `question.requested` on the event stream says
when to read sooner, but following the stream does not count as reading.

Only a read that returns the whole list at once counts, which is why the loop
asks for 100, the most one answer holds. While more than 100 questions wait, no
read counts and soon no new question card opens without a dashboard: the
agent's tool is told at once that nobody can answer. The questions already
waiting stay, and the loop still reads them page by page.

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
