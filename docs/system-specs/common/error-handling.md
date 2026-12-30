# Error Handling

## Principles

1. Custom exceptions in `acp/transport_errors.py` (re-exported by `acp/client.py`)
   for ACP protocol/prompt errors, in `acp/session_handle_runtime_contract.py`
   (re-exported by `acp/session_handle.py`) for runtime/transport errors, and in `acp/runtime_session_setup.py` and `acp/runtime_session_create.py` (re-exported by
   `acp/runtime.py`) for runtime binding and session-start errors. Two KAS
   engine errors live beside the code that raises them: `AcpKasExtractBroken` in
   `acp/kas_extract_repair.py` and `AcpKasEngineRefused` in
   `acp/kas_engine_refusal.py`
2. Error strings at CLI boundaries (never expose tracebacks to users)
3. Graceful degradation — partial output returned on timeout

## Sage automatic posting confirmation

When automatic posting carries a driver-accepted review snapshot, the driver
restores that snapshot to the durable result after adopting delivery metadata
and before confirming the draft. A failed confirmation preserves the accepted
findings for manual retry and does not advance the posted-key ledger. A failed
restoration write returns a per-item posting failure with a redacted error; the
batch continues and generates its report from accepted snapshots. It does not
claim that the durable record is safe for retry.

## Exception Hierarchy

Two independent families. `AcpError` covers protocol and prompt-level failures;
`AcpRuntimeError` covers the process and request transport underneath it.
`AcpError.startup_process_exit` marks a child that exited on its own during startup.
The normalized error keeps `transient=False` and does not use the process exit status as a JSON-RPC code.

```
AcpError (base, acp/transport_errors.py) — carries `transient`, the retry verdict
├── AcpTimeoutError        — prompt timed out, has partial_output
├── AcpPermissionNeeded    — tool approval required
├── AcpProcessDied         — kiro-cli exited unexpectedly
│   └── AcpRegistrationRateLimited — the death's stderr shows a throttled
│                            dynamic registration (HTTP 429); transient, so the
│                            retry ladders recover it instead of surfacing a
│                            terminal generic death. Classified only while the
│                            session has produced no text and run no tool, so
│                            the verdict can never license a replay that
│                            repeats side effects. An ambiguous-delivery death
│                            (a stdin stall with the child alive) is never
│                            this subclass: it stays a non-transient
│                            AcpProcessDied with ambiguous_delivery set
├── AcpAuthRequired        — kiro-cli not authenticated; non-retryable
├── AcpSandboxInitFailed   — an OS sandbox refused to initialize; non-retryable
├── AcpDelegateLaunchFailed — the kiro-cli-chat delegate failed to launch (a stale
│                            or version-skewed install); non-retryable, and not an
│                            AcpProcessDied, so the chat shows the reinstall
│                            message instead of a respawn loop
├── AcpKasExtractBroken    — (acp/kas_extract_repair.py) kiro-cli's unpacked KAS
│                            engine (kas/<version>) is
│                            incomplete and could not be moved aside, or the fresh
│                            copy failed the same way; non-retryable, not an
│                            AcpProcessDied, and the message names the directory
│                            and the mv command
├── AcpKasEngineRefused    -- kiro-cli refused its v3 (KAS) engine on this host
│                            ("V3 is currently not supported on this system",
│                            acp/kas_engine_refusal.py); non-retryable, and the
│                            runtime that met it records KAS unservable, in memory
│                            and in the data home, so new sessions take the Kiro
│                            CLI launch
├── AcpToolGateUnroutable  — tool calls would bypass the PreToolUse gate;
│                            non-retryable, wraps acp_tool_gate.ToolGateUnroutable
├── PiGateExtensionTampered — a shipped gate extension (Pi or DeepSeek) failed its digest check
├── AcpConversationBindingMismatch — preserved thinking is bound to a different
│                            conversation prefix; non-transient, so retrying the
│                            same native conversation is forbidden and the
│                            dashboard may perform its bounded discard-and-replay
│                            recovery
├── AcpModelUnavailable    — requested model not entitled; non-retryable
└── AcpPromptBusy          — a prompt is already in flight on this session

AcpRuntimeError (base, acp/session_handle_runtime_contract.py)
├── AcpRuntimeDead            — the underlying process has died
├── AcpScopeAdmissionTimeout  — the user systemd manager did not admit the
│                                agent's scope within its bound; transient=False,
│                                because each retry adds one more transient unit
├── AcpRequestTimeout         — a request's response missed its budget
│   ├── AcpSessionStartTimeout — `session/new` timed out while a collector owns
│   │                            the possible late result (acp/runtime_session_create.py)
│   └── AcpRuntimeOverloaded  — `initialize` went unanswered while the agents
│                                slice was throttled; transient=False, because
│                                the remedy is freeing agent memory, not a retry
└── AcpWorkspaceBindingError  — descriptor-bound runtime cannot serve another cwd
    │                            (acp/runtime_session_setup.py)
    └── AcpToolSurfaceBindingError — a shared runtime cannot safely serve the
                                     requested tool surface (acp/runtime_session_setup.py)
```

`AcpToolGateUnroutable` is a distinct type rather than a transport error because
the condition is a configuration fact: a respawn re-reads the same answer and
refuses again while consuming a reconnect budget meant for transport faults. The
same argument makes `AcpAuthRequired` and `AcpModelUnavailable` distinct — each
one is invalid on its own terms, so the retry ladder must be skipped rather than
walked. `AcpRequestTimeout` subclasses its base so existing
`except AcpRuntimeError` handlers keep catching it.

**A retry DROPPED after its backoff hands back everything it counted before it.**
A spent one-shot silently disarms the next real recovery; a counted attempt
shortens the next ladder and inflates its backoff seed, both for a retry that
never reached the provider. A no-requeue exit ENDS the turn, so it owes the same
per-turn budget refresh the landed and terminal arms do -- the whole ladder, not a
decrement, because an arm that already spent attempts 1..2 would otherwise stay
permanently short. The pending "retrying..." card is corrected by APPENDING a
give-up row rather than retracted, so the affordance to continue comes back
instead of the row simply disappearing.

## Boundaries

