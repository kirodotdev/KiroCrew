# Crew SDK

Client code for the Crew API, generated from the OpenAPI in
[`docs/request-for-change/assets/crew-api/`](../../docs/request-for-change/assets/crew-api/).
It covers the operations the spec marks `x-crew-status: available`, which are the ones the
gateway serves today. A planned operation enters the client when the spec marks it available.

| Directory | What is in it |
|---|---|
| `spec/crew-api.openapi.json` | The available operations as one OpenAPI document. Generated |
| `typescript/` | `@aws/kiro-crew`, the TypeScript client (preview), released to npm |
| `typescript/src/generated/` | Types and one function per operation. Generated |
| `typescript/src/index.ts` | The hand-written part: address, Bearer credential, `Crew-API-Version`, typed errors, streaming |
| `rust/` | `kiro-crew`, the Rust client (preview), released to crates.io as a pre-release |
| `rust/src/generated/` | Types (cargo-typify) and one async function per operation. Generated |
| `../kirocrew-client-py/kirocrew_client/` | The Python client (preview) in the `kirocrew-client` package, released to PyPI as a pre-release, beside its App Kit client |
| `../kirocrew-client-py/kirocrew_client/_generated/` | Pydantic models and one function per operation, sync and async. Generated |
| `tools/` | `build_spec.py` (bundles the spec), the pinned generators, `gen_python_ops.py`, `rust_spec.py`, `gen_rust_ops.py`, `regenerate.sh` |

## Use

```ts
import { createCrew, listModels, unwrap } from '@aws/kiro-crew';

const crew = createCrew({ baseUrl: 'http://127.0.0.1:5476', token });
const models = unwrap(await listModels({ client: crew.client }));

for await (const event of crew.streamResponse({ model: 'agent', input: 'hello' })) {
  console.log(event.type);
}
```

```python
from kirocrew_client import Crew, api, stream_response

with Crew("http://127.0.0.1:5476", token=token) as crew:
    for model in api.list_models(crew).data:
        print(model.id)
    for event in stream_response(crew, {"model": "agent", "input": "hello"}):
        print(event.type)
```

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

`AsyncCrew` with `aio` is the asyncio form. A Python function returns the parsed model and
raises `CrewApiError` on a refusal. A Rust function returns the type or an `Error`, whose
`Error::Api` holds the `CrewApiError`.

A generated function returns `{ data, error, response }`. `unwrap` gives the data or throws a
`CrewApiError` with the status, the Crew API error code, the request id and `Retry-After`.
Streaming sends a request once and never retries it, because a second `POST /v1/responses`
runs a second turn.

To create an empty chat in the owner's dashboard, the machine owner uses `createChat`
(`create_chat` in Python and Rust). The body is optional: `model` names the agent or Bot,
`llm` the language model, and `reasoning_effort` how much it reasons (`create_chat_with` in
Rust). An app whose grant holds `chats:write` sends `bot` and `title` instead. The answer is
the chat's row, whose `id` the other chat calls take. Give each create its own
`Idempotency-Key`: a retry
then gets the same chat, within 24 hours of the first request's arrival and while the gateway has
not stopped. While Shared Crew is on it is refused (422 `capability_unavailable`).

To restart a Bot's engine, the machine owner uses `createOwnerBotRestart`
(`create_owner_bot_restart` in Python and Rust). The body is optional: `conversation: "new"`
starts an empty conversation in the same chat (`create_owner_bot_restart_with` in Rust).

To follow a dashboard chat's running turn, the machine owner uses
`crew.streamChat(chatId, { responseId, startingAfter })` in TypeScript,
`stream_chat(crew, chat_id, response_id=response_id, starting_after=cursor)` in Python,
or `astream_chat` with `AsyncCrew`, and `crew.stream_chat(chat_id, response_id, starting_after)`
in Rust. Omit the response id and cursor to start from the
running turn's first event. The helpers yield Responses events as they arrive; an idle
chat raises `CrewApiError` with status `404` and code `turn_not_running`. A stream that
ends before `response.completed`, `response.failed` or `response.incomplete` raises
`StreamClosedError` with the last response id and sequence number seen; resume with
that `response_id` and `starting_after`.

