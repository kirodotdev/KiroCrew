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

## Names

Each operation's function name is a verb and a noun (snake case in Python, `list_models`), set in `tools/operation_names.json`. The
verbs are `list`, `get`, `create`, `update`, `delete`, `decide` (answer a waiting request),
`revoke`, `cancel` (stop a running turn) and `resume` (`POST /v1/crew/owner/grants/{grant_id}/resume`,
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

`test/test_crew_sdk_spec.py` (backend suite) and `.github/workflows/crew-sdk.yml` fail when the
checked-in client is not what the OpenAPI gives. Never edit generated files by hand.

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

`1.0.0-preview.1` (TypeScript), `1.0.0-preview.0` (Rust) and `1.0.0a1` (Python). The first two numbers
follow the Crew API version; the third is the client's own fixes.

`@aws/kiro-crew` is released to npm by `.github/workflows/publish-crew-sdk-ts.yml`
when a maintainer pushes a `kiro-crew-ts-v<version>` tag that matches `package.json`;
install it with `npm i @aws/kiro-crew`. To use changes that are not released,
build it from `typescript/`. Each package README has a quickstart: how an app
gets a grant through local authorization, lists its Bots, streams a turn and
handles a revoked grant.

`kirocrew-client` is released to PyPI by `.github/workflows/publish-client-py.yml`
when a maintainer pushes a `kirocrew-client-v<version>` tag that matches `pyproject.toml`;
install it with `pip install kirocrew-client==1.0.0a1`. To use changes that are not
released, install it from `../kirocrew-client-py/`.

`kiro-crew` is released to crates.io by `.github/workflows/publish-crew-sdk-rs.yml`
when a maintainer pushes a `kiro-crew-rs-v<version>` tag that matches `Cargo.toml`;
Cargo picks a pre-release only when asked for it by name, so depend on it with
`kiro-crew = "=1.0.0-preview.0"`. Until that version is on crates.io, or to use
changes that are not released, depend on it with
`kiro-crew = { git = "https://github.com/kirodotdev/KiroCrew" }`.