| Boundary | Strategy |
|----------|----------|
| ACP → CLI | Catch `AcpError`, print user-friendly message, `sys.exit(1)`. A session start that the backend refuses can raise `AcpRuntimeError` instead (a KAS engine install that cannot fetch the engine, for one), which is outside the `AcpError` hierarchy, so `kirocrew chat` (`cli_chat._run_chat`) and `kirocrew eval` (which imports both from `agent_sdk.drivers.acp_vocab`) catch both and print the refusal's own text as one line, with the stack trace only in the debug log |
| Sandbox refusal → CLI and boot logs | `SandboxCeilingUnsealable` and `SandboxUnavailableError` sit outside the `AcpError` hierarchy, and each one's own text names the host's remedy. `kirocrew chat` (`cli_chat._run_chat`) and `kirocrew eval` (a scenario or `--judge` session) print that text as one line through `safe_terminal_line` and exit 1; the built-in adoption STAGE pass logs a `SandboxUnavailableError` as one warning carrying it. None of them prints a stack trace outside debug logging |
| Sandbox refusal → Telegram and Slack | A message for which the host can start no agent is answered with the fixed `host_sandbox_refusal.CHANNEL_TEXT` in place of "please try again" (`channel_text`; on Slack in both ways a turn is driven). It names no host detail and no command, only `gateway.log`, where the channel logs the refusal with its remedy. A momentary refusal keeps the retry wording |
| JSON-RPC read | Non-JSON lines silently skipped (kiro-cli debug output) |
| KAS HTTP MCP bridge (`kas_http_bridge.Bridge.send`) | A server it cannot reach, or that stops answering mid-answer, is reported on stderr and in each unanswered request's JSON-RPC error with the plain cause `asset_downloader.network_failure_cause` names (`could not be reached (connection refused)`, `stopped answering (timed out)`); on the older `sse` transport, each request still waiting when the event stream ends gets `stopped answering (its event stream closed)`; a 404 to a request other than the engine's own `initialize` that carries a session id is answered after one fresh `initialize` and one more try (on the Connection bridge, where each `tools/call` consumes one one-shot approval at the proxy, the new session is started but the call is not sent again: that call is reported as `answered HTTP 404 from the provider` and the next approved call runs on the new session), and that try's failure, if any, is reported with its own reason (`answered HTTP 404` when the new session is forgotten too); with no engine `initialize` recorded the first 404 is reported as it is; a fresh `initialize` or its `notifications/initialized` that fails or times out (each read waits at most `_REPEAT_SECS`, and an event stream that has not answered within `_REPEAT_SECS` is given up) is reported on that request with its own reason (`answered HTTP 503`, `could not be reached (...)`, `refused to start a new session`) and leaves the stale session id in place for the next request to renew; any other failure is named by its `reason`, its text or its type; on the Connection bridge (`kas_connection_bridge.ConnectionBridge._http_error_reason`) an HTTP error the proxy did not mark as its own refusal reads `answered HTTP <code> from the provider`, followed by `, which said: "<text>"` only when the body is the provider's own JSON-RPC error answering the one request sent (its `error.message`, cut to one line of at most 300 characters by `preview_text.clip_preview`, control and format characters and double quotes removed, a link with a query string left out; a body that is not JSON, nests too deep or was cut off counts as no such error), the text the same provider's error would carry in a 200 answer; any other body is never quoted |
| Config load | Invalid JSON → log warning, return defaults |
| Integer field in a dashboard JSON body | Read through `dashboard/body_numbers.body_int`, which raises `ValueError` for `1e999`/`-1e999` (infinite floats after `json.loads`) where `int()` raises `OverflowError`. The handler's own `except (TypeError, ValueError)` then gives the infinite value the same 400 or fallback any other malformed value gets there, never a 500. A site does not add `OverflowError` to its own except clause instead. A float field is different: `float()` raises `OverflowError` for a valid JSON integer of hundreds of digits, so the config PATCH's float branches catch it beside `TypeError` and `ValueError` and answer the same 400 `must be a number` (`dashboard/handlers/core_config_patch.py`) |
| Skill index (`list_skills`) | One global SKILL.md that is not UTF-8 or cannot be opened → one warning naming the file, that row dropped, every other row listed. Never a failed listing: the index feeds every chat turn and `GET /api/skills`. Rationale: [memory-skills-hooks](../modules/memory-skills-hooks.md) |
| Process spawn | Backend-specific executable resolver, including trusted-path checks where required; clear error if missing |
| Sandbox refusal → task run (`kirocrew run`, a dashboard plan) | `task_planner.decompose` lets `SandboxCeilingUnsealable` and `SandboxUnavailableError` through. A run (`run()`, a replan in `run()`, `execute_plan` or `retry_from_task`) reads it as an empty plan through `run_reporting.decompose_recording_refusal`, so `run.error`, its notices and every record built from them carry the text an empty plan always gave; the refusal's own text is stored nowhere. Only two live readers show it: `kirocrew run`'s stderr line (`run_reporting.live_error`, a context value of the task that awaited the run) and the plan route's answer to the machine owner (`PlanSandboxRefused.refusal`, through `host_sandbox_refusal.plan_error_text`); anyone else gets `Could not generate a plan. Try rephrasing.`. The stack trace is logged at DEBUG only |
| A host that does not answer (`kirocrew kas login`, the KAS engine manifest fetch, `kirocrew update` (its release feed and the manifest and wheel fetch), `kirocrew memory forget`, the policy fetch, a pinned download) | The message names what it was reaching and leads with the cause in plain words. `asset_downloader.network_failure_cause` reads it from the exception types and errno (urllib's `URLError.reason`, aiohttp's `os_error`), never their text: `connection refused`, `the host name could not be resolved`, `timed out`, `the connection was reset`, `the connection was closed`, `the host is unreachable` or `the network is unreachable` (the last four from a socket error's errno, which on Windows is the Winsock number the `errno` names hold there). Any other failure keeps the library's own text, which is then the only clue there is, and so does an aiohttp exception with no `host` (a connect timeout names its host only in its text). A site that already had its own rule keeps it: the policy fetch passes that other text through its sanitizer, `kirocrew update` shows its manifest and wheel failure redacted (`wheel_apply.shown_failure_text`), `kirocrew memory forget` answers a refused or missing dashboard socket at the credential mint with its own sentence pointing at the dashboard Memory page, and a pinned download (`download_to`) reports only the exception's type, because the text can carry a credentialed url; when that failure is not one of the causes above, it also logs one WARNING naming the label, the step (`install rename` of a verified file, such as a Windows hold outlasting the retry or a directory at the name, or `transfer`, such as a refused body read), the `errno`, `winerror` and exception type, and the redacted url, with no exception text |
| App Store install clone, pinned fetch and pull (`apps/registry_pipeline/checkout.py`) | A credential-free (catalog or `index`-tier registry) fetch of an ssh remote whose output holds ssh's own `ssh: Could not resolve hostname` line returns `git_clone_failed_strict_ssh_route` with a fixed sentence: the fetch ran in the strict sandbox, which hides `~/.ssh`, so neither `~/.ssh/config` nor the ssh-agent applied, and a host reachable only through an ssh config route is installed from the operator's own clone with `kirocrew app install <dir>`. A row from a hand-added registry that is not granted yet and not build-pinned adds one fixed sentence naming Settings > Security > Registry trust: the grant lets later installs from that registry clone with the operator's git and ssh setup and run their install scripts (`registry_pipeline/install.py` picks it through `sources._registry_grantable`; a catalog row cannot be granted). It carries no proxy hint, because ssh never reads `HTTPS_PROXY`; an owner-credentialed clone and an HTTPS remote keep the network hint. A clone the git host refused read access to (its `do not have sufficient permissions` line, on a line git or ssh printed, never a `remote:` line) returns `git_clone_failed` with the fixed sentence `Git clone failed: this account has no read access to the repository.`, from the marker behind the registry index fetch's `no_access` cause. |
| asyncio loop callback | A Windows Proactor reset repeated by its `connection_lost` close callback is warning-only; task-level connection resets and other exceptions remain ERRORs with crash breadcrumbs |

## Dashboard Error Codes

Dashboard JSON errors include a stable lower-snake `code` alongside advisory
`error` text, preserving the route's HTTP status. Redact untrusted text fields
before putting them in a transparent response dictionary. A computed status is
compliant when that dictionary carries an explicit code; an uncoded or opaque
body remains debt in `test/test_error_code_contract.py`. That guard also checks
literal code values on computed-status responses and refuses dictionary spreads
that could replace the code.

## Dashboard Error Hand-off

`ErrorNotice`'s optional **Ask the agent** action resolves the structured report,
stages its prompt in the error hand-off FIFO, then navigates to `/chat` through
the imperative navigator installed by `App`. The installed navigator carries the
same `useMayLeaveForNavigation` answer used by shell links. `sendErrorToChat`
asks that answer before it writes the FIFO or notifies a mounted chat subscriber;
a veto therefore leaves the current page, its draft, and the hand-off queue
unchanged. With no registered page guard the answer remains `true`, preserving
the existing hand-off. The root error boundary's explicit hard-navigation mode
bypasses the live React tree: it stages, then leaves through `hardNavigate`,
a full page load of `/chat` unless the window installed a hard-exit sink
(`installHardExit`).

An app pop-out window (`/popout/app/<route>`) must never load the dashboard
itself, so it installs that sink (`AppPopoutHardExit` in
`pages/AppPopoutFrame.tsx`): the sink drains the staged prompt and hands `/chat`
to the main window through the pop-out channel. The shell installs
`hardNavigate` as that window's soft navigator too, with no leave guard, since
the pop-out's own page is never left. So every Ask the agent there, soft or
hard, reaches the main window's chat and leaves the popped-out app mounted with
its state; the main window asks its own leave guard before it navigates.

The ask happens exactly once per click. A surface that already has a leave gate
in scope (the notification sheet's crash fallback, through `AskAgentButton`'s
`gate` built on `useGuardedLeave`) asks the page through that gate; the hand-off
it then runs passes `leaveGranted` to `sendErrorToChat`, which skips the
installed navigator's own ask. Both reads are the same
`useMayLeaveForNavigation` channel, and a page guard that confirms a draft away
keeps the draft dirty until the page unmounts, so a second ask was a second live
confirm — one whose "keep my draft" cancelled a hand-off the first ask had
already accepted. An ungated caller still asks through the navigator.

A notice that renders a caught request error passes
`report={reportForError(error)}`: the transport pins each failure's report to its
rejection (`attachReport`), and `findReport`'s message match is only the fallback
for a rejection nothing pinned. A proxy answers every request it gives up on with
one body, so a message match names whichever request failed last. The crew
switcher's list-failure notice and Settings' remote crews list notice both pin.

A proxy timeout (HTTP 504 or 524) whose body carries no JSON `error`/`detail`/
`message` field reads "The gateway took too long to answer (HTTP <status>)"
(`friendlyErrText`); the proxy's own text stays on `ApiError.body` and in the
report's `detail`. A gateway JSON message on such a status still wins.

A failed run is a hand-off source too, not only a failed request. An
expanded `failure` or `timeout` row in a scheduled job's history (`LogEntry`)
renders `AskAgentButton` with a report built by `utils/cronRunReport.prompt.ts`:
job name and id, run id, trigger, start time, the row's summary, and the TAIL of
the run's trace, or of its error when the trace is empty (scrubbed by
`redactSecrets` before the cut, capped at `MAX_TRACE_TAIL`), so the agent
receives the reason a run failed, which a run reports at the end. The job and
run ids let the agent read more history itself. When such a run left an error
and no output, the row shows the error in an `ErrorNotice` that carries this
report, and so does the Executions view (`ExecutionsView`).
`cancelled` and `success` rows offer nothing. The hand-off goes to the ordinary
chat with no per-job "debug agent" setting: the agent that opens is the one the
user would otherwise paste the log into, and a history row holds no draft.