To know when to open that stream, follow the instance's events: `chat.turn.started` names
the chat in `data.chat`. This follows the next turn that starts, in any chat, and then stops:

```ts
for await (const event of crew.streamEvents()) {
  if (event.type !== 'chat.turn.started') continue;
  for await (const part of crew.streamChat(event.data.chat as string)) console.log(part.type);
  break;
}
```

```python
for event in stream_events(crew):
    if event.type == "chat.turn.started":
        for part in stream_chat(crew, event.data["chat"]):
            print(part.type)
        break
```

The samples leave these cases to the caller:

- The turn ended before the stream opened: `CrewApiError` with status `404` and code
  `turn_not_running`. The reply is in the chat's items. The code is `not_found` when the chat
  was closed.
- A newer turn of that chat is already running: the stream carries that one. To tell, compare
  `response.metadata.turn` of the `response.created` event, a string, with `data.turn` of the
  start event, a number. A regenerated turn runs again under the same number, so equal numbers
  do not prove it is the same run; `response.id` is new for each run. A message you queued
  with `createChatMessage` is in this turn when its `id` is in `response.crew.message_ids`, a
  list of every id the turn took, in order.
- The event stream ends before a turn starts, as when the gateway stops: the loop ends with no
  turn followed. Open the event stream again.
- The chat is closed while its turn streams: the reply is cut off. The stream ends with
  `response.incomplete`, or with `StreamClosedError` when the chat leaves the list before its
  turn ends. Read `GET /v1/crew/chats` again to see which chats are open.

The machine owner closes a chat with `closeChat` (`close_chat` in Python and Rust) and opens it
again with `reopenChat`. The chat keeps its id and its history. No route lists the closed chats,
so keep the id. Closing a chat that manages workers closes them too, and the
answer names them in `closed_workers`.

A cron job's scheduled run in a chat's tab sends no `chat.turn.started`, so these loops do not
see it. `streamChat` still follows such a run when it has a stream; a run without one is the
`404 turn_not_running` above.

An app that follows every chat reads the events in one task and follows each turn in its own.

To follow one chat's own events (`turn.started`, `tool.called`, `approval.requested`,
`turn.completed` and others), the machine owner names it: `crew.streamEvents({ chat, since })`
in TypeScript, `stream_events(crew, chat=chat_id, since=seq)` in Python, and
`EventsFilter { chat, since, .. }` in Rust. Resume with the last `seq` as `since`; a cursor the
server cannot continue from raises `CrewApiError` with status `410` and code
`resync_required`. All three refuse `conversation` and `chat` together before sending.

To send a dashboard chat a message, the machine owner uses `createChatMessage`
(`create_chat_message` in Python and Rust) with `{ text }`, then follows the turn its
`response_id` names. Give each message its own `Idempotency-Key`, so that a retry within 24
hours does not send it twice. When a retry answers `404 idempotency_result_gone`, the message
can still wait in the chat, where the chat's items do not show it: within the 24 hours retry
with the same key, not with a new one. After them the same key sends the message again.

A message sent while a turn runs joins that turn. With `when_busy: 'queue'` in the body it waits
for a later turn instead. `listQueuedChatMessages` shows what waits, `deleteQueuedChatMessage`
takes one message back, and `runQueuedChatMessage` runs one now, which stops the running turn.
After a restart of the gateway a waiting message is `held`: it runs once you run it.
Resume all or Continue also runs the first one, when Pause all had stopped the chat's turn and
nothing newer waits. On a Shared Crew gateway with Fair Admission on, a message
that waited normally runs by itself after the restart.

To stop the running turn, use `cancelChatTurn` (`cancel_chat_turn` in Python and Rust) with
`{ response_id }`; the chat's stream says how the turn ended.

To let a program send text to one chat or Bot, the machine owner makes an inbound webhook with
`createInboundWebhook`:

```ts
const { webhook, token } = await createInboundWebhook({
  client: crew.client,
  body: { label: "CI", target: { kind: "chat", id: chatId } },
});
```

