---
title: Agent extension hooks for editions
summary: "Nothing built; it changes no code. Answers [#45681](https://github.com/kirodotdev/KiroCrew/issues/45681); acceptance requested from a maintainer. Verified at `701ae210`: no `PlatformContext` field sees an agent notification, request or error frame, and `_raise_acp_error` (`acp/transport_errors.py`) words every error frame from its text whatever its `data.errorType`. Proposes one `agent_extensions` slot with scoped notification hooks, requests and error hooks, and, as its own Phase 0, showing a typed error the core does not know in the agent's own words."
status: draft
author: jguoamz
created: 2026-11-30
last-audited: 2026-11-30
audited-at: 701ae210
doc-pr: null
implementation-prs: []
tracking-issues: [45681]
supersedes: []
superseded-by: []
---
# RFC: Agent extension hooks for editions

- Status: draft. Nothing built on main. Answers [#45681](https://github.com/kirodotdev/KiroCrew/issues/45681); acceptance requested from a maintainer.
- Author: jguoamz
- Created: 2026-11-30
- Related: [`docs/system-specs/modules/platform-context.md`](../system-specs/modules/platform-context.md), [`docs/system-specs/modules/acp-client.md`](../system-specs/modules/acp-client.md), [`rfc-pluggable-speech-providers.md`](rfc-pluggable-speech-providers.md)

## Summary

An agent can serve `_kiro/` extension methods that the core does not know. An edition that vendors the core read-only has no way to read such a notification, send such a request, or learn the error type of a failed request, short of patching the core. This RFC adds one extension point, `PlatformContext.agent_extensions`, with three hooks: notification hooks, scoped requests and error hooks. Each declaration names the backends it applies to and whether it applies to an agent on another machine. The default declares nothing, so the public edition behaves as it does today. The core refuses any declaration that claims a method or error type the core itself uses.

A related change in the same RFC, shippable on its own: an error frame with an explicit `data.errorType` the core does not recognise skips the core's text-based guessing (sign-in, retry, busy prompt).

## Motivation

### Current state (measured at `d5c02631`)

- The core names every `_kiro/` method it handles, across 13 modules under `src/kiro_crew` (`acp/types.py`, `kas_workflows/wire.py` with 25 workflow methods, `acp/kas_shared_model_picker.py`, the hooks and secret-storage methods, and others). A notification no branch reads ends as `skip` in each session's dispatch loop (`acp/_dispatch.py::classify_notification`). With no session registered, `_note_dropped_frame` (`acp/runtime_frame_accounting.py`) counts it as dropped, except the names in `KAS_UNREAD_SESSION_START_NOTICES` (same module), which are dropped uncounted.
- `AcpRuntime._reader_loop` parses each frame (`acp/runtime_reader_loop.py`), routes responses, answers inbound requests (host credential callback, MCP consent URL, MCP secret storage), consumes MCP sign-in completion, and then routes notifications by `sessionId`, taking out the custom agent config error and the shared model picker's state after that.
- No `PlatformContext` field sees an ACP frame, a running agent process, or an error frame.
- An error frame goes through `_raise_acp_error` (`acp/transport_errors.py`, 1,949 lines), which rewords and tags it from its text. `_RE_AUTH_STATUS` reads `HTTP 401` anywhere in the text as an expired Kiro sign-in, and the retry predicates in `llm_helpers_parts/backend_errors.py` fall back to text for a busy prompt (`is_prompt_busy`), context overflow (`is_context_overflow_error`) and a lost session (`acp_error_is_session_not_found`). These rules apply to every error type, including types the core has never seen.
- `kiro_crew.acp` imports lazily (PR #42137), so importing `acp/types.py` no longer loads the client.

### Problems

1. An edition feature that depends on an agent extension method must patch the vendored core, which conflicts with every later core pull.
2. The core's text rules misread errors from services it does not know. Measured on `d5c02631` with `backend="kas"`, code `-32000` and an `errorType` the core does not know:

   | Agent's message | What the core raises |
   |---|---|
   | `... returned an error (HTTP 403): Blocked by policy` | "Not signed in to Kiro. Sign in from Settings → Kiro account...", `sign_in_needed` |
   | `... returned an error (HTTP 401): Authentication Error, Invalid proxy server token passed.` | "A network proxy blocked the request to the model backend...", transient |
   | `... returned an error (HTTP 503): upstream connect error` | "The model backend hit a transient error (HTTP 5xx)...", transient |
   | `... returned an error (HTTP 429): Rate limit` | "The model provider is throttling requests...", transient and throttle |

   The agent had already retried the 429 and the 503 itself, so the core's retry repeats it.
3. Nothing stops an edition hook from claiming a method or error type the core depends on, such as `_kiro/workflow/cancel` or the sign-in error that drives the sign-in card.

## Goals

- An edition can read the `_kiro/` notifications it declares, from the backends it declares.
- An edition can send the `_kiro/` requests it declares, to a live agent that listed the method at `initialize`, on a backend it declares.
- An edition can claim error types it declares: the error keeps the agent's cleaned message and skips the core's retry, fallback and text rules.
- No hook can claim a name or error type the core uses, at boot or at send time.
- An edition request and its answer never reach the frame recorder, a log line or an audit record.
- The public edition behaves exactly as today.

## Non-goals

- New dashboard slots. An edition draws UI with the existing `registerTopBarWidgets` and `registerOverviewStatCards` and serves data through `DashboardContributor.contribute_routes`.
- Answering requests the agent sends to the client. The core keeps answering an unknown one with `-32601`.
- Changing how a failed turn reads in the transcript (its error card and Resume).
- Model choice inside one agent request. The error hook controls the core's retry and model fallback only; an agent can still switch models within a prompt.
- Processes driven only through `AcpClient` for notification hooks and requests. `AcpClient` has its own reader; the error hook covers its prompt paths.

## Design

### The extension point

```python
@dataclass(frozen=True)
class AgentScope:
    backends: frozenset[str]          # e.g. {"kas"}; never empty
    allow_remote: bool = False        # an agent that runs on another machine

@dataclass(frozen=True)
class NotificationHook:
    scope: AgentScope
    handler: Callable[["AgentConnection", dict[str, Any]], None]   # sync only

@dataclass(frozen=True)
class AgentErrorReport:
    error_type: str                   # data.errorType
    message: str                      # cleaned, as the raised error carries it
    backend: str
    remote: bool
    session_key: str                  # "" when the request belongs to no chat
    connection: "AgentConnection | None"

@dataclass(frozen=True)
class ErrorHook:
    scope: AgentScope
    handler: Callable[[AgentErrorReport], bool | None]             # sync only

class AgentExtensionProvider(Protocol):
    def notification_hooks(self) -> Mapping[str, NotificationHook]: ...  # by method
    def request_scopes(self) -> Mapping[str, AgentScope]: ...            # by method
    def error_hooks(self) -> Mapping[str, ErrorHook]: ...                # by errorType
    def connection_changed(self, connection: "AgentConnection", state: str) -> None: ...
```

`AgentExtensionProvider` lives in `platform/interfaces_runtime.py`, `DefaultAgentExtensionProvider` in `platform/defaults.py`. The field lands under `CONTRACT_VERSION` 1, like every seam added before the first release (`platform-context.md`, *Contract versioning*), and the PR adds it to that list.

`AgentConnection` is one running agent process: `backend`, `extension_methods` (what it listed at `initialize`), `remote` (it runs on another machine: today a cloud sandbox session, `AcpRuntime.is_cloud_sandbox`), `is_alive()`, and `request(method, params, *, timeout)`. A runtime with a remote workspace runs its agent here and is not `remote`; `set_remote_workspace` refuses a runtime that has spawned (`acp/runtime_remote_workspace.py`), so `remote` cannot change on a live connection. The core still reads `remote` at each use.

`kiro_crew.agent_sdk.agent_connections(method=None)` returns a fresh list of live, initialized `AcpRuntime` connections, newest first; with `method`, only those the method's scope admits and that listed it. The registry holds runtimes weakly. A caller takes a fresh handle for each request and does not keep one.

### Boot rules

`bootstrap_context` checks the composed provider through `platform/agent_extension_rules.py`, which imports nothing that loads the client, and raises `PlatformCompositionError` when:

- a method does not start with `_kiro/` or is the bare prefix;
- a method or error type is reserved (below);
- a scope names no backend, or a backend the core does not know;
- a handler is not callable, or is a coroutine function, or is an object whose `__call__` is one;
- an error type is empty.

The core reads the declarations once per provider and caches the checked result from boot. A provider whose answer stops passing the rules later is logged once and treated as declaring nothing; no reader or turn fails for it.

### Reserved names

`platform/agent_extension_names.py` holds four frozen sets as literals:

- `CORE_AGENT_METHODS`: every `_kiro/` method the core sends or acts on (requests, notifications, and the requests it answers).
- `CORE_OBSERVABLE_NOTIFICATIONS`: notifications the core reads that a hook may also observe, today `_kiro/governance/state` and `_kiro/sandbox/status` (the core reads `policyState` and `status` from a frame with a session id, `kas_registry_loopback.note_sandbox_frame`). A hook on one of these only observes: the frame is routed and the core reads it exactly as without the hook.
- `CORE_UNREAD_NOTIFICATIONS`: names the core drops uncounted and reads nowhere else: `KAS_UNREAD_SESSION_START_NOTICES` minus `_kiro/governance/state` and `_kiro/sandbox/status`. These are not reserved.
- `CORE_ERROR_TYPES`: the error types the core acts on, for sign-in, usage limits, model availability and machine-token refusal.

A test scans every `"_kiro/..."` literal and every `errorType` comparison under `src/kiro_crew` (tests excluded) and fails when one is in none of the sets or in more than one, so a new core name cannot be missed. A request may not name a method in `CORE_AGENT_METHODS` or `CORE_OBSERVABLE_NOTIFICATIONS`; `request()` checks both again before it writes, as the last guard.

### Notification hooks

- `_reader_loop` calls `dispatch_notification` for every frame with a method and no id right after parsing (`JsonRpcMessage.from_dict` in `_reader_loop`), before any branch routes, answers or consumes it. A reserved name never reaches a hook, so no core branch loses a frame to one.
- It runs only when the runtime's backend and `remote` fit the hook's scope. That check runs before `initialize` answers too: backend and `remote` are known at spawn.
- A frame whose line is over 256 KiB is not handed to a hook. The deep copy of `params` and the call sit in one guard. An exception from either is logged once per method and exception type, without `params`. A `CancelledError` the handler raises is caught and logged the same way; a cancellation of the reader's own task still stops the reader.
- The handler runs on the reader's task, on the runtime's event loop and thread. It must not block, and it hands state to other threads itself.
- Once a hook has run without raising on a frame with no `sessionId` and a name in no core set, the frame is neither routed to session queues nor counted as dropped. A frame that names a session, and every frame of a name in `CORE_OBSERVABLE_NOTIFICATIONS`, is routed as before.

### Connection lifecycle

`connection_changed(connection, "ready")` runs after `initialize` answers, and `connection_changed(connection, "closed")` runs from `_mark_dead`, both under the same guard as a notification hook. An edition uses them to learn when to expect state from an agent and when to forget it. The core has no generic status read; an agent that pushes state at `initialize` makes `ready` the point to expect it.

### Scoped requests

`AgentConnection.request(method, params, *, timeout)` writes a frame only when all of these hold, and otherwise raises `AgentRequestError` and writes nothing:

1. the method is not in `CORE_AGENT_METHODS`;
2. the edition declared it in `request_scopes()`;
3. the connection's backend is in the scope, and the connection is not `remote` unless the scope allows it, read at call time;
4. the agent listed the method at `initialize`;
5. the process is alive.

`request()` runs `_send_and_await(..., translate=False, record=False)` on the runtime's own event loop: directly when the caller is on that loop, through `asyncio.run_coroutine_threadsafe` otherwise. `record=False` adds the request id to `_unrecorded_answers`, which holds at most 1,024 ids and drops the oldest first. The reader matches a reply by the same test and id coercion its response routing uses, and skips the recorder for it; the id is forgotten when the reply arrives and when the request is abandoned. A reply that arrives after its request timed out is dropped without a log line. For such an id the reader also skips the generic RPC formatter and any log line, and fails the future with the bare frame.

`AgentRequestError` carries `code` (the agent's JSON-RPC code, or `None` when the core refused the request or no answer came), `error_type` (kept only when it matches `^[A-Za-z][A-Za-z0-9_]{0,63}$`, else `""`) and `message`: the frame's message with every string value of the request's params removed, then cleaned as below, then cut to 300 characters. It keeps no raw frame and is raised with no cause or context.

### Error hooks

The hooks run at every site that raises an agent's error answer through the shared classifier:

| Site | Requests it covers |
|---|---|
| `acp/client_turn.py`: `send_message_stream`, `_dispatch_events`, `_read_prompt_response` | the prompt paths of a chat on its own process |
| `acp/pi_steer_turn.py::raise_model_error` | Pi steering (its synthetic error has no type, so no hook claims it) |
| `agent_sdk/kas_machine.py::raise_turn_error` | every awaited request of a session on a shared runtime, through `raise_answer_error` (`acp/session_handle_model_selection.py`): prompts, compaction, agent commands |
| `acp/client_transport.py::_wait_for_response` | awaited commands of a chat on its own process, which today raise a generic `JSON-RPC error` text |

Connection-level requests that make no model call (`session/new`, `session/load`, mode changes, through `_runtime_rpc_exception`) are not covered; an edition whose agent returns a typed error there needs another revision of this RFC.

At a covered site, `raise_agent_error(error, ...)` reads `data.errorType`. When an in-scope hook declares it, the core builds the cleaned message, calls the handler with an `AgentErrorReport`, and (`connection` is set only on a shared runtime; a chat on its own process has no `AgentConnection`):

- the handler returns `True`: the core raises `AcpEditionError` with that message, `transient=False`, `user_worded=True`, and no sign-in, throttle, model or structural tag. `raise_turn_error` passes it through before its machine-mode rewrite. The retry predicates in `llm_helpers_parts/backend_errors.py` (busy prompt, context overflow, lost session, pipe death, sign-in) return `False` for it, so no text check resets the session or retries it. So do the other callers that read an error's text: the KAS knowledge worker's sign-in check (`knowledge/llm_pool_session.py`, which passes the error text to `is_auth_failure_output`), the dashboard's busy-prompt check (`dashboard/chat_runner.py`) and the scheduled turn's dead-process check (`slack/gateway_runtime/cron_turn.py`). The kiro-cli knowledge path (`knowledge/llm_pool.py`) is not a KAS path and is unchanged.
- the handler returns `None` or `False`, or raises: the frame goes to `_raise_acp_error` unchanged. A raise is logged once.

The cleaned message is the agent's `message` through `error_frames._scrub` (exfiltration URLs, then credentials), with control characters removed, cut to 500 characters. The handler and the raised error get the same text. Because the error is `user_worded`, Slack and the side panel show it as written.

### Typed errors the core does not know

Independent of the hooks: wherever `_raise_acp_error` runs, an error frame whose `data.errorType` is not in `CORE_ERROR_TYPES` skips the core's status and phrase guessing (`_RE_AUTH_STATUS`, the 5xx retry, the busy and lost-session phrases). The core raises the agent's cleaned message, not transient and with no tag, marked with `agent_error_type` so the text checks above skip it. It is not `user_worded`: Slack and the side panel keep their generic reply for it, and only an error a hook claims shows as written. `client_transport._wait_for_response` never calls `_raise_acp_error`, so Phase 0 does not apply there; the error hook does. Untyped errors and known types keep today's handling. `CORE_ERROR_TYPES` holds every type the core source compares against and every type in the replay corpus (`test/fixtures/acp_frames/`), and a test fails on one missing.

## Migration plan

| Phase | Change | Exit criteria |
|---|---|---|
| 0 | Typed errors the core does not know skip text guessing, wherever `_raise_acp_error` runs. | Tests: an unknown type whose message contains `HTTP 401`, `HTTP 403`, "not authenticated", `HTTP 503`, "already in progress" or "session not found" raises its own text, not transient, with no sign-in tag; the same messages untyped, and each known type, behave as on main. |
| 1 | The slot, the Protocols, the default, the boot rules and the reserved names, with no hook wired. | Tests: each broken declaration fails boot; the default passes; the boot check loads no ACP client module; the name scan fails when a new `_kiro/` literal is added to core and passes on main. |
| 2 | Notification hooks and connection lifecycle. | Tests with `_kiro/example/ping`: a hook sees a frame with and without `sessionId` and before `initialize`; an out-of-scope backend and a remote runtime do not reach it; a reserved name never reaches it; a raising, cancelling or oversized case leaves the reader routing; a handled session-less frame with no chats open raises the drop count by 0; `ready` and `closed` each run once. |
| 3 | Scoped requests. | Tests: each refusal writes nothing; a request from a second thread to a reader on another loop gets its reply and its timeout; with recording on, neither the request nor its reply (success, failure, late) is saved; a test key appears in no log line and in no `str`, `repr`, `args`, `__cause__` or `__context__` of the error. |
| 4 | Error hooks at the four sites, and every caller that reads error text: the retry predicates, the KAS knowledge worker, `chat_runner` and `cron_turn`. | Tests with `ExampleError` on each site: `True` keeps the cleaned message with no tag and no retry, including messages with `HTTP 401`, `TokenInvalidError`, "already in progress", "prompt is too long", "process exited" and "session not found"; `None` takes today's path; machine mode passes the error through; the side panel and Slack show it. |
| 5 | Specs: `platform-context.md` (the field, the contract-version list) and `acp-client.md` (the hooks, the threading rule, the fallback scope). | Docs name the reserved sets, the scopes and the covered sites. |

Phase 0 ships on its own. Phases 1 to 4 each ship on their own after Phase 1; any of 2, 3 or 4 can be dropped.

## Backward compatibility

- Standalone and any edition without the field's override: the default declares nothing, so no hook runs, no request is sent, and every error takes today's path. `_send_and_await` defaults `record=True`.
- Phase 0 changes behaviour for typed errors the core does not recognise, on every backend: they show their own text and are not retried. A backend that relied on a typed error being retried by its text loses that retry; the phase's tests list the known types that keep today's handling.

## Security considerations

- Declarations come only from the composed context, built before any agent runs. Config, apps and agents cannot add one.
- A request can carry a secret into another process. The scope limits it to declared backends and, by default, to agents on this machine; the reserved set keeps it off core methods; `record=False` keeps the request and its reply out of the recorder; `AgentRequestError` keeps no raw frame.
- A notification is agent-controlled input. The core passes a deep copy and caps its size; what the edition does with its contents is the edition's responsibility.
- An error hook can make an agent's message user-facing. The core cleans it before the handler sees it. Pattern-based redaction cannot recognise an opaque secret, so an edition must rely on its agent never putting one in an error message.

## Alternatives considered

- A handler per edition feature in the core (eight backend and five UI hooks for one feature). Larger, and it names edition features in the public core.
- An edition-owned agent process beside the core's. It duplicates spawn, sandboxing, governance and lifecycle.
- An error hook that returns a decision object (wording, retry yes or no). No caller needs more than claim or pass today; `bool | None` leaves room to add one.
- Prefix-only checks on names. They let an edition claim a core method or error type.

## Open questions

None. Settled in review: `agent_connections()` returns the newest eligible connection first, and a notification over 256 KiB skips the hooks.