## Repeated failure cards

A chat whose agent fails the same way again and again writes one red row per
attempt. The dashboard's transcript rows (`createTranscriptRenderers`: the chat
page, a split pane, the crew window) draw a run of rows that carry the same
gateway notice, token and values (`errorNoticeRunKey` in `gatewayNotice.ts`), as
ONE card on the run's first row (`website/src/pages/chat/errorRuns.ts`), so the
card keeps its place while later attempts land. It says how many times it
happened and when the newest did; expanded, it lists every attempt's time. Two
attempts are consecutive when nothing but the Resume press that re-ran the first
(its `[Continue — requested by the user]` inject, or the `[Continue — automatic]` one of a resume nobody pressed) lies between them; that press
folds into the run, and any other row ends it. The card offers Resume only when
the run's newest row is the chat's newest error, as that row would. A row whose
`kind` or `code` marks it as a card of its own (a sign-in, a usage limit, a turn
limit, a failed session start, a capability refusal) is never folded, and the
app-sdk default rows an embedded app draws are unchanged.

## Backend Error Classification

`acp/transport_errors.py` (re-exported by `acp/client.py`) rewrites raw JSON-RPC
backend errors into actionable user text (`_format_acp_error`), and
`acp/transport_errors_classification.py` (re-exported by both) decides
retry-eligibility (`_is_transient_raw_error`).
Both key off the SAME module-level `_RE_*` patterns, defined in the classification
module, so wording and retry verdict never drift. A KAS model-gateway error (a `data.errorType` in
`acp/kas_gateway_errors.KAS_GATEWAY_ERROR_TYPES`) skips both and is raised in KAS's
own words, terminal and untagged
([acp-client](../modules/acp-client.md), "KAS model-gateway errors").

When a curated branch words the message (`user_worded=True`), that wording
replaces the provider's text: a named 5xx, an HTTP 50x and a "please try again"
hint all read "transient error (HTTP 5xx)", and a dispatch failure reads the
connection card. `_raise_acp_error`
therefore keeps the frame itself on `AcpError.raw_detail` (on the early
`AcpPromptBusy` raise too) through
`raw_error_detail` (`acp/error_frames.py`): `code`, `message` and `data` rendered as one line of compact
ASCII JSON (`ensure_ascii`, so neither a newline nor a Unicode line break such as
U+2028 in provider text can forge a log line). Every string in the frame
is scrubbed by `redact_exfiltration_urls` then `redact_credentials` in its own
spelling BEFORE the escaping, because escaping puts a backslash before each
quote and a quoted `"aws_session_token": "..."` inside a provider string would
no longer match; the rendered whole is scrubbed again, which catches a
key/value pair in a structured `data`. Only then is it cut to
`RAW_ERROR_DETAIL_MAX_CHARS` (2000) with the dropped length named. The dashboard
turn logs it at WARNING as `ACP error frame in slot <key>: <frame>`, on a line of
its own beside `ACP error in slot ...`, which the session-health scanner parses
and which keeps its shape. The scanner ignores a stall signature that follows
the raw-frame label, so a frame echoing one cannot mark a slot stalled. A fallback message already carries the provider's
text, so its `raw_detail` stays empty and no second line is written. Pinned by
`test/test_acp_error_raw_frame_log.py`.

Notable terminal (non-retryable) classes:

- **Context window overflow**: the provider's exact "The context window
  overflowed" rejection becomes an ordinary `AcpError` with `transient=False`,
  `structural_terminal=True`, and `context_overflow=True`. `_raise_acp_error`
  constructs it through the common `AcpError` path and applies all three facts
  in the existing data-field-only structural tag block; an echo in the JSON-RPC
  `message` cannot classify an unrelated failure. It is terminal on the same
  native session: replaying the same startup envelope cannot make it smaller. A
  surface may replace the session or runtime only when no model text or tool side
  effect was observed; subagents use one shared-to-dedicated retry.