The token is in this answer and the answer of `rotateInboundWebhook` alone, also when the request
carried an `Idempotency-Key`: a retry is `404 idempotency_result_gone`. The program needs no SDK and
no Crew API credential: `curl -H "Authorization: Bearer $TOKEN" -d "the build failed" $URL`, with
`webhook.url` as the address.

A machine owner's client that answers waiting questions reads the whole list, in one request, every 20 to 30
seconds; each language's README has the example ([TypeScript](typescript/README.md#waiting-questions),
[Python](../kirocrew-client-py/README.md#waiting-questions), [Rust](rust/README.md#waiting-questions)).

## Names

Each operation's function name is a verb and a noun (snake case in Python, `list_models`), set in `tools/operation_names.json`. The
verbs are `list`, `get`, `create`, `update`, `delete`, `decide` (answer a waiting request),
`answer` (answer a waiting question, `answer_owner_question`),
`revoke`, `rotate` (replace a secret), `cancel` (stop a running turn), `run`, `search`, `close` and `reopen` (a chat) and `resume` (`POST /v1/crew/owner/grants/{grant_id}/resume`,
which sets a paused or throttled grant's `status` back to `active`). Owner operations put `Owner` before the
noun. `build_spec.py` refuses a name outside this rule and an operation with no name.

## When the OpenAPI changes

Run the generator and commit what it writes:

```bash
packages/crew-sdk/tools/regenerate.sh          # needs Node 20+, Python 3.10+ and cargo
packages/crew-sdk/tools/regenerate.sh --check  # what CI runs: exit 1 when the checked-in code differs
```

It writes the spec and every client's generated code. On first use it installs the Python
generators pinned in `tools/requirements-gen.txt` into `tools/.venv`, and the pinned
cargo-typify into `tools/.cargo`.

The `crew-sdk-drift` job in `.github/workflows/ci.yml` runs `--check` and fails when the spec or a
checked-in client is not what the OpenAPI gives; `test/test_crew_sdk_spec.py` (backend suite) checks
the spec alone. Never edit generated files by hand.

## Test

```bash
cd packages/crew-sdk/typescript
npm ci && npm test                     # offline: against a fake fetch
CREW_BASE_URL=http://127.0.0.1:<port> CREW_OWNER_TOKEN=<token> npm run test:live
```

```bash
cd packages/kirocrew-client-py
python -m pip install -e ".[dev]" && python -m pytest     # live tests read the same two variables
```

```bash
cd packages/crew-sdk/rust
cargo test                             # offline: against a fake gateway; tests/live.rs reads the same two variables
```

The live tests call a real gateway with the owner's Bearer credential and are skipped without it.

## Version

`1.0.0-preview.3` (TypeScript), `1.0.0-preview.1` (Rust) and `1.0.0a2` (Python). The first two numbers
follow the Crew API version; the third is the client's own fixes.

`@aws/kiro-crew` is released to npm by `.github/workflows/publish-crew-sdk-ts.yml`
when a maintainer pushes a `kiro-crew-ts-v<version>` tag that matches `package.json`;
install it with `npm i @aws/kiro-crew`. To use changes that are not released,
build it from `typescript/`. Each package README has a quickstart: how an app
gets a grant through local authorization, lists its Bots, streams a turn and
handles a revoked grant.

`kirocrew-client` is released to PyPI by `.github/workflows/publish-client-py.yml`
when a maintainer pushes a `kirocrew-client-v<version>` tag that matches `pyproject.toml`;
install it with `pip install kirocrew-client==1.0.0a2`. To use changes that are not
released, install it from `../kirocrew-client-py/`.

`kiro-crew` is released to crates.io by `.github/workflows/publish-crew-sdk-rs.yml`
when a maintainer pushes a `kiro-crew-rs-v<version>` tag that matches `Cargo.toml`;
Cargo picks a pre-release only when asked for it by name, so depend on it with
`kiro-crew = "=1.0.0-preview.1"`. To use changes that are not released, depend on it with
`kiro-crew = { git = "https://github.com/kirodotdev/KiroCrew" }`.
