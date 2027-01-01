---
title: Knowledge Library extraction on an OpenAI-compatible server the owner runs, with no harness
summary: "Nothing built; it changes no code. Answers [#44580](https://github.com/kirodotdev/KiroCrew/issues/44580); acceptance requested from a maintainer. Verified at `3384beb2fe`, and again at `827b35bd22` for what `knowledge.extraction_backend` changed: every extraction chunk is a turn on an agent harness (`LLMPool._create_worker` in `knowledge/llm_pool.py` builds an `AcpWorker`, a `SessionWorker` or a `RuntimeWorker`), and no `knowledge.extraction_provider` key exists. Proposes that key: `\"openai_compatible\"` sends each chunk as one stateless request with a JSON-schema reply format to a server the owner runs, with the address in owner-written vault entries, loopback by default, `https` plus an opt-in for any other host, and no harness fallback. An implementation exists on the author's fork, with no pull request."
status: draft
author: Sergii Pogorielov
created: 2026-11-29
last-audited: 2026-11-29
audited-at: 3384beb2fe
doc-pr: 44660
implementation-prs: []
tracking-issues: [44580]
supersedes: []
superseded-by: []
---

# RFC: A direct OpenAI-compatible provider for Knowledge Library extraction

Status: draft. Nothing is on main; acceptance is requested from a maintainer.
It answers [#44580](https://github.com/kirodotdev/KiroCrew/issues/44580), which
was routed to this process. Every code reference below was read at
`3384beb2fe`; the passages about `knowledge.extraction_backend` (sections 2,
D6, 6 and 9) were read again at `827b35bd22` on 2026-12-08, after that setting
merged. An implementation of sections D1-D7 exists on the author's fork
(branch `feat/knowledge-extraction-openai-endpoint`, no pull request). The
measurements in section 2 ran on an earlier build with the same request shape,
apart from the one re-run that section names.

It lands on its own because it moves a data boundary in the sense of
CONTRIBUTING.md: document text goes to a server other than the agent harness.
On [#39087](https://github.com/kirodotdev/KiroCrew/issues/39087) a maintainer
also asked for a design sign-off before a separate extraction backend is built.

It carries out the extraction half of
[rfc-efficient-local-inference](rfc-efficient-local-inference.md) §4.3
(still `draft`) as a design that can be accepted or declined by itself, and it
replaces three details that section named: the provider value, where the
address is stored, and how a failure is recorded.

## 1. Summary

Add `knowledge.extraction_provider`. Empty (the default) keeps today's behaviour
byte for byte. The value `"openai_compatible"` makes the Knowledge Library's
extraction pool send each chunk as one stateless
`POST <base>/chat/completions` to a server the owner runs, with a JSON-schema
reply format, and run no harness for extraction. The address and an optional
key are owner-written vault entries, never `config.json`. The server is this
machine by default; any other host needs an explicit opt-in and `https`. A
failed endpoint fails the ingest job and nothing is sent anywhere else.

## 2. Motivation

### Current state

- Extraction is one prompt per chunk (`EXTRACTION_PROMPT` in
  `knowledge/extractor.py`): the chunk between nonce markers, and a request for
  one JSON object. It uses no tool, no history and no memory.
- The pool runs every chunk as a turn on an agent harness. `LLMPool._create_worker`
  (`knowledge/llm_pool.py`) builds an `AcpWorker` on the harness
  `_get_acp_backend` resolves from `agent.acp_backend`, or a `SessionWorker` on
  the background runtime for KAS (`knowledge/llm_pool_session.py`), or since
  [#49054](https://github.com/kirodotdev/KiroCrew/pull/49054) a `RuntimeWorker`
  on the pool's own KAS process (`knowledge/llm_pool_runtime.py`). The gateway
  builds the pool in `setup_knowledge_routes`
  (`dashboard/handlers/knowledge_lifecycle.py`).
- The accepted
  [rfc-knowledge-extraction-backend](rfc-knowledge-extraction-backend.md) adds
  `knowledge.extraction_backend`, which picks **which harness** extraction runs
  on. It is on main since 2026-12-06
  ([#46562](https://github.com/kirodotdev/KiroCrew/pull/46562), and #49054 for
  a `kas` pick). Every worker it selects is still a harness turn, with that
  harness's own prompt and no reply schema, so it changes which harness a
  chunk costs and not what a harness turn costs.
- Two background workloads already reach a model without a harness:
  - Memory embeddings call an Ollama server directly
    (`embeddings_ollama.py`, `memory.embedding_provider = "ollama_http"`,
    [#32446](https://github.com/kirodotdev/KiroCrew/pull/32446)): loopback by
    default, `memory.ollama_allow_remote` plus `https` for any other host,
    redirects refused, proxy environment ignored on loopback. In LTS the
    `memory.embedding_sources` scope governs it.
  - Speech-to-text through an OpenAI-compatible server
    ([#34591](https://github.com/kirodotdev/KiroCrew/issues/34591)): a
    maintainer ruled on 2026-11-11 that a built-in provider in core is fine in
    principle provided the base URL and API key live in owner-written vault
    entries. [#35040](https://github.com/kirodotdev/KiroCrew/pull/35040)
    (open) reads them from `OPENAI_STT_BASE_URL` and `OPENAI_STT_API_KEY`.

### Problems

1. **A harness is an expensive way to run a tool-less JSON task against a
   local model.** It adds its own system prompt and tool schemas to every call,
   keeps one conversation across chunks, and has no channel for a reply schema.
   On a server with a small context slot that conversation overflows and
   chunks are lost.
2. **A harness turn cannot be told to answer in a schema.** The reply is parsed
   and repaired after the fact, and its length is not bounded by the task.

### Measurement

The runs predate `knowledge.extraction_backend`. They set
`agent.acp_backend: "pi"`, which builds the `AcpWorker` a `pi` pick builds now;
they were not repeated with the pick itself. Both sides ran on 2026-11-29 on one laptop (Ryzen AI Max+ 395,
AC power) against the same Lemonade server and model
(`gemma-4-26B-A4B-it-qat`, Q4_K_XL, 8,192 tokens per slot), over the same 26
chunks from 10 markdown files, pool size 1, one side after the other. Token
counts are the server's own `usage`, read at a logging proxy.

| | Direct server | pi 1.5.2, told the real 8,192 window | pi 1.5.2, told 32,768 |
|---|---|---|---|
| Usable chunks of 26 | 26 | 7 | 15 |
| Prompt tokens per call (mean) | 1,865 | 4,175 | 5,026 |
| Seconds per usable chunk | 12.2 | 32.1 | 21.1 |
| Replies that were strict JSON | 26 | 0 | 0 |
| Entities per chunk | 8.7 | 1.1 | 5.2 |
| Extra processes per pool worker | 0 | 3 | 3 |

- The harness added about 1,440 prompt tokens to every call (its system prompt
  and four tool schemas), measured on calls with no history against the same
  chunk on the direct side.
- The pool keeps one harness session across chunks. That history passed the
  8,192-token slot after 3 to 6 chunks, and most failed chunks come from it.
- On the 7 harness calls that ran with no history, quality matched (7.9 against
  7.7 entities per chunk) and the call took about 30% longer.

A second run the same day asked what the harness costs when nothing overflows.
Same laptop and corpus, a different server and model: llama-swap over a tailnet
link, `qwen3.8-flash-next`, 262,144 tokens per slot.

| | Direct server | pi 1.5.2, told 262,144 |
|---|---|---|
| Usable chunks of 26 | 22 | 26 |
| Prompt tokens sent, whole corpus | 54,085 | 1,062,822 |
| Of which evaluated, not prefix-cached | 53,189 | 56,669 |
| Prompt tokens per extraction call (mean) | 1,802 | 26,953 |
| Completion tokens per extraction call (mean) | 1,046 | 2,033 |
| Seconds per chunk | 17.6 | 25.0 |
| Replies that were strict JSON | 22 | 0 |

- With a large slot the harness stopped failing. Its session grew by about
  2,500 tokens per call until the pool's 20-call rule recycled it, so it sent
  about 20 times the prompt tokens. The server's prefix cache absorbed 94% of
  them, so the resend cost bandwidth and slot memory, not prefill compute.
- The harness side took 42% longer per chunk, almost all of it decoding: with
  no schema and no cap it wrote about twice the completion tokens.
- The direct side lost 4 chunks, all cut off by its own fixed output cap of
  1,500 tokens (`finish_reason: length`); this model writes longer replies than
  the first. That is a defect in the measured build, and D4 sizes the cap
  differently because of it. A re-run of the direct side on the local branch,
  with the cap sized as D4 says (3,988 tokens), extracted 26 of 26 chunks at
  16.5 seconds per chunk: every reply ended normally, the longest used 1,736
  tokens and took 27 seconds, and no name came near D4's 80-character limit.
- The fixed per-call harness prefix was again about 1,630 tokens.
- On 3 of 4 fresh harness sessions this model opened with a tool call, which the
  tool gate denied before the model answered. The first model made none.
- 94% of the harness side's entity names appear verbatim in their own chunk,
  against 99% on the direct side. About half of the rest occur in an earlier
  chunk of the same session, which is consistent with carry-over from the
  shared history but does not prove it.

Read together: on a small-slot local server the harness path loses most chunks;
on a large-slot server both paths extract every chunk, and the harness path
costs more time per chunk (25.0 against 16.5 seconds), a resend the server must
cache, and replies that are never schema-bound.

Limits of these measurements: one machine, two models, one harness and one
corpus, one run each, and the second run changed the model as well as the slot
size. pi ran with its defaults apart from thinking switched off; its options
for a leaner prompt were not tried. Energy was not measured. The pool resetting
the harness session per chunk would remove the history, not the fixed prefix.

## 3. Goals

- G1. One key that turns the direct provider on, with the default meaning
  "off": today's behaviour, unchanged for every existing config.
- G2. Only the Knowledge Library's extraction pool reads it.
- G3. Document text reaches only the address the owner stored, on this machine
  unless the owner opted in to another host.
- G4. A failed or refused endpoint never falls back to a harness.
- G5. Config, which the agent can write, cannot redirect where chunks go.

## 4. Non-goals

1. A model provider for the agent, chats, background turns or Research Lab
   ([#1693](https://github.com/kirodotdev/KiroCrew/issues/1693),
   [#19746](https://github.com/kirodotdev/KiroCrew/issues/19746)).
2. Changing `knowledge.extraction_backend` or how a harness pick is read.
3. Hosted providers as a first-class feature: no provider list, no key entry
   form, no model catalogue.
4. Starting, installing or supervising the server. The owner runs it.
5. Retrying or re-extracting chunks. See open question 2.
6. A Settings control in the first phase.

## 5. Design

### D1. The keys

In `config.json`, all under `knowledge`:

| Key | Default | Meaning |
|---|---|---|
| `extraction_provider` | `""` | `""` runs the harness path; `"openai_compatible"` runs D2-D6 |
| `extraction_endpoint_model` | `""` | The model id the server knows; no default, required |
| `extraction_endpoint_timeout_secs` | 120 | Per request, clamped to 10-600 |
| `extraction_endpoint_allow_remote` | `false` | Permits a non-loopback address (D3) |

A value of `extraction_provider` that is neither of the two (a typo, a
non-string) refuses extraction; it is not read as the default. The same holds
when `config.json` cannot be read and the last applied config chose this
provider. An older build ignores all four keys.

### D2. Address and key come from the vault

Two fixed, owner-written vault entries, read through `SecretVault`
(`secrets/vault.py`): `OPENAI_EXTRACTION_BASE_URL` (required, no default host)
and `OPENAI_EXTRACTION_API_KEY` (optional, sent as `Authorization: Bearer`).
The names mirror #35040's `OPENAI_STT_*`. Nothing in `config.json` names a
host, so a config writer cannot point chunks somewhere new (G5).

### D3. Egress rules

- `localhost` or a loopback literal is allowed over `http` or `https`.
- Any other host needs `extraction_endpoint_allow_remote` and `https`.
- Redirects are refused, and the proxy environment is ignored for a loopback
  address.
- These are the rules `embeddings_ollama.py` already applies. Its helpers
  (the loopback test, the redirect refusal, the opener) move to one shared
  module that both callers import, so there is no third copy. The embedder's
  behaviour does not change.
- Every change of the allow-or-refuse decision writes one SEL row
  (`operation=knowledge.extraction_endpoint`) naming the host and model only,
  never the address, a path or a key. A decision repeated for every chunk is
  written once.

### D4. Requests

One stateless request per chunk: the system-less extraction prompt as a single
user message, `temperature: 0`, an output cap,
`chat_template_kwargs.enable_thinking: false`, and a JSON-schema
`response_format` that caps the reply (15 entities, 10 relations, 80-character
names, 120-character descriptions, a 600-character summary, a 100-character
title, closed lists for
entity types, relation types and categories). The source-summary prompt goes
through the same worker with no schema. No tool definitions and no history are
sent. A reply over 1 MB is discarded.

The output cap is sized from the schema, so that the largest reply the schema
allows fits under it at 2 characters per token, which is why every string in
the schema is bounded; the fixed 1,500 tokens of the measured build cut off 4 of
26 replies on one model (section 2). A reply the server reports as cut off
(`finish_reason: length`) is an unusable reply in the sense of D5, never a
partial extraction.

### D5. Failure

- **The endpoint as a whole is unusable:** refused by D1-D3, unreachable, timed
  out, a redirect, or HTTP 401, 403, 404, 408, 429 or 5xx. The call raises a
  subclass of `KnowledgeHarnessUnavailable`, the path a signed-out KAS already
  takes: the batch stops, the ingest job ends `failed` with a sentence naming
  the cause, and nothing is stored or hashed. A later add or Retry extracts the
  document in full.
- **One reply is unusable:** any other status, an oversized or malformed reply.
  That chunk is handled as main handles an unusable harness reply today, and
  the batch continues.
- **Never:** a harness or any other model is not tried.

### D6. Bound to the extraction pool only

`LLMPool` gains one optional constructor argument, a worker factory that
`_create_worker` asks first. The gateway's extraction pool passes it; Research
Lab's pool does not. `Worker`, `AcpWorker` and `SessionWorker` are unchanged.
On the branch this is 5 added lines in `llm_pool.py`. Main has that file at
1,995 of its 2,000-line cap, so the worker's start lives in the endpoint
module and the pool returns the worker the factory hands back.

With `extraction_provider` set, no harness runs for extraction and
`knowledge.extraction_backend` does not apply: `_create_worker` asks the
factory first and returns before the pick is read, which a test on the branch
pins. With `extraction_provider` empty, the pick works exactly as on main. The
two meet in the `LLMPool` constructor and the `setup_knowledge_routes` call,
one keyword argument each (`backend_key` on main, `worker_factory` here).

### D7. LTS

Off: an LTS build refuses the provider before any vault entry is read, so
`network.egress` is never asked. No governance scope names this provider, so
an administrator could not refuse it, and adding one is a scope-catalogue
change this RFC does not make by itself (open question 3).

### D8. The control (Phase 3)

A "Direct server" choice on Settings → Knowledge with the model field. The
address is entered under Settings → Secrets, never on that tab. Placement and
wording are settled in the Phase 3 pull request, and it must fit the
"Extraction harness" select the other RFC adds.

## 6. Migration plan

### Phase 1: one shared copy of the local-endpoint guard

Move the loopback test, the redirect refusal and the opener out of
`embeddings_ollama.py` into a shared module. No behaviour change.

Exit criteria:

- The existing Ollama embedder tests pass unchanged.
- `embeddings_ollama.py` holds no private copy of the three helpers.

### Phase 2: the provider

D1-D7 in one pull request. No UI.

Exit criteria:

- With the key absent or `""`, the pool builds the workers it builds today
  (one parametrized test over `agent.acp_backend` values), and the existing
  knowledge pool tests pass unchanged.
- With the provider set, a loopback address stored and a model named, a chunk
  is sent as one request carrying the schema and `enable_thinking: false`, and
  no harness process is started.
- A non-loopback address is refused without the opt-in, and refused over
  `http` with it. Each change of decision writes one SEL row holding no
  address.
- A stopped server costs one request timeout: the batch stops, the job ends
  `failed` with the reason, nothing is stored, and no harness is started.
- A misspelled provider value refuses extraction.
- Research Lab's pool builds the same workers for every value of the key.
- An LTS build refuses the provider without reading the vault.
- `knowledge.md`, `config.md`, `sel.md`, the settings registry and the
  user-facing configuration doc say so.

### Phase 3: the Settings control

D8. Blocked on open question 4 and on Phase 2.

Exit criteria:

- The control writes `knowledge.extraction_provider` and
  `knowledge.extraction_endpoint_model` and never shows or stores an address.
- The Knowledge settings tab already carries the Extraction Harness control
  for `knowledge.extraction_backend` (#46562). The two controls cannot both
  read as active.

## 7. Backward compatibility

The default is off, so no existing config changes behaviour. Phase 1 changes no
behaviour. Removing the provider later is a revert: an older build ignores the
keys and the vault entries.

## 8. Security considerations

Extraction sends untrusted document text to a model.

- **What leaves the process:** each chunk inside the existing nonce-delimited
  prompt, the model id, and the source-summary prompt built from chunk
  summaries. No tool definitions, history or other documents.
- **Where it goes:** only to the vault address; on this machine unless the
  owner both stored another host and set the opt-in.
- **What a config writer can do:** switch the provider back to `""`, which
  sends later documents to the harness; that is the reach it has over
  `agent.acp_backend` today. It can also set the opt-in, which matters only
  for an address the owner already stored. A direct edit of `config.json` on
  disk stays pending until the owner applies it (`config.md`).
- **What the reply can do:** it is parsed as data by the same code that parses
  a harness reply, and is size-capped. The worker mounts no tool.
- **Not logged:** the address, the key and the reply never reach a log line, a
  refusal sentence or a SEL row.

## 9. Alternatives considered

- **A harness pick only (`knowledge.extraction_backend`, on main).** It keeps the
  per-call harness prompt and has no reply schema; section 2 measures it. It
  works against a server with a large context slot and a prefix cache, and it
  stays the right answer for anyone who wants extraction on a hosted harness.
- **Make the pool reset a harness session per chunk and give harnesses a
  schema channel.** That removes the history growth but not the fixed prompt,
  and it changes the ACP turn contract for every harness.
- **Reuse `memory.ollama_url` and Ollama's `/api/chat`.** No new address to
  guard, but it ties extraction to one server family and to the embedder's
  setting, and it keeps an address in `config.json`.
- **The address in `config.json`, as `memory.ollama_url` is.** Declined for G5
  and because the #34591 ruling asks for vault entries.
- **An in-process model on the bundled llama.cpp runtime.** No server and no
  egress question, but the bundled runtime is CPU-only today and a model small
  enough for it is untested for this task.
- **An in-tree ACP server that wraps the endpoint**
  ([#11568](https://github.com/kirodotdev/KiroCrew/issues/11568)). It would
  fit the harness seam, and it would still carry a turn where a request is
  enough.

## 10. Open questions

1. Is a built-in direct provider for extraction acceptable in core on the
   #34591 terms?
2. Failure handling. This design fails the whole job when the endpoint is
   unusable. [#44606](https://github.com/kirodotdev/KiroCrew/pull/44606)
   proposes a per-chunk failure mark. Should an unusable endpoint keep failing
   the job (nothing partial is stored), or store the document with every
   unsent chunk marked once that mark exists?
3. LTS. Off until a scope exists (as written), or should Phase 2 add a scope
   in the shape of `memory.embedding_sources`, which already has an `ollama`
   member for the embedder?
4. Names and wording: `knowledge.extraction_provider`, `"openai_compatible"`,
   the two vault entry names, and "Direct server" on the Settings tab.
5. Should Phase 1 wait for #35040 so the speech provider's guard and this one
   end up in the same shared module?