- **Malformed request**: a structural rejection (backend "Improperly formed
  request"). Classified TERMINAL: the identical payload cannot succeed on
  retry, so the message states the request was malformed and points at starting
  a new conversation rather than suggesting a retry. It also says `/compact`
  will not help: the engine summarizes by sending the model the same stored
  history and tool list, and falls back to a text-only summary only on a
  context-limit error, so the summary request is refused the same way (read in
  the KAS 0.66.117 engine; Kiro CLI's own compaction likewise retries only a
  context overflow). The reset affordance is PROSE,
  not a command: this formatter does not know which surface renders the string,
  and the reset command differs per surface (`/new` on Telegram and Discord, a
  new tab on the dashboard), so naming one spelling hands every other surface's
  user a command that does nothing. A command may be named here only if
  every surface UNDERSTANDS it: `/compact` qualifies because it reaches the
  backend through the prompt transport everywhere, even on Slack, which also
  offers `!compact` as its own alias. The same rule governs the sibling
  prompt-busy branch, which for the same reason names no command at all.
  The claude adapter's `API Error: 400 The request body is not valid JSON`
  (matched at the start of the JSON-RPC `message`) is the same class of
  rejection with the same remedy: `/compact` re-sends the unparsable history to
  be summarized, so the message names only a fresh session.
  `_raise_acp_error` tags both `malformed_request=True`, and the dashboard's
  `_terminal_error_meta` gives that row the `context_overflow` kind, so the chat
  card offers the same "Start a fresh session" press (`reset-conversation` with
  a text replay of the transcript) and the chat keeps its context.
- **A Stop during the old session's teardown**: the retry of a turn whose engine
  died, stalled or is being replaced (a busy session, a failed compaction, a
  rejected conversation) waits in the queue until that teardown ends, which can
  take seconds when a dead engine's commands are slow to end. `_queue_recovery`
  arms each as `ReplayFamily.ENGINE_RETRY` with the Stop counts at that moment,
  and the drain and consume seams drop it when a Stop moved one. Only a Stop
  does: a message typed meanwhile runs after the retry. Each waiting retry keeps
  its own record, since a second one can be queued before the first runs. A
  linked channel's Stop counts although the session is gone
  (`SessionManager.keep_stops_recordable`). The chat says "Auto-continue
  cancelled", unless the entry carries another family's notice, and the person's
  message stays in it to be sent again. The one attempt the retry was charged
  (`_queue_recovery`'s `charged`, a shared runtime's death included) is handed
  back whichever drain step cancels it, and no other counter moves. A sub-agent
  completion the model has not read is not armed. A backend's own notice
  ("Compacting...") does not count as reading it, so its retry sends the
  completion again and not a continuation (`turn_ledgers._work_landed`). A conductor's Pause all
  is such a Stop, so Resume all continues the stopped turn in place of its
  revoked retry (`handlers/crew_pause.py::continues_first`). Pinned by
  `test_chat_requeue_resolved_stop.py`, `test_recovery_replays.py` and
  `test_crew_pause_resume_first.py`.
- **Lost backend session**: when `acp_error_is_session_not_found` matches, the
  turn resets the session binding and queues ONE `SYNTHETIC_RECOVERY_KIND` retry
  with a reconnect notice, armed as `ReplayFamily.SESSION_NOT_FOUND`. A Stop that
  already resolved suppresses it; the drain and consume seams veto it on a later
  Stop, a queued follow-up or steer, or a rebind (with a cancel notice), refunding
  the one-shot. A second loss on the same turn ends with the give-up text. A
  lost session reaches the predicate two ways: a backend's "Session not found"
  text, or the ACP SDK's unknown-session frame (`code -32002`, `Resource not
  found`, with a `data.sessionId`) that newer claude-agent-acp releases send
  (verified on 0.107.0). `_raise_acp_error` and the dedicated client's request
  path read that frame structurally and tag the `AcpError` `session_unknown`;
  the SDK's generic `resourceNotFound` (`data.uri`) is not tagged. The
  predicate matches a second raw answer with the same fresh-process remedy: a
  frame whose `data` names `errorKind: cloud_credential_error` —
  `_raise_acp_error` reads it structurally, tags the `AcpError`
  `credential_reload`, and pins it non-transient, because the process's cached
  credentials cannot be re-loaded and a retry on THAT process only draws the
  failure again. It rides the reset-and-retry-once path unchanged, under the
  same one-retry budget and tool-activity gates, and is deliberately not
  `auth_required`: that tag offers the Kiro sign-in card, which signs in the
  wrong identity for a harness that loads its own credentials. The dashboard
  and channel surfaces word the retry for credentials
  (`CREDENTIAL_RELOAD_RETRY_NOTICE`), and when the fresh process fails too (the
  helper itself is broken: an expired SSO login, a revoked role) the give-up
  line carries the provider's own message (`credential_give_up_text`) instead
  of "start a new chat", which would fail the same way. That message is
  redacted inside `credential_give_up_text` through `redact_via_context`, the
  egress path that finds link and credential spans on the original text and
  rewrites it once (so neither pass hides a value from the other), because the
  dashboard row and the channel post that show it do not redact on their own,
  and the frame's trailing `data` repr is dropped from it. When the harness sent
  that message as reply text first (`harness_failure_text`, below), the give-up
  line quotes that text instead (`credential_give_up_detail`). The dashboard row
  carries the `credentials_reload_failed` notice token with the quoted text as
  its `detail`, so the card reads in the dashboard's language and the provider's
  words stay verbatim; the row's English stays for the log and the channels.
- **Preserved-thinking binding mismatch**: `AcpConversationBindingMismatch`
  (non-transient) means the stored native conversation carries thinking bound to
  another conversation prefix. A dashboard outer turn with no reply, thought or
  tool call yet, no attached sub-agent and no Stop, steer, queued follow-up or
  rebind discards the native resume SID once and queues ONE
  `SYNTHETIC_RECOVERY_KIND` replay of the turn, armed as
  `ReplayFamily.THINKING_BINDING`. The one-shot is the poisoned-conversation one
  shared with the image-history recovery; the ledger's drain and consume seams
  veto the replay (refunding it) exactly as they do that family's. A refused
  rebuild falls through to the terminal error.
- **Unsupported image history**: Kiro's `IMAGE_FORMAT_UNSUPPORTED` /
  `ImageValidationError` is terminal and structural. The exception also carries
  the narrower `image_format_unsupported` tag. A current attachment is left in
  place with remove-or-re-encode guidance; a dashboard turn with no new
  attachments may discard the native resume SID once and retry from Kiro Crew's
  bounded text transcript, which excludes native binary image blocks.
  "No new attachment" is read as TWO facts, because empty dashboard attachment
  lists do not prove the turn shipped no image: a channel turn (and a dashboard
  turn that types a path) carries its image as a bare path inside the message
  text, which `build_prompt_blocks` inlines as a CURRENT-turn image block. So the
  recovery additionally requires that the text the turn sent as the person's
  match none of `image_refs._PATH_RE` — the builder's own scanner on the builder's
  own haystack — and otherwise falls through to the terminal guidance rather than
  clearing a healthy conversation and re-inlining the same bytes.
  That text is the `user` segments of the prompt as `_segment_user_span` sent it,
  each judged alone (`chat_runner._sent_text_names_a_picture`). Injected text (a
  recovery whose text the runner wrote, which `_turn_build_prompt` marks injected,
  a cancelled turn's preamble, queued context) attached nothing, so a path it
  names does not stop the recovery. A command goes out as typed, and a turn that
  failed before it assembled a prompt sent none, so both are read whole.
  The queued recovery turn is gated at DISPATCH, not only at enqueue: the
  conversation discard and the pending-reset consume are awaited between the two,
  and a soft Stop in that window preserves the queue while `_stopping` snaps back
  to idle. The slot therefore records the recovery's queue id plus the slot- and
  session-scoped stop generations at enqueue, and the queue drain drops the entry
  (refunding the shared one-shot) when either counter moved, when user input
  queued behind it, or when the slot was rebound to another session — the same
  rule (`RecoveryReplays.revalidate`, `dashboard/recovery_replays.py`) the
  model-access and refusal replays
  carry, re-checked at the turn's consume seam. One requeue is exempt, decided
  at the requeue: a verbatim requeue of a sub-agent completion the model never
  consumed is a result the parent is still owed, so it is queued again as the
  completion it is (`SUBAGENT_COMPLETION_KIND`), with no recovery record, and
  runs ahead of a newer user message instead of being suppressed or cancelled
  by a soft Stop. A hard kill discards it, and runner-written text queued for
  the completion (a continuation, a retry prompt) is never exempt.
- **Oversized request**: kiro-cli's own refusal, `This message is too large to
  send, and it contains no text that can be shortened. Remove or reduce the
  attached content and try again.` It is emitted when the context overflowed
  and the pending message is irreducible (image blocks have no truncated form),
  and kiro-cli neither compacts on the way to saying so nor appends the failed
  message to the native history, so the conversation is byte-identical before
  and after the failure and the identical payload is refused identically on
  every retry. Classified TERMINAL and tagged `structural_terminal` like the
  two rejections above — a size verdict rather than a shape verdict, but
  equally deterministic, and the tag is what stops a self-prompting loop from
  re-sending the same attachment every cycle. Matched against the provider
  `data` field only, where kiro-cli's ACP server places an agent-loop error
  (`message` is the `-32603` boilerplate). The terminal verdict is stated
  explicitly in the classifier because the sentence ends in "try again", which
  a retry-hint pattern must not read as a momentary blip. No curated copy: the
  provider's sentence already names the remedy, so the unknown-shape path shows
  it verbatim, and it does not carry `image_format_unsupported` — the
  conversation-discard recovery above is for a rejected image, not for a
  request that is merely too big.
- **Usage limit** and **model not entitled**: allowance spent, or the plan lacks
  the model; also terminal, with guidance to switch model or tier. `_RE_USAGE_LIMIT`
  covers more than one vocabulary, because a Claude seat (`claude-agent-acp`) does not go
  through Bedrock and words a spent allowance in Anthropic's terms, not AWS's: the
  window-named limits (`monthly`/`daily`/`weekly`, plus the rolling `session` limit
  and its `5-hour`/`five-hour` spelling), Kiro's `overage limit` (the cap on paid
  overage; "overage" alone is not a limit), Codex's `hit your usage limit` (its
  `usageLimitExceeded` refusal, which names the allowance itself rather than a
  window; `reached your usage limit` reads the same, "approaching your usage
  limit" does not), and the named exceptions (`MonthlyLimitError`,
  `FreeTierLimitExceeded`). The window must be one of those NAMED spellings, not
  any word before "limit", so a genuine "hit your rate limit" stays a retryable
  throttle. The formatter quotes the provider's own sentence
  verbatim (`_provider_detail`), so the reset time Anthropic appends ("· resets
  5:50pm", "It resets Monday at 9am") reaches the user unparaphrased; the
  sentence's own trailing request id, in any spelling the suffix reader takes
  (`(request_id: …)`, `(Request ID: …)`), is stripped so the id is shown once. A bare
  `rate_limit_error` / HTTP 429 WITHOUT that limit wording is deliberately NOT a
  usage limit: a short-term rate limit clears on its own, so it stays a retryable
  throttle — it is the named-window wording, not the 429, that marks a spent
  allowance a retry cannot recover.
  Every Kiro plan-limit wire name Kiro Crew reads lives in one module,
  `src/kiro_crew/usage_limit_contract.py`, as the Kiro Individual Plan Limits
  client guide fixes it: the Kiro engine's limit `errorType`s, the GetUsageLimits
  `usageBreakdownList[].usageWindows` keys (`displayName`, `percentUsed` from 0 to
  100, optional `resetsAt`), the money keys, and the frozen
  `UsageWindowReading(name, percent, reset_at)` every reader gets back. A reader
  imports it and never spells a wire name itself.
  `acp/usage_limit_window.is_kiro_limit` reads a frame from the Kiro family only
  (`kiro`, `kas`, and `""`, the Kiro id), named one by one, so a Claude seat's
  "5-hour limit" is never read as Kiro's. Such a frame is a spent limit when
  `data.errorType` is a limit type (KAS sends `UsageLimitReachedError` for a quota
  refusal whose reason it knows; the service's reason for a spent window is
  `WINDOW_LIMIT_EXCEEDED`, and a KAS that does not know it sends a plain `-32603`
  with the service's sentence in `data.details`, which is a limit only when the
  text rules below match),
  when `_RE_USAGE_LIMIT` matches, or when it is one of the two Kiro sentences that
  pattern misses (an hourly limit, a "5-hour usage limit"); it is then terminal
  and takes the usage-limit wording and card, and a frame the pattern already
  matched keeps its message word for word. The 402 names no window and no reset,
  so the card names no window either: the raise path tags
  `AcpError.kiro_usage_limit` and asks for a usage refresh
  (`usage_limit_pause.request_usage_refresh`), which the dashboard's usage poll
  takes, and the refreshed reading's bars show which window is spent and when it
  resets. A cron run, a sub-agent, a TaskRunner step, a workflow agent call and a
  consolidation pass do not wait for that poll: before deciding between waiting
  and failing they await
  `usage_limit_pause.resolve_reset`, one bounded read through the dashboard's own
  refresh (`dashboard/usage_limit_refresh.py`, bound when the dashboard starts and
  gated like the usage poll: a signed-out kiro-cli is never read; callers that meet
  the limit together share one read, which follows a refresh already running), so a spent
  window's reset is known when they decide. The chat's error card awaits the same
  read, for at most `CHAT_RESOLVE_SECS` and after the partial reply is saved. Only a published reading, one that passed the account
  checks, tells the pause rule its windows, and an account change drops them and
  the hold (`usage_limit_pause.forget_account`). A window whose reset has passed reads 0% and
  not started on every surface until the next reading.

The auth family has exactly ONE transient member, **credential propagation**.
Bedrock refuses a freshly minted credential with "The security token included in
the request is invalid" — usually wrapped in `UnrecognizedClientException` and
carrying a 403 — until IAM has propagated it, and the identical credential is
accepted seconds later, so the existing backoff ladder absorbs it.
`is_credential_propagation_delay` is the single predicate, read ahead of
`_RE_AUTH` and the session-expiry branch in BOTH the classifier and the
formatter, ahead of `llm_helpers._is_transient_acp_error`'s
`accessdenied`/`unrecognizedclient` exclusion short-circuit (a
`_TRANSIENT_MARKERS` entry alone is unreachable, because the exclusion sits
above the markers), and inside `is_auth_failure_output` so `acp/runtime_liveness.py`'s
stderr latch does not convert it to the explicitly non-retryable
`AcpAuthRequired` and skip the ladder entirely. It is scoped to the "is invalid"
WORDING, never to the status: a bare 401/403, an `... is expired` token, a
combined "invalid or expired", and an invalid *bearer* token all stay terminal.
The predicate lives in `credential_errors.py`, not `acp/client.py`, so consumers
on the application side of the agent-SDK boundary share one verdict without a
fresh ACP-layer import edge.

That wording is shared with a permanently invalid access key
(`UnrecognizedClientException` or `InvalidClientTokenId` for a key that was
deleted, rotated, or mistyped), so a never-valid credential is also classified
transient. The retry budget bounds that misclassification — three retries, ~15 s
— and the formatted message closes with the terminal "refresh your AWS
credentials" guidance rather than asserting the propagation diagnosis as fact.

The engine's **model-list refusal** is checked before the connection and 5xx
families. KAS answers `session/prompt` with `-32000` "Kiro could not load the
available models. Please try again." and `data.errorType`
`ModelRegistryUnavailableError` when every fetch of the model list failed for a
reason other than a rejected or denied credential. The frame keeps no HTTP status
and none of the service's answer, and its cause may persist (a sign-in that sends
no profile ARN gets HTTP 400 `ValidationException` on every call), so it is
never worded as an HTTP 5xx: `acp/model_registry_errors.py` compares
`data.errorType` exactly (a `data` sent as JSON text is parsed first; the name in
`message` or other prose matches nothing) and words it as a model list that could
not load, with the sign-in as the fix when it repeats. Only the wording changes:
the frame's "Please try again" still gives it the retryable verdict and the
`http_5xx` classifier kind, which match the engine's own `SERVER_ERROR`, bounded by
the ladder.

The engine's **refused credential** is a sign-in error. KAS words its
`AccessDeniedError` as the fixed sentence "Access denied. Please check your
authentication. (Request ID: …)", with no 401/403 and no expiry wording, and it
names no place to sign in. `_RE_SESSION_EXPIRED` carries that exact sentence, so
the turn takes the session-expiry arm: the harness's signed-out message (the Kiro
sign-in card and, on a terminal, `kirocrew kas login` for KAS; `kiro-cli login`
for the Kiro CLI harness), terminal, tagged `sign_in_needed` (and `auth_required`
where the card is the fix), with the request id after the message. On an engine that
runs on Crew's sign-in, a prompt's answer is first checked against that sign-in, and
only a refused renewal keeps these tags (kas-auth.md, the callback). Bare
"access denied" text and a name such as `AccessDeniedError` in prose match
nothing.

Retry hints are the other wording-only signal, and they are **provider-scoped**:
`_RE_5XX_HINT` carries one alternative per backend spelling ("please try again"
for Kiro/Bedrock, "try your request again" for the claude-agent-acp seam's
generic upstream 500, whose frame has no named exception and no HTTP status, so
the hint is its only transient marker). Onboarding a backend means auditing that
alternation. The status and named-token patterns carry provider spellings too:
`_RE_5XX_STATUS` reads a status after `HTTP`, `status` (with or without Codex's
colon, as in `exceeded retry limit, last status: 502 Bad Gateway`, whose reason
phrase is no named token; the colon spelling counts only in a frame with no
standalone 4xx number other than 429) or the claude-agent-acp
seam's `API Error:` prefix, so Anthropic's overload answer (`API Error: 529
{...overloaded_error...}`) is a retryable `http_5xx`, and `_RE_5XX_NAMED`'s
`overloaded error` token covers Claude Code's summary once its own retries are
spent (`API Error: Repeated 529 Overloaded errors`). A bare `529` without a prefix
stays prose, and the adapter's `API Error: NNN Input is too long` size verdict is
checked ahead of the 5xx family, so it stays terminal. `_throttle_match` is the one
throttle test both readers and the formatter apply: a named exception or
`_RE_THROTTLE_GENERIC` ("rate limit", "throttle") anywhere, or a 429 a harness relays
in plain words (`acp/plain_throttle_errors.py`): "too many requests", "rate limits", "been /
being rate-limited", and "too many tokens" only after a 429 or before "please wait" or
"per second / minute". A plain-word 429 is no throttle in a frame the auth or
session-expiry branch claims, beside any standalone 4xx number other than 429 (a
status set off by a space or punctuation, or a stray number such as "limit: 400"), or beside a
window of a day or longer or a spent or blocked allowance ("today", "7 days", "weeks",
"months", "years",
"quota exceeded", "used all of", "suspended"): that frame keeps the class and the
wording it has without those words. The kiro-cli mid-stream envelope ("Encountered an error in the
response stream: …") is deliberately NOT a hint — matching it would make the
branch a catch-all that discards the real cause.

The **throttle** branch is retryable on every backend, but its wording is
positive-identity per `AGENTS.md` "Harness parity": only kiro-cli reaches the
model through Bedrock (`ACP_BACKEND_KIRO`, the empty-string id), so an inline
`backend == ACP_BACKEND_KIRO` check names Bedrock for it alone and "The model
provider" for every other harness — a Claude seat, Codex, goose and the rest
never touch AWS, so naming Bedrock would send their users chasing throttling that does
not exist. The verb stays "throttling" in both forms so
`llm_helpers._TRANSIENT_MARKERS` ("throttl") still classifies the formatted
message as transient; the retry verdict is unchanged, only the subject noun moves.
Kiro's **per-user request-rate limit** (HTTP 429 reason `USER_REQUEST_RATE_EXCEEDED`,
or the engine's "sending requests faster than your rate limit allows") is worded
ahead of that branch by `acp/user_rate_limit_errors.py`: the limit is per user, not
per model, so `USER_RATE_LIMIT_TEXT` says a model switch will not help and to wait,
instead of the throttle row's switch-model advice. Only the wording is its own; the
retry verdict and the throttle tag still come from the frame's throttle tokens, and
the text keeps "throttling" for the same `_TRANSIENT_MARKERS` reason.
`_raise_acp_error` also stamps `AcpError.user_rate_limit` on such a throttle, and
`AcpError.server_error` on a transient provider 5xx (`acp_error_is_server_error` reads
it, with the same text fallback as `acp_error_is_throttle`); the dashboard model
fallback reads both (`modules/model-fallback.md`). On Kiro CLI and KAS a
per-user frame also starts a minute (`USER_RATE_LIMIT_PAUSE_SECS`, the minute the text
says to wait, restarted by every later frame) in which the dashboard's automatic
chat title, title refresh, tips and welcome suggestions send nothing while the
background runtime is on Kiro CLI or KAS (`agent_sdk/user_rate_limit_pause.py`): the
automatic title takes its failed-call path, while the title refresh, tips and
suggestions stand down and keep their milestone or cache; the chat's own retry
ladders, the user's "Regenerate title" and every other background caller are
unchanged (`modules/learn-cron-dashboard.md`).

**Model-switch advice is per row.** The throttle, 5xx and two kiro-cli wrapper rows
tell the user to switch model because the failure each one matches can belong to the
selected model alone: a provider throttle (a provider's quotas and capacity are per
model, as Bedrock's are), a 5xx that keeps coming back, and kiro-cli's "failed to
generate a response" and "failed to process the request" wrappers (a capacity or
rollout blip on one model, which another model does not share). Kiro's per-user
request-rate limit (`acp/user_rate_limit_errors.py`) counts every model against one
allowance, so its row says a switch will not help. The automatic-retry throttle
notices (`TRANSIENT_THROTTLE_*_TEXT` in `dashboard/chat_utils.py`, the
`pages.chat.transientNotice.throttle_*` copy) name no one: the `throttle` tag that
picks them is set for that per-user limit as well as for a provider throttle, so the
retrying, resuming and give-up rows (`throttle_give_up`,
`TRANSIENT_THROTTLE_GIVE_UP_TEXT`) say "Requests are being throttled", which is true
of both.

**The terminal card names a throttle.** When a prompt's retries run out on a throttle
and the dashboard chat turn ends on the plain error card (`_on_acp_error_card`,
`Error: <message>`, no `kind` and no notice token), the card carries
`meta.error_kind: "throttle"` (`ERROR_KIND_META_KEY` and `THROTTLE_ERROR_KIND` in
`dashboard/chat_utils.py`). That covers a provider throttle and Kiro's per-user limit
alike, whether the ladder ran out before the first token or the one post-token continue
was spent (Kiro's per-user limit is not held to that one continue while the request limit
gate is on). The value is the transport's tag from the raw frame (`AcpError.throttle`),
never the card's prose, so a reader of the slot read (`GET /api/chat/slots/{slot}`)
can key on the field. The field is not the row's `kind`: `kind` picks the card the
dashboard draws, which merges and acts on a row with a `kind` differently
(`errorNoticeRunKey` in `gatewayNotice.ts`), so a card with a `kind` or a notice token
of its own (a sign-in, a refused model) carries no `error_kind`; its own meta says
what ended the turn. A card that ends an `agent.fallback_model` walk reads the error
it holds, the last candidate's, as a cron run's `last_error_kind` does; a refused
selected model still gives it the `model_unavailable` kind, and then no `error_kind`.
Two other cards carry none. A card written after a Stop ends a turn the person
stopped. A turn the agent started retries nothing and opens with no row of its own, so
its card would read as the end of the turn before it. The retrying, resuming and give-up rows
name a throttle by their `notice` token instead, and a ladder that a Stop, a newer
message after output or a nested turn cuts short can end on the give-up row, or on no
error row of its own, rather than the card. `test/test_terminal_throttle_error_kind.py`
pins the card cases.

An **internal error with an empty `data`** (`{"message": "Internal error", "data": {}}`,
`structured_error_data.is_unexplained_internal_error`) is what KAS sends for a failure it has
no name for, among them the EACCES that Windows gives a connection its firewall blocks. The
turn ends with a sentence that says so and asks to send the message again, not with the raw
frame. It is not retried: the frame does not say that nothing was done.

A **network-path drop** is the one transient class that waits by time rather
than by count. `AcpError.connection_failure` is set from the raw frame when the
verdict is transient and `classify_provider_error` names the frame
`PROVIDER_ERROR_CONNECTION`: connection wording (`_RE_CONNECTION`, including
the connect code `ENETUNREACH` alongside `EAI_AGAIN` and `EHOSTUNREACH`, so a
retry hint on such a frame does not read as a 5xx), a
connector dispatch failure, or KAS's `data.errorType` `ClientNetworkError`,
`NetworkUnreachableError` or `ServerConnectionResetError` (`_RE_KAS_NETWORK_ERROR` in
`acp/structured_error_data.py`), with no throttle, usage limit, auth or
session-expiry rejection, or model-availability answer outranking it. The
formatter checks the same connector patterns before the 5xx family, so a
dispatch failure shows the "Could not reach the model backend" card rather than
the generic 5xx prose; a KAS network error keeps KAS's own sentence, also where that sentence carries a
retry hint (`ServerConnectionResetError`). The verdict still travels as
a tag so the retry layer never reads it back from the message. On an
interactive dashboard turn
(`chat_runner`'s pre-stream transient branch) a connection failure keeps
re-prompting the same live session past `TRANSIENT_RETRIES` until
`CONNECTION_RECOVERY_WINDOW_SECS` (300 s) have passed since the ladder's first
retry, on the same backoff curve capped at `CONNECTION_RETRY_MAX_DELAY` (30 s),
and shows one standing "Connection unstable — retrying…" notice for the extra
attempts rather than one per attempt. Stop, a landed turn and an exhausted
window end it exactly as they end the fixed ladder. The dashboard settles that
standing notice once the window closes (`resolveGatewayNotice` in
`website/src/pages/chat/gatewayNotice.ts`): it reads "Connection restored"
when an answer follows it, and the muted past-tense "Connection interrupted"
when the give-up row or any other error comes first, so it never stays
"retrying…" above the red "please try again." row. A new user turn decides
neither: a message typed during the backoff does not end the replay, so the
notice stays pending. Another re-queued recovery row (`kind: transient_retry`,
such as a dead process's "Connection lost — retrying…") is read as recovery
still running, so the scan continues past it. Provider answers keep the
fixed count: a provider that answers with errors is not helped by a longer wait.

A restart row whose turn left no reply text and no tool row carries
`notice_args.partial: 0` (`slot_persistence/turn_marker`): there is no partial output
above it to review, so neither its text nor its card asks for that.

The red rows that report a cut turn and ask the person to resume it settle too,
once the turn has resumed: "Connection lost — please retry.", the transient
give-ups, and "This turn was interrupted when the app restarted / its chat was
closed … then resume to continue." The busy, stalled and tools-not-ready
give-ups draw the same Resume button but stay red until they have past-tense
copy of their own (#60458). When the next turn below such a row is a
Continue (`[Continue — requested by the user]` from Resume, or
`[Continue — automatic]` from the resume after a restart) and the model has started
answering it, the dashboard draws the row as a muted past-tense line with no ask ("Connection
interrupted", "Throttling cleared", "This turn was interrupted when the app
restarted."), because
there is nothing left to do (`resumedAfter` in `gatewayNotice.ts`). A run of
the same give-up that `errorRuns.ts` folds into one card is judged by what
followed its newest attempt. Any other turn first keeps the red row: a message
the person typed instead, or an answer with no Continue above it (a job's end,
a check-in), is not that turn resuming. If the Continue is cut too, its own row
below asks again. The row itself is unchanged on disk, so a channel mirror and
the model still read its text.

A dead process is read by `llm_helpers.acp_error_is_pipe_death`: the client's
own "process exited" / "not running" wording on an `AcpError` that carries no
JSON-RPC `code`. An error frame is never a death, because the process that sent
it is alive. The claude adapter answers a failed Claude Code start with
`-32603` and "Claude Code process exited with code 1"; a fresh process repeats
it, so the turn shows that error card instead of re-queuing behind
"Connection lost — retrying…" until "Session stuck".
`test_chat_runner_turn_error_arms.py` pins both. Nor is an error its raise site
ruled not transient (`transient=False`): an adapter that exits during
`initialize` ends the start with its stderr on the message, which may say "not
running" or "process exited" itself (see acp-client, the `initialize` death),
and the card shows it once. `test/test_acp_client_initialize_death.py` pins it.

### Provider failures a harness writes as text

codex-acp reports a turn's terminal provider error to a client without JetBrains
AIR's `sessionFailure` capability as an `agent_message_chunk` (the error message
plus a blank line) and then answers the prompt with `end_turn`
(`CodexEventHandler.createErrorEvent`, every release read from 1.11.0 to
2.1.2-preview.5). Crew does not declare AIR: that one declaration also switches
the adapter's tool-call, plan and permission frames to AIR shapes. Members of
`ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR` are handled in
`AcpSessionHandle._run_turn` instead:

- A text chunk with no `messageId` is adapter-authored. Model text always names
  its item. The adapter's fixed notices (`Warning: `, `Config warning: `,
  `*Context compacted`) and every chunk of a prompt the adapter parses as a slash
  command are delivered as they arrive.
- Any other such chunk is HELD, together with a steer-consumed report behind it.
  Content, a permission request or any other terminal after it releases
  everything held, in order and unchanged. A co-tenant's fanned-out frame
  (`runtime_global`) on a shared process passes through without releasing it.
- An `end_turn` right behind held chunks, each a whole chunk ending in a blank
  line, makes the turn FAIL. The chunks are never delivered as text, duplicates
  collapse to one message, and the turn raises through `_raise_acp_error` with
  the provider message (unwrapped from codex's `{"type":"error","status":N,...}`
  envelope, status kept as `(HTTP N)`). Wording, the transient verdict (a 5xx is
  transient, a 4xx is not), and the model-substitution and sign-in tags therefore
  come from the same classifier as every other harness. Withholding the steer
  report lets the caller queue that steer again.
- A JSON-RPC error that follows held chunks (codex's `usageLimitExceeded` writes
  the text and fails the prompt) is raised alone, so the failure is reported once.
- codex-acp's bare answer to a failed turn names no cause: `getTurnFailure`'s
  `{code: -32603, message: "Codex turn failed."}`, and, from 2.16.1 on an ACP v1
  client with no typed session failures, `finishPromptTurn`'s `-32603` whose
  `data` is `{message: "Codex turn failed.", codexErrorInfo}`, sent where 2.15.0
  answered `end_turn`. Behind held chunks it fails the turn exactly as that
  `end_turn` does. Alone, it raises as the text `Codex turn failed.`, with
  `(HTTP N)` when any `codexErrorInfo` variant carries an `httpStatusCode`, so a
  5xx is still transient (`codex_bare_turn_failure`).

claude-agent-acp (`ACP_BACKENDS_FAILURE_TEXT_BEFORE_ERROR`) does it the other way
round for the same client: it forwards Claude Code's synthetic API-error assistant
message as one `agent_message_chunk` under a messageId of its own, and 2 ms later
FAILS the prompt with a JSON-RPC error (0.115.0, live captures
`acp_frames/claude/credential-expired-live.jsonl` and
`credential-unloadable-live.jsonl`). A Bedrock token the provider calls expired
(Claude Code's `authentication_failed`) ends as a bare `-32000 Authentication
required` with no `data`, which the formatter reads as a sign-out of Claude Code.
claude-agent-acp 0.117.1 ends the same answer as `-32603` with
`data.errorKind: authentication_failed` and the chunk's prose, which names a "proxy
token" beside the provider's 403; that kind is tagged the same sign-in failure,
terminal, and worded "The model provider refused the agent's credentials … Details:
<the provider's prose>" by the formatter itself, so a chat on the shared runtime reads
it too (`structured_error_data.frame_names_authentication_failure`). It is read ahead of
the proxy-refusal arm; the prose without the kind is not. A cloud credential that cannot load ends as `-32603` with
`data.errorKind: cloud_credential_error`. `AcpClient.stream_events` wraps a
member's turn in `acp.failure_text_hold.hold_failure_text`:

- The first top-level text chunk of each new messageId is HELD until the next
  event of the turn, which releases it unchanged; a reply's first chunk is late by
  one frame, and a turn that ends cleanly delivers everything in order.
- When the turn's error follows a held chunk and is a credential failure
  (`_raise_acp_error` tagged it `sign_in_needed` or `credential_reload`), the
  chunk is not delivered. Its text, redacted and bounded, goes on the error as
  `harness_failure_text`, and a `sign_in_needed` error's message becomes "The
  model provider refused the agent's credentials. Refresh them, then send your
  message again. Details: <text>", because the provider, not Claude Code's own
  sign-in, refused them. The dashboard's terminal row keeps
  `kind: sign_in_required` and carries the `credentials_refused` notice token
  with the text as its `detail`; a `credential_reload` error takes the
  reset-and-retry-once path above.
- Claude Code's own sign-in prompt (text matching `run /login`, which the adapter
  itself reads as a sign-in), any other error and a turn that ends without one
  deliver the held chunk before the error, as before.
- The hold is on `AcpClient` only: a claude chat on the shared runtime (the ACP
  runtime sharing preview, off for claude by default) still shows the text as a
  reply.
- On both clients that text marks no mid-turn message read, whatever the error
  (`hold_read_receipts`, [claude-code-provider](../modules/claude-code-provider.md)
  "When a mid-turn message counts as read").

pi-acp 0.0.35 writes nothing at all of a failed model call: the run settles and
the prompt answers `end_turn` with no text, an empty reply. pi-acp 0.0.36 answers
it with a JSON-RPC error carrying pi's error text alone: an internal error
(-32603), or authentication required (-32000) when that text reads as a refused
credential. Crew's gate extension
inside pi records the failure at `turn_end` (the assistant message's
`provider`, `model` and `errorMessage`) and, when the run settles still failed
and not aborted, notifies one `kiro-crew-model-error` envelope under the launch's
gate nonce; a failure pi retried successfully reports nothing. pi runs on
`AcpClient`, so each of its read loops (`_dispatch_events`, `send_message_stream`,
`_read_prompt_response`; `acp/pi_steer_turn.model_error`) holds the envelope back
from the turn's text and, when the prompt then answers `end_turn` or the internal
error (`pi_steer_turn.raise_prompt_error`), raises through `_raise_acp_error` with
`pi's model call failed (<provider>/<model>): <error>`. The authentication-required
answer goes to `_raise_acp_error` as it came, a sign-in error. pi is not a member of
`ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR`: only the envelope is read, never the
provider's text. A prompt pi rejects before any model call is not affected by this envelope.

MiMo Code 0.1.18 writes nothing of a failed model call either (#57706): signed
out on a picked Xiaomi model, Xiaomi answers 401, MiMo Code logs it in its own
log, and the prompt gets one `usage_update` (`used` 0) and `end_turn` with a
`usage` whose every count is zero. MiMo Code runs on `AcpClient`, so
`_prompt_loop`, which every read loop goes through, fails that turn
(`acp/client_mimocode_session.raise_if_empty_turn`) when no text, thinking,
tool-call or plan frame came before the answer. The error is non-transient and
says the model call returned nothing; when the session is on a Xiaomi hosted
model and the read-back found no sign-in, it carries MiMo Code's signed-out
message and `sign_in_needed`. A turn that answered with zero usage (a refused
tool call) and an answer with no `usage` at all (the busy-session drop) end as
before.

The selected model and effort are untouched, and no recovery is added: whether
the failed turn is retried is decided downstream from the raised error, exactly
as for any other harness.

Google Antigravity (1.4.4 and 1.5.2) loads a session's MCP servers when the first
prompt builds its executor, and one that does not load ends that turn and every later
one: the prompt gets one `agent_message_chunk`, "The MCP server '<name>' failed to
initialize: <reason>. Fix the MCP server, or remove it from your configuration and
start a new session, to continue.", then `end_turn`, and no JSON-RPC error (#59282).
`AcpClient._prompt_loop` reads one frame past such a chunk
(`acp/antigravity_mcp_failure.raise_if_turn_ends_on_it`). When it is that prompt's
`end_turn`, the turn fails, non-transient, with "Google Antigravity ended the turn
because the MCP server <name> did not start (<reason>). Fix it or turn it off on the
MCP Servers page, then start a new chat." Any other next frame goes back to the
buffer and the chunk is a reply.

## Usage limit mid-turn

One rule for a usage limit that runs out while work is under way, owned by
`src/kiro_crew/usage_limit_pause.py`, always on. It applies to an error tagged
`usage_limit` whose reset is ahead and within `limit_reset.MAX_RESET_AHEAD_SECS`
(`usage_limit_pause.limit_reset_at`). The reset is the error's own "resets ..."
clause (`usage_limit_reset_at`) when it has one. A Kiro 402
(`AcpError.kiro_usage_limit`) has none, so its reset is the latest reset among the
spent windows of the newest GetUsageLimits reading (`note_usage_windows`, fed by
the refresh the raise path asks for). That reading starts the background hold
itself only within 20 minutes after a Kiro 402 (`_LIMIT_MET_SECS`); a usage bar at
100% alone stops nothing, since bonus or pack credits may still pay. For a limit
whose reset stays unknown, and for every other error (a monthly or overage limit with no
reset clause, a throttle 429, a per-user rate limit) nothing below applies and
each surface does what it did before.

1. **The turn that met it ends once.** The main chat's turn ends on its
   `usage_limit` row (one card, which names the reset); no retry. The chat's
   "continue after the reset" stays the person's opt-in
   (`dashboard/limit_continue.py`); this rule does not arm it.
2. **Crew's own sub-agents and TaskRunner steps wait.** The dependency adapter
   (`taskq/adapters/acp_provider.classify`) reads the limit as a retryable
   `quota_exhausted` signal on the one scope `provider:usage_limit`, with
   `retry_at` at the reset. A `spawn_run` run parks on that scope from the turn
   loop (`subagent_manager/usage_limit_park.py`), a row-less run included, its
   lane slot released; a TaskRunner step and a workflow agent call park through
   their own dependency waits. A workflow call waits only when the reset comes
   before its run's wall-clock ceiling ends; else it fails at once with the limit's
   own error, as the wait could only end in the run's timeout. The coordinator wakes one probe at the reset, then
   the rest by capacity, so the reset brings no burst. Its wall-clock budget
   (`agent.dependency_wait_deadline_secs`) counts from the reset for this kind,
   not from the first report (`ScopeSchedule.deadline_start`, read by the
   in-memory deadline and a parked row's `next_run_at`). A waiting row keeps no
   `deadline_at` of its own for this kind: a later report can move the shared
   reset out, and the scope's deadline bounds every waiter at once; a parked
   sub-agent's own wait timeout is only a backstop past any reset, and the scope's
   failure releases it. Time parked
   is not run time: for the whole wait, lane re-admission included, the
   `asyncio.timeout` around a sub-agent's run is suspended and then given back what
   it had left, and the reaper's `timeout_secs` becomes its old value plus the wait.
   The follow-up watcher reads `timeout_secs` on each poll, so a queued follow-up
   is not dropped mid-wait. The dependency adapter records the hold for background
   passes (`note_hold`) for every runner that parks.
   The idle-stall flag skips a sub-agent while it waits (`info._usage_limit_wait`),
   the TaskRunner watchdog skips a step for its whole dependency wait, lane
   re-admission included (`_usage_limit_waiting` on the run, a count of
   its waiting steps, since parallel steps share the run), and both measure
   idle time afresh from the wake. A woken run with no output resends its prompt;
   one with output sends the transient continuation. Each new piece of work makes at
   most one refused call before it joins the wait.
   A wait whose reset came from the usage (a Kiro 402) ends early when the account can run
   again: a reading with windows shows none spent (`note_usage_windows`, as after an
   upgrade), or usage is read for the next sign-in, the same account back included
   (`note_account`). Either one calls `DependencyCoordinator.recovered` on the scope once, so
   the staged wake above starts at the pump's next pass, within about a minute. A sign-out
   (`forget_account`) ends the hold and wakes nothing, since a run with no credentials fails
   for good; nor does a failed read, a window still spent, a reading with no windows, or a
   hold past its reset. A run that read the old reset and parks after that end does not
   bring it back: the hold and the scope both drop it. The scope is one for all harnesses,
   so a run that waits on another harness's limit can be the probe; it meets its limit
   again and waits on.
3. **Scheduled agent jobs hold.** The agent run's failure path
   (`cron_failure._cron_single_failure`, both the single-agent and the sequence
   arm) asks `usage_limit_cron_hold.hold_for_usage_limit` first. The run is not
   charged (no `consecutive_failures`, so no auto-pause and no failure backoff),
   the job's `limit_hold_until` is set to the reset and persisted, and
   `CronJob.failure_backoff_until` returns it, so `is_due`, `next_wake_secs` and
   `compute_next_run_ts` all wait for it. A success clears it. A reset
   read off the account's usage (a Kiro 402) is saved apart, as `usage_hold_until` with a
   tag of the account (`usage_hold_account`: digests of the Crew sign-in, or of kiro-cli's
   user id and e-mail), and the later of the two resets counts
   (`limit_hold_ends`). That usage hold also stops counting once the readings are for
   another account (a reading that names none proves no change), and it never outlasts the
   windows the newest reading with windows still shows spent, so it ends when none is. The
   schedule judges this on every read (`usage_limit_pause.usage_hold_ends`) and writes
   nothing. The readings live in the
   gateway process: after a restart the hold counts until a reading disproves it, and
   `cron_list` in another process still names the wait. The
   Schedule board's failure-backoff note (`backoff_delaying_next_run`) leaves the
   hold out, since it is no failure; the board's next run names the reset. The run's
   history row is `held`, not `failure` (`execution.close_run`, through
   `usage_limit_cron_hold.usage_limit_wait` / `usage_limit_held_run`), and the board row carries
   `usage_limit_held_until`, so the Schedule list shows the wait in muted text
   instead of the red Failed badge and the rail does not flag it. The run's tab gets
   one row naming the reset, in the job's own zone as its run stamp and
   schedule label are; a job that follows the host reads the host's clock. The
   bell rings once per window (two resets within a minute are one window), not
   once per job, and never for a silent job; it names the reset in the zone of the
   job it rings for. A command
   or script job and a one-shot (`at`, `delete_after_run`) are not held: a
   one-shot never runs again after a failed run, so it keeps its failure alert.
4. **Background passes wait.** Every surface that sees the limit records the
   reset (`note_hold`); while it is ahead, memory consolidation does not dispatch
   (it backs off without charging, as for a throttle), and the chat title, title
   refresh, tips and welcome suggestions send nothing
   (`agent_sdk/user_rate_limit_pause.user_rate_limit_pauses_background`). A hold whose
   reset came from the usage is kept apart (`note_hold(from_usage=True)`) and ends early
   with the waits of rule 2; a hold from an error's own reset clause does not end on a reading.
5. **Failover wins over the wait.** When the operator's `agent.acp_failover`
   chain would move a sub-agent to another backend (`runtime_hop_verdict`), the run
   hops there instead of waiting: the next backend has its own allowance. Crons,
   TaskRunner steps and the main chat have no runtime failover, so they always
   take the rule.

Not covered: sub-agents KAS runs itself (`invoke_sub_agent`, the `kas_subagents`
preview) are the engine's, not Kiro Crew's to pause. The hold, the
once-per-window notice and the newest reading's windows live in the gateway process: a restart forgets them, and
the first request after it meets the limit once more and records it again. The
hold is not split by harness: a limit on one harness holds background passes on
another until its reset.

### Usage pause at a chosen percent

The same holds can start before any limit is met, at a share the user picks, owned by
`src/kiro_crew/usage_pause_rule.py` and off by default. `agent.usage_pause_enabled` arms
it and `agent.usage_pause_percent` (1 to 100, default 90) is the share used. While it is
armed and a window of the newest GetUsageLimits reading (`usage_limit_pause.reading_windows`)
is at or past that share with its reset ahead, the pause lasts until that reset; with
several such windows, until the last of them resets (`usage_pause_rule.reached`).

- **What waits.** Background passes, through `usage_limit_pause.hold_until` (the later
  of a spent limit's hold and this pause), and every scheduled job a spent limit holds,
  through `cron_service.model.limit_hold_ends` (`usage_pause_ends`): an agent job that
  runs again, not a command or script job, not a reminder (`notify_only`), not a one-shot.
  Like rule 3's hold it is no failure: `failure_backoff_until(hold=False)` leaves it out.
  A person's chat and its terminal-run continuations, its sub-agents, TaskRunner steps
  and a manual Run now keep going. Like the spent-limit hold, it is not split by harness.
- **Judged, never stored.** The pause is computed from the config watcher's snapshot and
  the newest reading on every read. Each reading carries the observed sign-in generation;
  a later generation does not use those windows. The first identified account advances the
  generation. A proven absence of the store, API-key or vault component that owns usage
  advances it again and clears only that slot; an unrelated component's sign-out does not.
  A definitive all-empty sign-out clears every slot. A failed or unreadable component read
  does neither. Present components from a partial read merge into the accepted identity,
  and a switch advances once when a component present on both sides differs. Thus a sign-out
  or another sign-in ends the pause at the next identity read or usage read, whichever comes
  first. With no open page and no turn, that takes about 10 minutes. Turning the rule off,
  a higher share, or a reset that passes ends it on that check, with nothing to clear. A
  process with no config watcher reads the rule as off. A reading with no windows (a
  monthly credit plan) names no reset, so the rule never pauses on one, and the account
  view shows no control for it.
- **Fresh readings.** Both gateway modes start
  `dashboard/usage_limit_refresh.read_while_armed` after the agent specs are ready. It
  checks at once, then every 60 seconds, and reads once the cached reading is a refresh
  interval (`_USAGE_REFRESH_SECS`) old, behind the same gates as the 402 read. While the
  rule is armed and that first attempt has not ended, the affected background passes and
  recurring agent jobs wait. `INITIAL_READ_MAX_SECS` bounds that boot hold at 180 seconds,
  the usage client's own fetch deadline, so a failed, missing or wedged read cannot hold
  them forever. Gateway readiness, command and script jobs, reminders, one-shots and a
  manual Run now do not wait. A cron expression that matches during the boot hold runs
  once after a first attempt that finds no reached window; the timer uses one second before
  the read's starting minute as its late-tick horizon until one post-hold scan consumes it.
  A job created in that minute, or whose `last_run_ts` is in it, does not run again. The timer
  refresh runs the plan-credit alert check and drops its read if another refresh replaced
  the cache after the timer armed. Off, it reads nothing.
- **Status.** `GET /api/sessions/usage` and `POST /api/sessions/usage/refresh` carry
  `usage_pause: {enabled, percent, paused_until?, window?}` beside the reading they serve.
  The account view's Enable now writes the share and the switch through
  `PATCH /api/config/kirocrew`, then asks for that refresh, so a window already past the
  share pauses work at once and the view says so. A refresh that fails, other than the 409
  of one already running, shows as an error under the field, and the pause stays on.

## Model-Side Refusals

A refusal is a turn the model DECLINED, not a turn that failed: the request
reached the model and the answer is "no". It is deterministic — the same prompt
hits the same filter — so it is never retried, and the useful thing to show is
the reason. Harnesses report that reason unevenly, so `acp/types.RefusalInfo`
is the one shape every harness is folded onto (`category`,
`explanation`, `recommended_model`), each field left EMPTY when the provider
did not say — never guessed.

- **Kiro (kiro-cli, KAS)** — the service's content filter emits a
  `_kiro.dev/metadata` frame with `stopReason: CONTENT_FILTERED` and a `refusal`
  object, streams the canned explanation ("The selected model cannot continue
  this conversation…") as ordinary assistant text, then ends the turn with a
  plain `end_turn` (or a bare `-32603`). `acp/_dispatch.parse_refusal` reads the
  frame (members of `ACP_BACKENDS_STRUCTURED_REFUSAL` only) onto
  `AcpPromptStats.refusal`; `AcpPromptStats.terminal_refusal` rewrites the
  terminal's stop reason to `STOP_REASON_REFUSAL` and attaches the payload as
  `AcpEvent.refusal`. The explanation is redacted at the parser.
- **claude-agent-acp, codex-acp** — only Anthropic's bare `stopReason: "refusal"`
  reaches the client; `terminal_refusal` passes it through with no payload, and
  the dashboard's refusal branch (keyed on the stop reason) renders the bare card.
- **Dashboard** — `chat_turn.recovery.refusal_card_text` renders one card from
  `RefusalInfo`: the lead line, then one line per non-empty field. Because the
  Kiro explanation streams as text, the card is emitted from BOTH the answered
  and the text-less branch of the turn epilogue.
