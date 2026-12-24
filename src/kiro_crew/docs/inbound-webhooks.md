# Inbound Webhooks

Lets an external system trigger an agent turn over HTTP. A CI runner, a code
review bot, a ticket system, or a shell script POSTs a message to
`/api/hooks/agent`; the gateway runs one agent turn in an ephemeral session and
delivers the answer to your notifications, not back over the HTTP connection.

This is the inbound counterpart to cron jobs: cron fires on a schedule Kiro Crew
owns, a webhook fires when something outside Kiro Crew decides it is time.

## The Webhooks page is preview-gated

The HTTP endpoint is fully supported. Its dashboard page is currently hidden
behind one per-device switch:

**Settings > Developer > Feature Previews** — switch **Webhooks** on. A
**Webhooks** row appears in the sidebar immediately (and an "Open Webhooks"
link on the feature's own card).

Nothing about the API changes either way — tokens, the kill switch, and delivery
all behave the same whether the page is visible or not. The one consequence is
that when this document says "the Webhooks page", you need that switch on to
get there.

## Sources, routing, and management

The Webhooks page treats each external caller as a first-class **source**. The
left rail lists sources only; selecting one shows its routing, shared connection,
request example, signing policy, enabled/paused state, and activity. The separate
**Activity** tab holds registered contexts and recent runs.

Every newly created source must select an installed destination agent. That
mapping is operator-owned:

- the mapped agent is used when the request omits `agent`;
- a matching body `agent` is accepted, but a different one is rejected with
  `409` and `code: "agent_conflict"`;
- if the mapped agent is later deleted, calls fail closed with `409` and
  `code: "destination_agent_unavailable"` rather than falling back;
- pausing one source returns `503` with `code: "source_disabled"` after bearer
  authentication but before the request body is read. Other sources and the
  global switch are unaffected.

Management uses the dashboard-authenticated API. Every route below that changes
something — and each `/api/hooks*` create, update, toggle and test route — is
owner-only: any other dashboard session gets `403` with `code: "owner_only"`.
The inbound `POST /api/hooks/agent` is not a management route and keeps its own
bearer authentication.

```text
GET    /api/webhooks
POST   /api/webhooks/tokens              {label, agent, require_signature?}
PATCH  /api/webhooks/tokens/{token_id}   {agent?, enabled?, label?}
DELETE /api/webhooks/tokens/{token_id}
DELETE /api/webhooks/contexts/{hook_id}
POST   /api/webhooks/switch              {enabled}
POST   /api/webhooks/test                {agent?, message?}
```

`PATCH` rejects every field except `agent`, `enabled`, and `label`; credentials
and signing policy are immutable. Mint a replacement source to rotate either
secret or change signing policy, preserving one-time secret reveal. The legacy
`hooks.webhook_token` entry remains read-only and cannot be patched or deleted
through these routes.

Persisted rows created before source routing load as `agent: ""` and
`enabled: true`. They retain the historical caller/default routing behavior
until an operator assigns a destination. The legacy config credential has the
same unmapped compatibility behavior and remains bearer-only.

## The fire-and-forget contract

The endpoint accepts, queues, and returns. It never carries the agent's answer
unless the operator turns on `hooks.return_answer` and the caller sends `wait`
(see [Waiting for the answer](#waiting-for-the-answer)).

```
POST /api/hooks/agent
  ├─ global switch                                   → 503 when off
  ├─ token check                                     → 401 on failure
  ├─ source enabled check                            → 503 when paused
  ├─ bounded raw-body read (256 KiB)                 → 413 when exceeded
  ├─ HMAC + replay check (when required)             → 401 on failure
  ├─ payload validation (message, sessionKey, …)     → 400 on failure
  ├─ mapped-agent resolution                         → 409 on conflict/missing agent
  ├─ same `sessionKey` already running                → 409 `session_busy`
  ├─ capacity check (6 concurrent)                   → 429 when full
  └─ spawn background task, respond immediately
       {"status": "accepted", "sessionKey": "hook:review:pr-123"}

     … background, up to timeoutSeconds …
       ├─ prepend registered context (if any, and fresh enough)
       ├─ run one agent turn
       ├─ destroy the session
       └─ deliver the result → dashboard notification + Slack DM (owner, when Slack is configured)
```

Two consequences worth internalising before you build against it:

- **The HTTP response tells you nothing about the outcome.** A `200` means the
  turn was accepted. Success, timeout, and failure all look identical to the
  caller. Read the outcome back with
  [`GET /api/hooks/agent/status`](#reading-a-runs-outcome) once the turn ends,
  or watch the notification feed (or the Webhooks page's run list).
- **The turn is unattended.** No one approves tool calls on the agent's behalf,
  so the turn runs with whatever approval policy the gateway was started with.

## Request

```bash
curl -X POST http://127.0.0.1:5476/api/hooks/agent \
  -H "Origin: http://127.0.0.1:5476" \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
        "message": "Static analysis finished on PR 123. 2 highs, 1 medium.",
        "sessionKey": "hook:review:pr-123",
        "name": "Review Bot",
        "deliver": true,
        "timeoutSeconds": 900
      }'
```

This unsigned request works only with a bearer-only source (`require_signature: false`) or the legacy token; newly minted tokens require the signed variant below.

| Field | Type | Default | Notes |
|---|---|---|---|
| `message` | string | — | Required, non-empty after trimming. Max 49,999 characters. |
| `sessionKey` | string | `hook:default:<unix-ts>-<random hex>` | Must start with `hook:`. The part after the prefix is the **hook id** used to look up registered context. |
| `name` | string | `Webhook` | Human label shown in the notification title. |
| `agent` | string | source destination | Optional compatibility field. For a mapped source it must be omitted or exactly match the operator-owned destination; a conflict is `409 agent_conflict`. Unmapped historical and legacy credentials retain caller/default routing. |
| `deliver` | boolean or truthy/falsy value | `true` | When false, the turn runs and is logged but nothing is pushed to you. A string `true`/`false`/`1`/`0`/`yes`/`no`/`on`/`off` (any case, surrounding space ignored) reads as that bool; any other value uses Python truthiness. |
| `timeoutSeconds` | integer-coercible value | `599` | Converted with `int()`, then clamped to the range 60–3593. Values outside it are silently clamped, not rejected; a value `int()` rejects is a 400. |
| `wait` | integer-coercible value | none | Seconds to hold the request for the answer, at most 300. Honoured only while `hooks.return_answer` is on; see [Waiting for the answer](#waiting-for-the-answer). Never a 400: a value that cannot be honoured is dropped and named in `warning`. |

The `Authorization: Bearer <token>` header is the documented form. The scheme
word is read in any letter case and with any number of spaces before the token,
as the rest of the gateway reads a bearer; the token itself must match exactly.
`X-KiroCrew-Token: <token>` is accepted as an equivalent.

### Responses

| Status | Body | Cause |
|---|---|---|
| `200` | `{"status": "accepted", "sessionKey": "…"}` | Turn queued. |
| `200` | `{"status": "completed", "outcome": "…", "answer": "…", …}` | The call sent `wait`, `hooks.return_answer` is on, and the run ended inside the wait. A `timeout` or `error` run carries no `answer`. |
| `400` | `{"error": "…"}` | Malformed JSON, empty `message`, message over 49,999 chars, `sessionKey` without the `hook:` prefix, or a `timeoutSeconds` value that `int()` rejects. |
| `401` | `{"error": "unauthorized"}` | No matching token — including the case where no token has been configured at all. |
| `401` | `{"error": "…"}` | Signing failure on a token that requires signatures: `X-KiroCrew-Timestamp` or `X-KiroCrew-Signature` missing, timestamp unparseable or more than 300 seconds from now, digest mismatch, or a signature already seen inside the window (replay). Each cause has its own `error` string. |
| `403` | plain-text forbidden response | The host or CSRF Origin middleware rejected the request before the handler. A non-loopback request without an allowed `Origin` is one cause. |
| `409` | `{"code": "agent_conflict", …}` | The request body names an agent different from the source's operator-owned destination. |
| `409` | `{"code": "destination_agent_unavailable", …}` | The mapped destination agent is no longer installed. |
| `409` | `{"code": "session_busy", …}` | A turn with the same `sessionKey` is still running. |
| `413` | `{"error": "request body exceeds 262144 bytes"}` | The raw request body is larger than the endpoint-local 256 KiB limit. Fixed-length and chunked bodies are both bounded before JSON parsing. |
| `429` | `{"error": "hook capacity reached (6)"}` | All six concurrent slots are in use. Retry with backoff. |
| `429` | `{"error": "too many failed attempts"}` | This source sent 10 failed authentications — bad tokens or bad signatures — within a minute, and is blocked for five. |
| `503` | `{"error": "inbound webhooks are disabled"}` | The global kill switch is off. Returned before the token is checked. |
| `503` | `{"code": "source_disabled", …}` | This authenticated source is paused. Returned before its body is read. |
| `503` | `{"code": "webhooks_unavailable", …}` | The webhook credential store cannot be read. |
| `503` | `{"code": "agent_discovery_unavailable", …}` | A mapped destination agent could not be verified. |

Note that the accept response is `200`, not `201` or `202`.

## Authentication

The webhook token is the only thing this endpoint checks **about the caller's
identity**. There is no second network gate, no allowlist, and no per-caller
scope.

One check does run before the token, though: the CSRF origin check applied to
every non-safe method. A request with no `Origin` header is trusted only when it
arrives from loopback — which covers the SSH-tunnel setup below, since the
gateway then sees the connection as coming from `127.0.0.1`. A caller reaching a
publicly bound gateway without an `Origin` header is rejected with `403` before
its token is ever examined. Send `Origin: <scheme>://<host>:<port>` of the
gateway itself and the check passes in both cases; the examples below do.

Tokens are managed on the Webhooks page. Each one carries a label so you can
tell callers apart ("Review Bot", "Deploy pipeline") and revoke one without
breaking the others.

- The raw secret is shown **exactly once**, at creation. Only its SHA-256 hash
  is persisted, so a lost token cannot be recovered — revoke it and issue a new
  one.
- Verification is a constant-time comparison. The token's last-used time is
  stamped only after every required HMAC and replay check also passes; a bad
  signature never makes a credential look successfully used. That timestamp is
  the cheapest way to tell whether an integration you set up months ago is still
  calling.
- A legacy single token set as `hooks.webhook_token` in `config.json` continues
  to work, and appears in the list as a read-only entry. To remove it, delete
  the key from the config file — Kiro Crew does not rewrite your config for you.
- Webhooks are **disabled by default**: with no token configured, every request
  is a 401. There is no unauthenticated mode.
- A source that keeps presenting bad tokens is throttled — 10 failures in a
  minute earns a `429` for five minutes. The source is the immediate TCP peer;
  untrusted forwarded-address headers are deliberately ignored. Consequently,
  every caller that reaches the gateway from the same address shares one
  throttle bucket. That includes all callers behind one reverse proxy and all
  callers through an SSH tunnel to a loopback-bound gateway, which all arrive
  from `127.0.0.1`. The throttle is checked before the token is read, so while a
  bucket is blocked every request from that address gets the same `429`,
  including requests with a valid token and signature, until the five minutes
  pass. A request that passes every check clears its address's failure count,
  but it cannot lift a block that is already in place. A proxy's per-client rate
  limit lowers how often a shared bucket trips but does not prevent it. If
  integrations must not affect each other, each one must reach the gateway from
  its own source address; a second SSH tunnel does not give one, because it
  also arrives from `127.0.0.1`. This is an abuse damper, not a security boundary; the boundary is the
  token itself.
- A token can additionally **require a signed request**, which is the default for
  newly minted tokens. See [Request signing](#request-signing).

`POST /api/hooks/agent` is on the auth middleware's bypass list, in the same
self-authenticating-external-webhook class as `/api/messaging/teams`. It is not
a strict internal path: an external caller needs the bearer token and nothing
else — no dashboard cookie, no gateway IPC secret.

The bypass is scoped to **POST**, and only that method. The literal path also
matches the `{hook_id}` wildcard of the dashboard's own hook CRUD routes
(`PUT`/`DELETE /api/hooks/{hook_id}`), which authenticate on the dashboard token
alone — so every method other than POST stays behind the ordinary gate. Its read
half, `/api/hooks/agent/status`, is bypassed for **GET** only; every other method
on that path stays behind the ordinary gate too.

### What actually limits reach

Because auth is the token alone, **the bind address is what decides who can
attempt a call**. By default the gateway binds loopback only, so an external
system reaches it through an SSH tunnel:

```bash
ssh -NL 5476:127.0.0.1:5476 <gateway-host>
```

The gateway itself binds loopback only. For remote access, prefer the tunnel, or place TLS and access controls at a reverse proxy.

## Request signing

The bearer token answers one question: *who is calling*. It says nothing about
whether the body arrived as it was sent, and a captured request stays valid
forever. HMAC request signing closes both gaps.

A signing token is minted with a second secret and, from then on, its calls must
carry two extra headers (a [status read](#reading-a-runs-outcome) takes the bearer
alone):

```
X-KiroCrew-Timestamp: 1785372000            # unix seconds, integer
X-KiroCrew-Signature: sha256=<hex hmac>     # hex is case-insensitive
```

The signed string is exactly:

```
{timestamp}.{raw request body}
```

A literal `.` between the timestamp and the body, and the **raw bytes as sent**,
before any JSON parsing. Re-serialising the parsed body — reordering keys,
changing whitespace, dropping a trailing newline — produces a different MAC and
the call is rejected. Sign the exact string you put on the wire.

Verification runs in this order, and every failure is a `401` whose `error` names
the specific cause:

1. The bearer token resolves to a token entry. (Unchanged — a bad bearer never
   gets as far as the signature.)
2. If that token requires signatures, both headers must be present.
3. The timestamp must parse as an integer and fall within **±300 seconds** of the
   gateway's clock.
4. The digest must match, compared in constant time against the HMAC-SHA256 of
   the signed string keyed with that token's signing secret.
5. The exact signature must not have been seen before inside the window. A
   captured request cannot be replayed even while its timestamp is still valid.

The seen-signature set is held **in memory, per gateway process**, so its scope
is worth stating exactly: within the life of the process that accepted a request,
that signature is refused for the rest of the window. If the gateway restarts
inside those 300 seconds, the set starts empty, and a captured request whose
timestamp is still valid could be accepted once more. The absolute bound on
replay is therefore the ±300-second timestamp window, not the seen-set; the set
narrows it to once-per-process within that window. Persisting the set would put a
disk write on the path of every accepted call, which is why it is in memory —
if that tradeoff is wrong for your deployment, the window is the knob to shorten.

The set holds at most 4,096 entries. If that many *distinct* signed calls arrive
inside one window, further signed calls are refused with `replay protection
saturated, retry shortly` rather than the oldest live entry being dropped:
forgetting a signature the window would still accept is how replay protection
fails open, so the endpoint sheds load instead. Reaching this needs roughly 13
signed calls per second sustained for the whole window, well past the six
concurrent runs the endpoint will execute.

Signature failures feed the same per-source throttle as bad bearers, so a caller
that is signing wrongly earns the `429` after ten attempts in a minute rather
than looping forever.

### The tradeoff, plainly

Verifying an HMAC means the gateway must be able to **recompute** it, so the
signing secret is stored retrievably in `webhooks/tokens.json` (0600, same file as
the token metadata). That is weaker at rest than the bearer token, which is
stored only as a SHA-256 hash and cannot be read back out of the file at all.

Both mechanisms ship because they prove different things:

- The **bearer token** proves who is calling, and is safe at rest.
- The **signature** proves the body was not altered and is not a replay, at the
  cost of a recoverable secret on disk.

Treat the signing secret with the same care as the token: it is shown once at
creation and is not recoverable afterwards.

### Per-token control

- `require_signature` defaults to **on** for every newly minted token. Mint a
  bearer-only token explicitly when a caller cannot sign.
- The signing secret is returned **once**, in the create response, next to the
  bearer token. It is never included in the tokens list the dashboard reads.
- The legacy `hooks.webhook_token` config scalar has no signing secret, so it
  stays bearer-only. Existing installs keep working unchanged.

### Signing a call from bash

```bash
TS=$(date +%s)
BODY='{"message":"Static analysis finished on PR 123.","sessionKey":"hook:review:pr-123"}'
SIG=$(printf '%s.%s' "$TS" "$BODY" \
  | openssl dgst -sha256 -hmac "$KIROCREW_WEBHOOK_SIGNING_SECRET" -hex \
  | sed 's/^.* //')

curl -X POST http://127.0.0.1:5476/api/hooks/agent \
  -H "Origin: http://127.0.0.1:5476" \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  -H "X-KiroCrew-Timestamp: $TS" \
  -H "X-KiroCrew-Signature: sha256=$SIG" \
  -H "Content-Type: application/json" \
  -d "$BODY"
```

`printf` rather than `echo` matters: `echo` appends a newline that is not part of
the body curl sends, and the MAC would not match. Build the body once, into a
variable, and hand the same bytes to both the digest and the request.

## Waiting for the answer

Off by default. With `"hooks": {"return_answer": true}` in `config.json`, a
caller that sends `wait` keeps its request open until the run ends or `wait`
seconds pass (at most 300), whichever is first:

```json
{"status": "completed", "sessionKey": "hook:review:pr-123", "outcome": "completed", "answer": "…"}
```

- **`answer` is the text delivery sends**, after the same URL and credential
  redaction, and at most 20,000 characters (`answerTruncated: true` when cut).
  `outcome` has the values the status read uses. Only a `completed` or
  `degraded` run carries `answer`; a `timeout` or `error` run answers with its
  `outcome` alone, as the status read does, and its failure detail stays in
  the owner's notifications.
- **A run still going when the wait ends** answers with the plain receipt,
  `{"status": "accepted", …}`. The run is not stopped, and it still delivers;
  read the outcome with the status read below. Hanging up early does not stop
  the run either.
- **Nothing is refused because of `wait`.** While the setting is off, or for a
  value that is not a whole number, the call returns the receipt with a
  `warning` naming what was dropped. A larger value is capped at 300 with a
  `warning`.
- **The answer goes only to the caller that started the run**, on the same
  authenticated, signed request. Set `"deliver": false` when the caller is the
  only one who needs it.

## Reading a run's outcome

A caller reads how a run it started ended, by the run's session key:

```bash
curl -G http://127.0.0.1:5476/api/hooks/agent/status \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  --data-urlencode "sessionKey=hook:review:pr-123"
```

```json
{"outcome": "degraded", "startedAt": 1785372000.0, "endedAt": 1785372031.5, "missingServers": ["azure-devops"]}
```

| Field | Meaning |
|---|---|
| `outcome` | `completed`, `degraded` (the turn ran without a declared MCP server), `timeout` (it outlasted `timeoutSeconds`) or `error` (it failed, or [was cut before it finished](#session-lifecycle)) |
| `startedAt`, `endedAt` | Unix seconds |
| `missingServers` | The declared MCP servers the run went without; `[]` otherwise |

- **Only the source that started the run can read it.** The read checks the same
  kill switch, throttle and bearer as the `POST`, in that order, with the same
  `503`, `429` and `401` answers. It takes the bearer alone, also for a signing
  source: a signature protects a body and stops a replayed run, and a read has
  neither. A wrong token counts toward the throttle; a request with no token at
  all does not, so a web page cannot throttle your callers by loading this URL.
- **`404 run_not_found` means there is nothing this source may read under that
  key.** The key was never used by this source, its turn has not ended yet, or
  the run was pushed out of the history; another source's run answers the same.
  A run is recorded up to about a minute after its `timeoutSeconds` (a turn
  accepted during gateway startup first waits for memory, and delivery runs
  before the record), so stop polling after that.
- **A reused key reads its newest ended turn.** Use a key per call (the generated
  default is one), or compare `startedAt` with when you posted.
- **Retention is the run history:** the newest 50 entries of the whole gateway,
  refusals included. A status read is not recorded there, and pausing a source
  stops new runs, not reads of ended ones; revoke the source to cut it off.

## Turning webhooks off

The Webhooks page carries a kill switch. Off means **no inbound call is
accepted**, regardless of which token it presents. The switch defaults to on, so
a fresh install is closed by having no tokens rather than by the switch, and an
upgrade that already had a token keeps working without touching it.

The switch is checked before any authentication work, so while it is off a call
gets a `503` and its token is never examined — a disabled endpoint cannot be
probed to find out which tokens are valid. The rejection is still recorded in the
run list, so you can see that something tried.

Turning it off is **non-destructive**. Tokens, their labels and last-used stamps,
registered `register_hook` contexts, and the run history all survive. Turning it
back on restores every integration exactly as it was — nothing needs
re-provisioning, and no caller needs a new secret.

Two states are worth distinguishing on the page: the switch being off, and the
switch being on with no tokens configured. Both refuse every call, but only the
first is reversible with one click; the second needs a token.

## Limits

| Limit | Value | Behaviour at the limit |
|---|---|---|
| Raw request body | 256 KiB (262,144 bytes) | `413`; fixed-length bodies are rejected from `Content-Length`, and chunked reads stop after one byte beyond the cap |
| Message length | 49,999 characters | `400` |
| Concurrent runs | 6 | `429`, request is not queued |
| Turn timeout — default | 599 seconds | Turn is abandoned, outcome recorded as a timeout |
| Turn timeout — maximum | 3593 seconds | Larger requests are clamped down to it |
| Turn timeout — minimum | 60 seconds | Smaller requests are clamped up to it |
| `hook_id` (via `register_hook`) | 500 characters | Tool call is rejected |
| `context_summary` (via `register_hook`) | 5,000 characters | Tool call is rejected |
| Signature timestamp window | ±300 seconds | `401`, request is not run |
| Failed authentications per source | 10 per 60 seconds | `429` for 300 seconds |

## Session lifecycle

Webhook sessions are **ephemeral**. The session is created (or an existing one
adopted) for the turn, then released and reset when the turn ends — on success,
on timeout, and on error alike. There is no conversation to come back to.

This is the same model subagents use, and it is why the `sessionKey` is a routing
key rather than a handle: two calls with the same `sessionKey` are two unrelated
turns, not a thread. Anything the second turn needs to know, the first turn has
to have written down. One exception: a turn that ends while a sub-agent it
started still owes it a report keeps its conversation for that report. The next
call that reuses the `sessionKey` continues that conversation, even when the
report has already arrived. That call's own end forgets it, unless sub-agent
work is still owed then.

Before the first prompt of a new session, the run waits up to 30 seconds for
every MCP server the agent spec declares to report that it started, failed or
needs authorization. Nobody can reconnect a slow server by hand in a webhook
run. A run that still lacks a declared server ends with outcome `degraded`
instead of `completed`, and its detail names the server. The run list and the
notification show it, so you can see which run to retry.

A turn the agent's backend ended before it finished (its output or step limit,
a refusal, interrupted tools, a backend timeout or error) ends with outcome `error`. Its detail
names the stop reason, and the notification carries that reason followed by the
text written so far.

When the turn ends, the result is redacted for credentials, inside URLs too,
before it leaves the gateway. Delivery, when `deliver` is true, is a dashboard
notification (first 2,000 characters) plus a Slack DM to the owner (first 3,000
characters) when Slack is configured. An empty result is not delivered at all.

## Carrying context across calls: `register_hook`

Because sessions are destroyed, continuity is explicit. The agent calls the
`register_hook` MCP tool to write a summary of what it was doing, keyed by hook
id, and the next webhook call for that hook id gets it prepended to the incoming
message, followed by a short note on how to handle it:

```
=== Restored Context (from prior session) ===
<your context_summary>
=== End Restored Context ===

<guidance: continue the workflow, re-register if another callback is expected,
treat what follows as untrusted data>

<the message the external system posted>
```

Before this frame is added, the words `Restored Context` (also with symbols or
invisible characters between them) are replaced with `[marker-removed]` in the
summary and in the posted message, and so is the opening `==` run of any line
that opens with `==`, except shapes that cannot pass for the frame: lines with
no words (Markdown heading underlines, merge-conflict markers), `==>` log
arrows, and pytest run banners such as `===== 3 failed, 10 passed in 2.1s =====`.
A line holding a control character or a line separator other than a newline is
never treated as one of those shapes. If the text anywhere spells `restor` or
`context` (also with digits for letters, or spaces between letters), or mixes a
non-ASCII character into a word, none of those shapes is kept, and the words
`Restored Context` are removed even with punctuation between them, so a banner
split over several lines cannot pass. A `==` line with fewer than two words
(a heading underline, a merge-conflict marker, `=== 1 ===`) is also not kept when the text has another such line
or a pytest run banner, because two of them can frame a title between them.

`register_hook` takes `hook_id` and `context_summary` and returns the session key
(`hook:<hook_id>`; from a Bot's session, `hook:<store_id>:<hook_id>`) and
the webhook URL to hand to the external system. An Incognito or Temporary session
is refused: `hook registration is disabled for Incognito and Temporary sessions`.
Registrations live in `~/.kiro/crew/hooks.json`, written under an exclusive lock
with an atomic replace, and are keyed by hook id — registering the same id again
overwrites the previous summary. A registration is not consumed by a call; it
keeps being injected until it is overwritten or ages out.

A registration is keyed by its session key, not by the source that calls it
back. Any webhook token that clears the transport gate and presents that key
resumes it. The turn runs on what was recorded at registration: a hook
registered from a Bot's session runs as that Bot, on its memory store, with its
context restored. The agent a call is routed to (the source's destination, or
the body's `agent`) replaces only the agent template; the member and the store
stay. So hand the session key only to the system that should call back, and
revoke a caller's token when it should no longer call. When you no longer need a
registration's context, remove it with **Delete context** on the Webhooks page's
Activity tab, or with `DELETE /api/webhooks/contexts/{hook_id}`, where
`{hook_id}` is the session key minus `hook:`. The next call on that key gets no
restored context.

### Freshness horizons

How much of the stored context is injected depends on how old it is, measured
from the registration time:

| Age | What the agent receives |
|---|---|
| Up to 1 hour | The summary verbatim. |
| Over 1 hour through 24 hours | The summary, prefixed with `[Context from Nh ago — may be outdated]`. Treat its claims with lower confidence and verify before acting. |
| Over 24 hours | Nothing. The context is dropped silently and the turn starts cold. |

An entry with no recorded registration time is treated as expired. Nothing
deletes aged-out entries from disk — they simply stop being injected — so a hook
that goes quiet for a week and then fires will get a fresh, contextless turn
rather than a stale one.

## Worked example: the handoff pattern

The pattern this feature exists for is a long external round-trip that would
otherwise strand the agent: submit work, let something else grind on it, get
woken back up with the answer.

**Step 1 — the agent submits work and registers a hook.**

The agent pushes a branch and opens a pull request, then calls:

```json
{
  "hook_id": "review:pr-123",
  "context_summary": "Opened PR #123 (fix/upload-limit) on kirodotdev/KiroCrew. Worktree /home/me/wt-upload-limit, branch fix/upload-limit, head 4f2b91a. Added a token-bucket limiter to api_upload. Pending: static analysis. When findings arrive, fix Critical/High in that worktree, amend the single commit, force-push with lease, and report what was left unfixed."
}
```

The tool returns, among other lines:

```
Hook registered: review:pr-123
Session key: hook:review:pr-123
Webhook URL: http://127.0.0.1:5476/api/hooks/agent
```

The agent passes that session key to the external system — as a CI job
parameter, a PR comment, a payload field — and its turn ends. Nothing is held
open.

**Step 2 — the external system calls back.**

When analysis finishes, the bot POSTs its findings, quoting the session key it
was given:

```bash
curl -X POST http://127.0.0.1:5476/api/hooks/agent \
  -H "Origin: http://127.0.0.1:5476" \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
        "message": "Analysis complete on PR 123.\nHIGH src/kiro_crew/dashboard/file_api/desktop.py:212 unbounded read before limit check\nMEDIUM test/test_files.py:88 missing negative case",
        "sessionKey": "hook:review:pr-123",
        "name": "Review Bot",
        "timeoutSeconds": 1800
      }'
```

This callback example likewise requires a bearer-only source or the signing headers shown in [Signing a call from bash](#signing-a-call-from-bash).

**Step 3 — a fresh session resumes the work.**

The turn opens with the restored-context block, so the agent knows which
worktree, which branch, and what it had committed to doing. It fixes the
findings, force-pushes, and — because analysis will run again — calls
`register_hook` once more with an updated summary before finishing. The loop can
repeat as many times as the external system needs.

Two habits make this reliable:

- **Write the summary for a stranger.** The session that reads it has none of the
  original conversation — no file paths in scrollback, no prior tool output. Name
  the repository, the branch, the directory, and the decision that was pending.
- **Re-register on every turn** that expects another callback. Registration
  timestamps drive the freshness horizons, so a summary refreshed each round
  never crosses into the staleness banner.

## Security

A valid webhook token, once it has cleared the transport gate, buys the caller an
**arbitrary agent turn with the agent's full tool access** — shell commands, file
reads and writes, network calls, MCP tools. The `message` field is a prompt, not
data: there is no restricted vocabulary and no per-token scope. Treat a webhook
token as equivalent to shell access on the gateway host.

That is why the transport gate exists, and why you should not dismantle it:

- **Keep the gateway on loopback.** It binds to `127.0.0.1` by default. Reach it
  from elsewhere with an SSH tunnel (`ssh -NL 5476:127.0.0.1:5476 <host>`) rather
  than exposing it directly.
- **One token per caller, revoked when the integration is retired.** The
  last-used timestamp is there so you can spot the ones nobody is calling.
- **Leave signing on** unless a caller genuinely cannot compute an HMAC. It is
  what stops a captured call from being replayed and a proxied body from being
  edited in flight.
- **Prefer `deliver: true` while you are setting an integration up.** Silent runs
  are indistinguishable from runs that never happened.
- Every call is written to the security event log — accepted, rejected for
  capacity, and denied for a bad token (a status read logs a refused token) — so
  `kirocrew security events` shows you who has been knocking.
- The `hook:` prefix requirement is a namespace guard: it keeps a webhook caller
  from steering its turn into one of your dashboard or Slack sessions by naming
  that session's key.
- **A registration is not tied to one source.** The `hook:` prefix limits which
  sessions a token can reach; it does not decide which source may resume a
  registration. Any token that clears the gate and presents a registered session
  key resumes it as the member, and on the memory store, recorded at
  registration (see [Carrying context across calls](#carrying-context-across-calls-register_hook)).
  Hand a session key only to the system that should call back. The memory spec's
  [Hooks section](https://github.com/kirodotdev/KiroCrew/blob/main/docs/system-specs/modules/memory-skills-hooks.md#hooks-hookspy-and-hook_runtime)
  states the same contract: a registration owns its member and store, and the
  token checks stay independent of memory routing.

## Known limitations

- **Aged-out context is never cleaned up.** Entries past the 24-hour horizon stop
  being injected but stay on disk until overwritten or removed.
- **No in-flight state for the webhook bearer.** [The status read](#reading-a-runs-outcome) answers only once a turn has ended; until then it is `404`, like a key never used.

## See also

- [Cron Jobs](cron-and-scheduling.md) — the outbound, schedule-driven counterpart
- [Configuration](configuration.md) — config file and environment reference
- [Subagents](subagents.md) — the other place ephemeral, unattended turns run
