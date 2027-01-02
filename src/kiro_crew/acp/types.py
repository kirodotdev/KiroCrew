"""ACP (Agent Client Protocol) types for kiro-cli JSON-RPC communication."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.cost_last_seen import evicted_count, last_seen_cost, note_cost_reading
from kiro_crew.acp.provider_labels import (  # noqa: F401 - re-exported for existing importers
    PROVIDER_LABEL_ANTIGRAVITY,
    PROVIDER_LABEL_BY_BACKEND,
    PROVIDER_LABEL_CLAUDE,
    PROVIDER_LABEL_CODEX,
    PROVIDER_LABEL_COPILOT,
    PROVIDER_LABEL_DEEPSEEK,
    PROVIDER_LABEL_DEFAULT,
    PROVIDER_LABEL_GOOSE,
    PROVIDER_LABEL_KAS,
    PROVIDER_LABEL_MIMOCODE,
    PROVIDER_LABEL_OPENCODE,
    PROVIDER_LABEL_PI,
    PROVIDER_LABEL_STRANDS,
)

# The steer-request readers, re-exported for existing importers.
from kiro_crew.acp.steering_wire import (  # noqa: F401
    STEERING_ANSWER_READ,
    ClaudeSteerRuns,
    claude_steer_runs,
    goose_announced_run,
    goose_steer_echo_id,
    steering_advertised,
    steering_outcome,
)

# Backend identifiers, the capability sets and the selectable registry live in the
# leaf module
# ``kiro_crew.acp_backends`` (it imports nothing from this package, which is what
# lets the config loader and the dashboard read them). Re-exported here so every
# existing ``from kiro_crew.acp.types import ACP_BACKEND_*`` call site is
# unchanged — see the "ACP Backend Identifiers" section below for why they moved.
from kiro_crew.acp_backends import (  # noqa: F401 - re-exported for existing importers
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_LAUNCH,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_ACP_RUNTIME,
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_CLIENT_META_SETTINGS,
    ACP_BACKENDS_CLIENT_NEW_CONVERSATION,
    ACP_BACKENDS_COMPACT,
    ACP_BACKENDS_COMPACTION_REPORTED,
    ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL,
    ACP_BACKENDS_CONTEXT_RECYCLE,
    ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION,
    ACP_BACKENDS_EFFORT_OVERLAY,
    ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION,
    ACP_BACKENDS_FORK_AT_MESSAGE,
    ACP_BACKENDS_HARNESS_MANAGED_COMPACTION,
    ACP_BACKENDS_HARNESS_OWNED_SESSIONS,
    ACP_BACKENDS_HOOKS_LIST,
    ACP_BACKENDS_HOST_AUTH_CALLBACK,
    ACP_BACKENDS_INLINE_COMPACTION,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_KIRO_FAMILY,
    ACP_BACKENDS_KIRO_SLASH_COMMANDS,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_LOAD_WITHOUT_MODES,
    ACP_BACKENDS_MARKDOWN_AGENT_SPECS,
    ACP_BACKENDS_MATE_WORKER_KIT,
    ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT,
    ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
    ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD,
    ACP_BACKENDS_MCP_RELAUNCH_RELOAD,
    ACP_BACKENDS_MCP_WIRE_REINJECT,
    ACP_BACKENDS_MEMBER_CAPABILITIES,
    ACP_BACKENDS_MEMBER_DISPATCH,
    ACP_BACKENDS_MEMBER_PANEL,
    ACP_BACKENDS_MEMBER_TOOL_LIMITS,
    ACP_BACKENDS_MODEL_AT_LAUNCH,
    ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
    ACP_BACKENDS_MODEL_SELECT_UNCHECKED,
    ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION,
    ACP_BACKENDS_OPEN_EXTERNAL_URL,
    ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL,
    ACP_BACKENDS_POD_HOME_REMAP,
    ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP,
    ACP_BACKENDS_REPORT_USAGE,
    ACP_BACKENDS_RESUME_WITHOUT_LOAD,
    ACP_BACKENDS_SEED_LOCAL_SETTINGS,
    ACP_BACKENDS_SENT_IMAGE_RECORD,
    ACP_BACKENDS_SERIAL_SESSION_STARTS,
    ACP_BACKENDS_SESSION_EVICTION,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
    ACP_BACKENDS_SESSION_SHARING,
    ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE,
    ACP_BACKENDS_STEER,
    ACP_BACKENDS_STEER_CONCURRENT_PROMPT,
    ACP_BACKENDS_STEER_RETRACT,
    ACP_BACKENDS_STEERING_REQUEST,
    ACP_BACKENDS_STRUCTURED_REFUSAL,
    ACP_BACKENDS_TOOL_SEARCH_OVERLAY,
    ACP_BACKENDS_TOOL_SILENCE_TIMER,
    ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR,
    ACP_BACKENDS_UNMARKED_COMPACTION_PAIR,
    ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY,
    effort_config_option_clear_value,
    effort_config_option_id,
    effort_config_option_value,
    model_registry_namespace,
    overlay_project_scope,
    selectable_backends,
)
from kiro_crew.agent_sdk.backends import (  # noqa: F401 - re-exported for importers
    ACP_BACKENDS_APPROVE_FOR_ME,
    escape_user_message_markup,
    wrap_user_message,
)

# Declared per harness rather than listed as a capability set: whether a
# ``kiro-cli logout`` retires a running child is a fact about how that harness signs
# in, so it is derived from that harness's declaration. A function and not an
# ``ACP_BACKENDS_*`` set because it is not vocabulary -- see the projection's own
# docstring for why neither module is a legal home for the set form.
from kiro_crew.agent_sdk.host_auth import (  # noqa: E402,F401 - re-exported for importers
    backends_retired_by_host_logout,
)
from kiro_crew.rejection_reason import rejection_reason_text

if TYPE_CHECKING:
    from kiro_crew.acp.tool_call_facts import ToolCallFacts

logger = logging.getLogger(__name__)

# ── ACP Event Kinds ──

EVENT_TEXT_CHUNK = "text_chunk"
EVENT_THINKING_CHUNK = "thinking_chunk"
EVENT_TOOL_CALL = "tool_call"
EVENT_TOOL_CALL_UPDATE = "tool_call_update"
EVENT_TOOL_RESULT = "tool_result"
#: A ``tool_call_update`` that shows nothing new (no title, kind, input or output) but
#: says something of the call: its status, its locations, its diffs. Carries only the
#: call id and :attr:`AcpEvent.tool_facts`; a consumer that does not read those skips it,
#: and one that holds text back until the next event keeps holding: it is no boundary.
EVENT_TOOL_CALL_FACTS = "tool_call_facts"
#: The ``tool_status`` values that mean a tool call REACHED a terminal state.
#:
#: One definition rather than one per site, because three sites have to agree on
#: it and cannot be checked against each other: the two update parsers decide
#: whether an output-less frame still reports its status, and the runner's result
#: handler decides whether to close the call in the durable record. A set that
#: drifts between them either invents a closer the stream never sent or records
#: ``unknown`` for an outcome the stream did report.
TERMINAL_TOOL_STATUSES = frozenset({"completed", "failed", "cancelled", "canceled", "refused"})
EVENT_PERMISSION_REQUEST = "permission_request"
#: An MCP server's elicitation, turned around by the harness as a server->client
#: request (``METHOD_ELICITATION_CREATE`` or ``METHOD_KAS_MCP_ELICITATION``).
#: Carries :attr:`AcpEvent.elicitation`; the consumer answers it through the
#: driver's ``answer_elicitation``. Yielded only to a consumer that declared it
#: can put the ask to a person (``accepts_elicitation``); every other consumer's
#: request is declined by the driver before it would be yielded, so no consumer
#: that never heard of this kind can leave the tool call hanging. See
#: :mod:`kiro_crew.acp.elicitation`.
EVENT_ELICITATION_REQUEST = "elicitation_request"
EVENT_COMPLETE = "complete"
EVENT_COMPACTION_STATUS = "compaction_status"
EVENT_CLEAR_STATUS = "clear_status"
EVENT_AGENT_SWITCHED = "agent_switched"
EVENT_MCP_OAUTH_REQUEST = "mcp_oauth_request"
# Agent's own task/TODO list snapshot, recovered from the `todo_list` tool's
# rawOutput. Not an ACP-native update kind — see KIRO_TOOL_TODO_LIST.
EVENT_TODO_UPDATE = "todo_update"
EVENT_MCP_SERVER_INITIALIZED = "mcp_server_initialized"
EVENT_MCP_SERVER_INIT_FAILURE = "mcp_server_init_failure"
EVENT_SUBAGENT_LIST = "subagent_list"
EVENT_SUBAGENT_ACTIVITY = "subagent_activity"
EVENT_STEER_QUEUED = "steer_queued"
EVENT_STEER_CONSUMED = "steer_consumed"
EVENT_STEER_CLEARED = "steer_cleared"
#: kiro-cli dropped every steer it was still holding, unread, because
#: ``_session/steer/clear`` asked it to (``AgentExecutionUserMessageCleared``).
#: Not KAS's ``steering_cleared``, which arrives after a turn ends and names steers
#: the turn already read (``EVENT_STEER_CLEARED``).
EVENT_STEER_DROPPED = "steer_dropped"
#: A typed :class:`StructuredStatus` from the EXECUTION LAYER (the versioned
#: ``kirocrew/status`` extension on a routed ``session/update`` frame, or the
#: watchdog's own post-stall classification). Never derived from model text —
#: see :meth:`StructuredStatus.from_meta` and the origin rule in
#: ``AcpSessionHandle._handle_update``.
EVENT_STRUCTURED_STATUS = "structured_status"
#: The ENGINE moved the turn onto another model, or reported that it could not
#: (kiro-cli's KAS or V2 engine). Carries an ``engine_fallback.ModelFallbackNotice``
#: on :attr:`AcpEvent.model_fallback`; see ``acp/engine_fallback.py``.
EVENT_MODEL_FALLBACK = "model_fallback"
#: A harness reported something the person should see outside the reply, carried on
#: :attr:`AcpEvent.harness_notice`: ``acp/harness_notices.py``, ``acp/raw_sdk_tasks.py``.
EVENT_HARNESS_NOTICE = "harness_notice"

#: The events that answer a prompt: text, a tool call, a sub-agent's dispatch or
#: activity, or the turn's end. A prompt that got one is answered, so its KAS row
#: is not a failed prompt to rewind.
PROMPT_ANSWER_EVENTS = frozenset(
    (
        EVENT_TEXT_CHUNK,
        EVENT_TOOL_CALL,
        EVENT_SUBAGENT_LIST,
        EVENT_SUBAGENT_ACTIVITY,
        EVENT_COMPLETE,
    )
)

# ── ACP Protocol Methods ──

METHOD_INITIALIZE = "initialize"
METHOD_SESSION_NEW = "session/new"
METHOD_SET_MODEL = "session/set_model"
METHOD_SET_MODE = "session/set_mode"
METHOD_PROMPT = "session/prompt"
METHOD_CANCEL = "session/cancel"
METHOD_REQUEST_PERMISSION = "session/request_permission"
#: Standard ACP client method: the agent asks the client to put an MCP server's
#: elicitation to the person. Fields flat on ``params`` (``mode``, ``message``,
#: ``requestedSchema`` or ``elicitationId`` + ``url``) next to ``sessionId`` and
#: ``toolCallId``. Answered ``{"action": ..., "content"?: ...}``.
METHOD_ELICITATION_CREATE = "elicitation/create"
METHOD_SESSION_UPDATE = "session/update"
METHOD_METADATA = "_kiro.dev/metadata"
METHOD_COMMANDS_EXECUTE = "_kiro.dev/commands/execute"
# The ``_session/steering`` request codex-acp and claude-agent-acp
# (``ACP_BACKENDS_STEERING_REQUEST``) take a user's mid-turn message on, and the
# outcomes that decide delivery.
METHOD_SESSION_STEERING = "_session/steering"
# goose's own mid-turn steer request, ``{sessionId, expectedRunId, prompt}``,
# answered ``{runId, messageId}``; spoken by ``AcpClient`` and the shared handle.
METHOD_GOOSE_SESSION_STEER = "_goose/unstable/session/steer"
# Members of ``ACP_BACKENDS_STEERING_REQUEST`` whose own steer request a driver
# speaks in place of ``_session/steering``, which they never advertise: offered a
# steer without the handshake's ``_meta.steering.supported``. Read by
# ``AcpClient`` and by the shared runtime's ``AcpSessionHandle`` alike.
OWN_STEERING_REQUEST_METHODS: dict[str, str] = {ACP_BACKEND_GOOSE: METHOD_GOOSE_SESSION_STEER}
STEERING_INJECTED = "injected"
STEERING_STARTED_NEW_TURN = "startedNewTurn"
# Bounds on what a session holds for steers it has sent and not settled: at most
# this many at once, each at most this long. A steer past either bound takes the
# caller's queue path instead, which has its own limits.
MAX_STEERING_ANSWERS = 16
MAX_STEERING_TEXT_CHARS = 64_000
# How long a steer waits for the adapter's answer. The dashboard composer awaits
# the steer inside its send request, which the browser aborts after 10s
# (``SEND_ABORT_MS``), so an answer slower than this sends the steer down the
# caller's queue path instead of leaving the request to time out.
STEERING_ANSWER_WAIT_SECS = 8.0
# kiro-cli's request to drop every steer it holds and has not yet handed to the
# turn (``ACP_BACKENDS_STEER_RETRACT``), and how long its answer is waited for.
# The answer comes from kiro-cli's request handler, not from the turn, so a
# healthy session answers in milliseconds.
METHOD_SESSION_STEER_CLEAR = "_session/steer/clear"
STEER_CLEAR_ANSWER_WAIT_SECS = 5.0


METHOD_SESSION_LOAD = "session/load"
#: The other standard restore verb, for an agent that keeps sessions but does not
#: implement full loading: it restores the session WITHOUT replaying the previous
#: messages. Its request and response carry the same fields as ``session/load``'s,
#: which is why one membership set (``ACP_BACKENDS_RESUME_WITHOUT_LOAD``) decides
#: which of the two a harness is sent rather than each having a restore path. codex
#: serves both and is sent this one, the only restore its adapter holds for MCP startup.
METHOD_SESSION_RESUME = "session/resume"
#: Copies a stored session into a new one and answers the new ``sessionId``; the
#: source is left untouched. Advertised as ``sessionCapabilities.fork``.
METHOD_SESSION_FORK = "session/fork"
# kiro-cli extension: evict a session from the multiplexed process, freeing its
# transcript/context + reaping its MCP children. Without this the shared
# kiro-cli process retains every session's state for its whole lifetime, so RSS
# grows without bound as sessions accumulate. Handler: acp_agent.rs -> Session
# ManagerRequestData::TerminateSession (self.sessions.remove + handle.shutdown).
METHOD_SESSION_TERMINATE = "_kiro.dev/session/terminate"
#: KAS's equivalent. Its extension namespace is ``_kiro/`` (no ``.dev``). It
#: disposes the resident session AND removes its persisted record. Both are wanted
#: on an ordinary teardown — the disposal is the memory reclaim ``terminate``
#: exists for, and the record is what would otherwise accumulate. Takes the same
#: ``{"sessionId": ...}`` params and is idempotent: an unknown id answers success.
#: An engine that advertises ``sessionCapabilities.close`` also has the evict-only
#: ``session/close`` below, which keeps the record (``KasHarness.release``).
METHOD_KAS_SESSION_DELETE = "_kiro/session/delete"
#: KAS's manual compaction verb. A REQUEST with ``{"sessionId": ...}`` params,
#: answered ``{"success": bool}`` once the summary is committed; a successful run
#: emits ``summarization_completed`` before the answer. It is how a user's
#: ``/compact`` reaches KAS: sent as ``session/prompt`` text the model just writes a
#: summary and the context does not shrink. Advertised in ``initialize``'s
#: ``_meta.kiro.extensionMethods`` and forwarded by kiro-cli's relay.
METHOD_KAS_SESSION_COMPACT = "_kiro/session/compact"
#: KAS's in-place rewind to before a user message. A REQUEST with
#: ``{"sessionId", "messageId"}`` (the id KAS reports for a prompt as a
#: ``user_message_id_assigned`` session_info_update), answered
#: ``{"success": bool, "affectedFiles": [...], "totalFiles": int}``. It appends a
#: ``tombstone`` row that hides that message and everything after it from the
#: model, and restores files that write tools in the hidden range changed. Refused
#: while a turn runs. Not listed in ``extensionMethods``: the engine announces it
#: as ``_meta.kiro.checkpoints``. Driven live against kiro-cli 2.32.0's relay: the
#: model's next answer left the reverted prompt out.
METHOD_KAS_CHECKPOINT_REVERT = "_kiro/checkpoint/revertMultiple"
#: KAS's own verbs behind kiro-cli's ``/context <sub>``, ``/knowledge`` and ``/code``.
#: Each is a REQUEST taking ``{"sessionId", "subcommand", ...}`` and answering
#: ``{"success": bool, "message"?: str, ...}``; each is listed in ``initialize``'s
#: ``_meta.kiro.extensionMethods``. The dashboard's slash gate sends them for a
#: person's typed command (``dashboard/kas_local_commands.py``), never the model.
METHOD_KAS_SESSION_CONTEXT = "_kiro/session/context"
METHOD_KAS_KNOWLEDGE = "_kiro/knowledge"
METHOD_KAS_CODE_INTELLIGENCE = "_kiro/codeIntelligence"
#: The STANDARD ACP evict verb, for a host that implements it. codex-acp does: it
#: drops the session from its local map and unsubscribes the Codex thread, so the
#: sessionId stops answering while the thread's own record survives on the Codex
#: side -- the same evict-not-delete shape as kiro-cli's ``terminate``. A REQUEST,
#: answered with ``{}``; sent as a notification the adapter ignores it and the
#: session stays resident, which is the leak this verb exists to close. Also
#: idempotent: closing an already-closed id answers ``{}`` again. Measured on
#: codex-acp 1.11.0; the gated test
#: ``test_codex_session_mcp.py::test_real_codex_acp_session_close_evicts`` re-runs
#: that measurement on every install that has the adapter, and the lane pins
#: its release in ``test/real_adapters/package.json``.
#:
#: KAS serves it from an engine that advertises ``sessionCapabilities.close``: it
#: disposes the session in memory and keeps the record, which a later
#: ``session/load``, from a restarted process too, replays (KAS 0.66.22 and 0.66.26
#: through kiro-cli 2.27.1 and 2.29.0; captured within one process, KAS 0.66.62
#: through kiro-cli 2.34.0, in ``test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl``).
METHOD_SESSION_CLOSE = "session/close"
#: The standard ACP delete verb, advertised as ``sessionCapabilities.delete``. A
#: REQUEST with ``{"sessionId": ...}``, answered ``{}``. pi-acp serves it by
#: unlinking pi's session file and dropping the id from its own session map
#: (pi-acp 0.0.34), so it is how a disposable pi session's record goes.
METHOD_SESSION_DELETE = "session/delete"
#: The standard ACP title verb (unstable), advertised as ``sessionCapabilities.title``.
#: A REQUEST with ``{"sessionId": ..., "title": ...}``, answered ``{"title": ...}``.
#: claude-agent-acp (0.115.0) takes it as the client's own name for the session, which
#: no title it generates replaces (``client_claude_session_name``).
METHOD_SESSION_SET_TITLE = "session/set_title"
METHOD_COMPACTION_STATUS = "_kiro.dev/compaction/status"
METHOD_CLEAR_STATUS = "_kiro.dev/clear/status"
METHOD_AGENT_SWITCHED = "_kiro.dev/agent/switched"
METHOD_MCP_OAUTH_REQUEST = "_kiro.dev/mcp/oauth_request"
METHOD_MCP_SERVER_INITIALIZED = "_kiro.dev/mcp/server_initialized"
METHOD_MCP_SERVER_INIT_FAILURE = "_kiro.dev/mcp/server_init_failure"
#: kiro-cli -> client notification: kiro-cli turned MCP off for this session
#: (``params``: ``sessionId``, ``apiFailure``), so no server the session declares
#: will start or report. ``apiFailure`` true means its governance read failed.
METHOD_MCP_GOVERNANCE_DISABLED = "_kiro.dev/mcp/governance_disabled"
#: Appended to a session-start timeout's MCP progress when EVERY server the
#: session put on the wire has reported READY -- a roster member that reported
#: an init failure is named in the ``failed:`` bucket instead, and then the
#: stall may well be in it. The count before it covers only the session-injected
#: roster -- on kiro-cli the broker stubs Kiro Crew injects -- not the agent
#: spec's own servers and not the backend's session-start steps after MCP init;
#: without this note a complete count read as "MCP is up, so MCP is the
#: problem". The fraction already says every server reported, so the note adds
#: only the conclusion. One string for both start paths
#: (``AcpRuntime._mcp_init_progress`` and ``AcpClient._mcp_timeout_progress``)
#: so their messages cannot drift.
MCP_ROSTER_COMPLETE_NOTE = "the stall is later in session startup, not in those servers"
METHOD_KAS_MCP_STATUS = "_kiro/mcp/status"
METHOD_KAS_TOOLS_CHANGED = "_kiro/tools/didChange"
#: Engine -> client notification: the host fail-closed this session's MCP on its
#: governance verdict. ``params`` carries ``sessionId`` and ``reason``;
#: ``api_failure`` means the governance READ itself failed (transient -- an
#: undeclared readiness wait ends the start early if the host then names none
#: of the managed servers), ``admin_disabled`` is a real policy verdict and
#: keeps the ordinary path.
METHOD_KAS_MCP_GOVERNANCE_DISABLED = "_kiro/mcp/governance_disabled"
#: The client-side reset KAS runs an explicit MCP sign-in through. With
#: ``startOAuth`` true the engine keeps its OAuth callback listener open for the
#: whole connect attempt; the ``authorizationUrl`` on a failed ``_kiro/mcp/status``
#: entry comes from a passive attempt whose listener is already closed.
METHOD_KAS_MCP_RESET_SERVER = "_kiro/mcp/resetServer"
#: Engine -> client request carrying the consent URL of that sign-in. It names
#: no session; a mid-session one (``kas_mcp_lazy_sign_in``) names its server.
METHOD_KAS_OPEN_EXTERNAL_URL = "_kiro/openExternalUrl"
#: KAS's spelling of ``elicitation/create``: the engine turns an MCP server's
#: elicitation around as this server->client request, with the elicitation
#: fields NESTED under ``params.elicitation`` next to ``sessionId`` and
#: ``toolCallId``. Same answer shape as the standard method. A client that does
#: not answer (a -32601) makes the engine report ``cancel`` to the server, so the
#: elicitation-gated tool fails silently rather than asking.
METHOD_KAS_MCP_ELICITATION = "_kiro/mcp/elicitation"
#: Engine -> client request carrying the model's own question (KAS's
#: ``user_input`` tool): ``{sessionId, toolCallId, question, options}``. Sent only
#: to a client that declares ``_meta.kiro.userInput``. The answer is
#: ``{"action": "answered", "answer": <text>}``; KAS hands only an ``answered``
#: with a non-empty ``answer`` to the model, and every other reply (``dismissed``,
#: an error) becomes "move on to the next phase", which the tool tells the model
#: to read as yes. Kiro Crew therefore always answers ``answered``
#: (``acp/elicitation.py``).
METHOD_KAS_USER_INPUT = "_kiro/userInput"
METHOD_SUBAGENT_LIST_UPDATE = "_kiro.dev/subagent/list_update"
METHOD_KIRO_SESSION_UPDATE = "_kiro.dev/session/update"
METHOD_SET_CONFIG_OPTION = "session/set_config_option"
#: ``configId`` under which KAS exposes the session model. KAS implements no
#: ``session/set_model``, so this is the only way to switch a model on it.
MODEL_CONFIG_ID = "model"
# The reasoning-effort ``configId`` is per harness, so it is resolved through
# ``effort_config_option_id`` (re-exported above) rather than named by a constant
# here: codex-acp spells it ``reasoning_effort`` and claude-agent-acp spells it
# ``effort``, and a single constant beside ``MODEL_CONFIG_ID`` would read as one
# shared spelling and be written to the wrong adapter.

#: JSON-RPC 2.0 reserved error code for an unrecognized method.
JSONRPC_METHOD_NOT_FOUND = -32601

# kiro-cli exposes its task/TODO list as an ordinary tool call whose real name
# arrives in `_meta.kiro.toolName` (the visible `title` is a prose sentence like
# "Creating task list: …", so it is NOT a reliable discriminator). Note this is
# NOT the ACP `plan` session update: kiro-cli 2.14.0 never emits `plan` (claude's
# is read by `acp.plan_checklist`), so the kiro TODO list is recovered from this
# tool's rawOutput instead.
KIRO_TOOL_TODO_LIST = "todo_list"
# Hard cap on tasks retained per slot. The list is agent-authored and reaches
# the browser on every reconnect, so it is bounded server-side.
TODO_TASKS_MAX = 200
# Per-task text cap — keeps one pathological entry from bloating every payload.
TODO_TEXT_MAX = 500
# Per-task id cap. kiro-cli numbers its tasks ("1", "2", ...), but the id is
# provider-authored and is retained per row (in the snapshot, in a person's
# override, in a cold-start pin), so it is bounded like the text.
TODO_ID_MAX = 64

# Capabilities we advertise during `initialize`.
#
# Nothing is advertised that has no inbound handler. Kiro Crew serves two
# server-initiated requests on every harness, `session/request_permission` and
# `elicitation/create`; everything else reaches `_reject_unknown_server_request`
# and comes back `-32601 method not found`.
#
# `elicitation` is declared because both drivers answer it (see
# :mod:`kiro_crew.acp.elicitation`). The declaration is what makes a standard
# ACP harness forward an MCP server's elicitation at all: the schema marks
# `elicitation/create` as gated on this capability, so without the key the ask
# never leaves the agent. It is not inert either way, which is why it is never
# declared ahead of the handler and `test_acp_client_capabilities.py` pins the
# two together. It does not move TOOL APPROVALS: codex-acp
# (`@agentclientprotocol/codex-acp`, `src/CodexElicitationHandler.ts`) recognises
# a tool approval as a message-only form and routes it through
# `session/request_permission` whatever the client declared
# (`shouldUseAcpElicitation` returns false for a message-only form); only a
# form WITH fields and a URL ask consult `clientCapabilities.elicitation`, and
# those are the asks this handler renders. Measured, not only read:
# `test_codex_session_mcp_approval.py` drives the pinned codex-acp with
# this very dict declared and sees the command approval arrive as
# `session/request_permission` (the live fixture
# `codex/command-approval-elicitation-declared-live.jsonl`). Codex's own command
# approvals never pass through its elicitation handler at all
# (`handleCommandExecution` -> `requestPermission`). Without the key codex
# answers a URL ask through `session/request_permission` and cancels a form
# with fields. opencode's ACP server routes tool permissions through
# `requestPermission` and never calls the SDK's `unstable_createElicitation`;
# pi's gated `bash` call is measured in `test_pi_real_adapter.py` under Crew's
# own handshake and arrives as `session/request_permission`; kiro-cli, KAS and
# goose never send `elicitation/create`, and claude-agent-acp sends it for
# AskUserQuestion, an MCP server's ask and a model-refusal retry. Both modes are
# declared because both are rendered: a form from the requested schema, and a URL the person opens.
#
# `fs` and `terminal` stay false for the same reason, and always have: Kiro Crew
# does not serve the agent's file or terminal requests over ACP -- the agent uses
# its own tools for that, and advertising them would invite requests we have no
# handler for.
ACP_CLIENT_CAPABILITIES: dict = {
    "fs": {"readTextFile": False, "writeTextFile": False},
    "terminal": False,
    "elicitation": {"form": {}, "url": {}},
}

# The variable kiro-cli reads to name the application driving it, and the name
# Crew gives. kiro-cli puts it on the user-agent of EVERY request it sends to its
# own model backend (``clientApp/<value>``), which is the only place a
# backend-side record can tell a Crew-driven request apart. ``clientInfo.name``
# in ``initialize`` does not reach there: kiro-cli keeps that in its telemetry and
# on the ``AWS_EXECUTION_ENV`` of the tools it spawns, never on its own requests.
# ``acp.client.CLIENT_NAME`` (``clientInfo.name``) is this same constant, so one
# filter string (``clientApp/kirocrew``, ``acp-client/kirocrew``) finds Crew on both.
KIRO_CLI_CLIENT_APPLICATION_ENV = "KIRO_CLI_CLIENT_APPLICATION"
KIRO_CLI_CLIENT_APPLICATION = "kirocrew"

# ── ACP Backend Identifiers ──
# DEFINED in :mod:`kiro_crew.acp_backends` and re-exported from the import block
# at the top of this module, so ``from kiro_crew.acp.types import ACP_BACKEND_*``
# resolves here for its ~19 call sites.
#
# The definitions live outside this package: importing anything under
# ``kiro_crew.acp`` executes its ``__init__`` (client + runtime), so the loader's
# field metadata and the dashboard's PATCH allowlist cannot read them from here
# without dragging that in, and would each need a literal copy of the selectable
# list. ``acp_backends`` imports nothing from this package, so it can be the
# single code owner.
#
# The selectable set is not a constant either: it is a REGISTRY an edition
# extends (``register_selectable_backend``). A frozen ``ACP_BACKENDS_SELECTABLE``
# snapshot here would be read before boot registration and silently miss it.

# ── Capability membership ──
# The ``ACP_BACKENDS_*`` capability sets are DEFINED in the leaf module
# ``kiro_crew.acp_backends`` and re-exported by the import above, so
# ``from kiro_crew.acp.types import ACP_BACKENDS_STEER`` resolves. They live there
# for the same reason the backend identifiers do: a consumer outside this package
# must be able to ask a capability question without importing ``kiro_crew.acp``,
# whose ``__init__`` pulls in the client and runtime.

# KAS reads only fs.readTextFile / fs.writeTextFile / terminal from the top
# level of clientCapabilities; every other capability it honours lives under
# _meta.kiro. The ones there are CALLBACK capabilities — KAS calls back into the
# client to service them. The settings channel is opened because that is how a
# client selects KAS feature flags; ``openExternalUrl`` is covered below.
#
# ``codeIntelligence`` is declared on because KAS creates a session's ``code`` tool
# (and answers ``_kiro/codeIntelligence``) only when the client enables it. The
# spawn sends kiro-cli's own ``chat.enableCodeIntelligence`` in its place (on
# unless it is false). Which agent may CALL that tool is still its spec's
# ``tools`` list, which the engine applies, and Crew's own gate still answers
# each call.
#
# ``settings.knowledge`` creates the ``knowledge`` tool; the spawn sends kiro-cli's
# ``chat.enableKnowledge`` in its place (acp-client.md, KAS knowledge).
#
# ``hooks`` stays undeclared although ``acp/kas_wire.py`` serves all three of its
# methods. Kiro Crew's own turn loop already fires every hook event this surface
# can serve for a KAS session, and its PreToolUse can BLOCK a tool on exit 2;
# announcing would run each hook twice and hand the agent a path whose output is
# only a context note.
#
# ``openExternalUrl`` is declared because it is the only channel an MCP OAuth
# consent URL reaches the client on: without it the engine has nowhere to send
# the link of a sign-in Crew starts with ``_kiro/mcp/resetServer``, and a remote
# OAuth server never connects.
#
# ``userInput`` is declared so the model's own questions (KAS's ``user_input``
# tool) arrive as ``_kiro/userInput`` with their options and a free-text answer,
# put to the person on the same card as an MCP elicitation. Undeclared, KAS
# sends them as a permission request whose Deny reaches the model as "yes".
# The handler (``acp/elicitation.py``) ships with this flag: declared without
# one, the method-not-found would turn into the same "yes".
#
# ``secretStorage`` is NOT in this constant: the spawn adds it to a copy while
# ``agent.kas_persist_mcp_sign_in`` is on (the default; ``acp/kas_secret_storage.py``),
# and every other callback stays undeclared (= false).
# ``approveForMeOption`` and the opt-in ``checksAutoApprovals``: ``acp/kas_approve_for_me.py``.
#
# ``sessionScopedMcpStatus`` is declared so each session's ``_kiro/mcp/status``
# lists only the servers that session declares. Undeclared, KAS sends every local
# session the merged status of all of them, and on a name clash the newest
# session's entry wins: sub-agents sharing one KAS process declare the same Crew
# servers, so an older child's readiness wait (``KasMcpReadiness``) read its
# newest sibling's "connecting" as its own and held its first prompt until that
# sibling connected, and could read a sibling's "connected" as its own. The mode
# is process-wide and taken from the first ``initialize``, which on a process
# Crew spawns is Crew's. The kiro-cli relay forwards this ``_meta.kiro`` block.
KAS_CLIENT_CAPABILITIES: dict = {
    **ACP_CLIENT_CAPABILITIES,
    "_meta": {
        "kiro": {
            "settings": {"codeIntelligence": {"enabled": True}, "knowledge": {"enabled": True}},
            "openExternalUrl": True,
            "userInput": True,
            "approveForMeOption": True,
            "sessionScopedMcpStatus": True,
        }
    },
}

# ── Claude backend permission modes ──
# Values written into a per-session settings.local.json
# ``permissions.defaultMode`` for the ``ACP_BACKEND_CLAUDE`` backend.
# ``default`` = per-tool approval; ``auto`` = the SDK auto-accept mode
# (Auto-mode / permission-UI parity). ``AcpClient._write_claude_local_settings``
# is the writer; these exist so it and the client's ``permission_mode`` kwarg
# share one vocabulary rather than duplicating string literals.
CC_PERMISSION_MODE_DEFAULT = "default"
CC_PERMISSION_MODE_AUTO = "auto"
# NOT a mode Crew ever selects, and never written: it is the one value the
# adapter treats as "never call the host back at all", which would take a claude
# session out of the host gate entirely. Named so that value has one spelling
# here rather than a literal at each guard.
#
# It does NOT describe an inherited file. The settings writer is create-or-decline
# and never READS a file it did not author, so a ``bypassPermissions`` already
# sitting in a user's own ``settings.local.json`` (or in ``~/.claude``) is never
# stripped. ``AcpClient._pin_claude_starting_mode`` moves a session that starts in
# it to ``default``, but not every session (its docstring names which); one it
# skips keeps the mode, and its tool calls do not reach the host gate. That is the
# disclosed boundary recorded on ``_write_claude_local_settings``, not something
# this constant closes.
CC_PERMISSION_MODE_BYPASS = "bypassPermissions"

# ── ACP Session Update Types ──

UPDATE_USER_MESSAGE_CHUNK = "user_message_chunk"
UPDATE_AGENT_MESSAGE_CHUNK = "agent_message_chunk"
UPDATE_AGENT_THOUGHT_CHUNK = "agent_thought_chunk"
UPDATE_TOOL_CALL = "tool_call"
UPDATE_TOOL_CALL_UPDATE = "tool_call_update"
UPDATE_PLAN = "plan"
UPDATE_AVAILABLE_COMMANDS = "available_commands_update"
UPDATE_CURRENT_MODE = "current_mode_update"
UPDATE_CONFIG_OPTION = "config_option_update"
UPDATE_SESSION_INFO = "session_info_update"
UPDATE_USAGE = "usage_update"
UPDATE_NOTICE = "notice"

# Updates we recognise but don't yet surface (plumbing-only). Listed here so the
# "unhandled session update" log doesn't fire for them.
KNOWN_SESSION_UPDATES = frozenset(
    {
        UPDATE_USER_MESSAGE_CHUNK,
        UPDATE_AGENT_MESSAGE_CHUNK,
        UPDATE_AGENT_THOUGHT_CHUNK,
        UPDATE_TOOL_CALL,
        UPDATE_TOOL_CALL_UPDATE,
        UPDATE_PLAN,
        UPDATE_AVAILABLE_COMMANDS,
        UPDATE_CURRENT_MODE,
        UPDATE_CONFIG_OPTION,
        UPDATE_SESSION_INFO,
        UPDATE_USAGE,
        UPDATE_NOTICE,
        "compaction_update",
        "compaction_summary_chunk",
    }
)

# Reserved tool argument carrying the agent's own one-line reason for a call.
# It is what the dashboard's concise tool label ("simplified tool names") shows
# instead of the literal invocation, so a missed key silently degrades every
# pill back to raw command text. These are the CANONICAL spellings — our tool
# schemas declare the snake_case name and kiro-cli echoes some calls back in
# ``rawInput`` with it camelCased — but they are not the only ones on the wire:
# models paraphrase the name (``__purpose``, ``__thinking_purpose``, …). Read
# via ``_dispatch.extract_tool_purpose()``, which prefers these two and then
# falls back to ``_dispatch.is_tool_purpose_key()`` shape matching; never index
# one literal.
TOOL_PURPOSE_KEYS: tuple[str, ...] = ("__tool_use_purpose", "__toolUsePurpose")

# ── ACP Permission Outcomes ──

OUTCOME_SELECTED = "selected"
OUTCOME_CANCELLED = "cancelled"
OPTION_ALLOW_ONCE = "allow_once"
OPTION_ALLOW_ALWAYS = "allow_always"
#: Key of a request's recorded option map, present when the frame offered an
#: ``allow_always`` option and no ``allow_once`` one: its "once" slot then holds
#: the allow-always id, which a once-only answer must not send.
RECORDED_ALWAYS_ONLY = "always_only"


def rejection_reason_meta(reason: str) -> dict[str, Any] | None:
    """The response ``_meta`` that carries *reason* to KAS, or None for none."""
    text = rejection_reason_text(reason)
    return {"kiro": {"rejectionReason": text}} if text else None


# The stop reasons and their classes live in their own module by size; every name
# stays importable from here.
from kiro_crew.acp.types_stop import (  # noqa: E402,F401 - re-exported for importers
    _STOP_REASON_ERROR_PREFIX,
    LIMIT_STOP_REASONS,
    STOP_CLASS_CANCELLED,
    STOP_CLASS_FAILED,
    STOP_CLASS_RECOVERING,
    STOP_CLASS_STALLED,
    STOP_CLASS_SUCCEEDED,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_CANCELLED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_CONTENT_FILTERED_WIRE,
    STOP_REASON_END_TURN,
    STOP_REASON_MAX_TOKENS,
    STOP_REASON_MAX_TURN_REQUESTS,
    STOP_REASON_REFUSAL,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TIMEOUT,
    STOP_REASON_TOOL_STALL,
    STOP_RECOVERY_MAX_RETRIES,
    StopClass,
    classify_stop_reason,
)

# ── Approval Modes ──

APPROVAL_AUTO = "auto"
APPROVAL_INTERACTIVE = "interactive"


@dataclass
class JsonRpcRequest:
    """Outbound JSON-RPC 2.0 request."""

    method: str
    params: dict[str, Any]
    id: int
    jsonrpc: str = "2.0"

    def to_dict(self) -> dict[str, Any]:
        return {
            "jsonrpc": self.jsonrpc,
            "id": self.id,
            "method": self.method,
            "params": self.params,
        }


@dataclass
class JsonRpcMessage:
    """Inbound JSON-RPC 2.0 message (response or notification)."""

    id: Any = None
    method: str | None = None
    result: Any = None
    error: Any = None
    params: Any = None
    #: Set by ``AcpRuntime._reader_loop`` when this frame carried no
    #: ``sessionId`` and so was fanned out to MORE THAN ONE registered session.
    #: Such a frame names no owner: at most one of the recipients produced it and
    #: nothing says which, so a consumer must not read it as its own activity.
    #: False for a routed frame, and False for a fanout to a lone session (which
    #: IS the sole owner). Not part of the wire format -- ``from_dict`` never
    #: sets it.
    fanout_no_owner: bool = False
    #: ``time.monotonic()`` when the frame was built, which for a parsed frame is
    #: when it arrived: a frame held until its session is known keeps its arrival
    #: time. Not part of the wire format.
    received_at: float = field(default_factory=time.monotonic, compare=False, repr=False)
    #: The number of the turn this frame starts, when the engine or the agent starts one by
    #: itself (``live_source.wake_began``); 0 once a queue asked and it starts none. Not part
    #: of the wire format.
    live_turn: int | None = field(default=None, compare=False, repr=False)
    #: Set on the stand-in for a tool result the reader dropped as oversize. Not wire.
    output_dropped: bool = field(default=False, compare=False, repr=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JsonRpcMessage":
        """Build a JsonRpcMessage from a parsed JSON-RPC frame."""
        params = data.get("params")
        return cls(
            id=data.get("id"),
            method=data.get("method"),
            result=data.get("result"),
            error=data.get("error"),
            # ACP params are always an object; every reader calls ``.get`` on them.
            params=params if isinstance(params, dict) else None,
        )

    def is_response_for(self, req_id: int) -> bool:
        # A JSON-RPC *response* carries an id + result/error and NO method.
        # The id space for our outbound requests (prompt, initialize, ...) is
        # independent of the agent's inbound *request* id space (server→client
        # session/request_permission), so the two can collide on the same
        # integer.  Requiring method is None ensures an inbound permission
        # request whose id happens to equal the in-flight prompt's req_id is
        # NOT misread as that prompt's completion (which would end the turn
        # early and leave the real tool permission unanswered → stuck turn).
        return self.id == req_id and self.method is None

    def is_method(self, name: str) -> bool:
        return self.method == name


@dataclass
class RefusalInfo:
    """Why the model declined a turn -- one shape for every harness.

    A refusal is DETERMINISTIC (the same prompt hits the same filter), so the
    thing a user needs is not a retry but the reason. Harnesses report that
    reason very unevenly: the Kiro service sends a category, a canned
    explanation and sometimes a model that would accept the request
    (``ACP_BACKENDS_STRUCTURED_REFUSAL``); Anthropic's adapter sends the word
    ``refusal`` and nothing else; a harness not yet written will send something
    in between. Rather than a card per harness, every harness fills whatever
    fields it has and leaves the rest EMPTY -- never a guessed value -- and the
    single refusal card renders a line per non-empty field.

    Every field is provider text bound for the dashboard: producers redact all
    of them before they land here. A harness that reports no reason at all
    (Anthropic's bare ``refusal`` stop reason) produces no instance -- the
    stop reason alone drives the dashboard branch.
    """

    #: Provider's refusal class in its own spelling (``CYBER``). Empty = unknown.
    category: str = ""
    #: Provider's own words, already redacted. Empty = none given.
    explanation: str = ""
    #: A model the provider says would take the request. Empty = none named.
    recommended_model: str = ""


@dataclass
class TurnUsage:
    """Per-turn usage/billing for one completed agent turn.

    Carried on AcpEvent (EVENT_COMPLETE). Each provider fills the dimensions it
    bills in and leaves the rest at 0: claude_code/bedrock fill token counts +
    cost_usd, kiro (acp) fills credits. Consumers read whichever is non-zero.

    ``num_turns`` is the number of model calls the turn made and
    ``context_sum_tokens`` the context-window occupancy reported after each of
    them, added up: the volume of context the turn's calls carried. kiro-cli
    fills both from its per-call ``_kiro.dev/metadata`` frames (see
    ``AcpPromptStats.note_metadata_frame``); they are not billed token counts.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    credits: float = 0.0
    num_turns: int = 0
    duration_ms: int = 0
    context_sum_tokens: int = 0
    #: The backend's own id for each model request the turn made, in the order
    #: the engine listed them. Only KAS sends them (``kas_wire.turn_request_ids``);
    #: every other backend leaves the tuple empty. Metadata, not billing.
    request_ids: tuple[str, ...] = ()
    #: Entries the engine listed that ``request_ids`` does not carry (malformed,
    #: or past ``MAX_TURN_REQUEST_IDS``), so a cut list reads as cut.
    request_ids_dropped: int = 0
    #: Prompt answers the turn took that gave no token counts
    #: (``claude_queued_steer``): with one, the counts above are not the whole turn's.
    unbilled_answers: int = 0


# The command a shell tool's params stand for lives in its own module by size; both names
# stay importable from here.
from kiro_crew.acp.types_command import (  # noqa: E402,F401 - re-exported for importers
    _command_from_tool_params,
    _normalize_to_kebab,
)

# The request-id cap and merge live in their own module by size; both names stay
# importable from here.
from kiro_crew.acp.types_request_ids import (  # noqa: E402,F401 - re-exported for importers
    MAX_TURN_REQUEST_IDS,
    merge_request_ids,
)


@dataclass
class AcpEvent:
    """Structured event from kiro-cli ACP stream."""

    kind: str  # text_chunk, tool_call, permission_request, complete
    text: str = ""
    tool_call_id: str = ""
    title: str = ""
    #: The backend's OWN ``title`` for a tool_call / tool_call_update frame,
    #: untouched. ``title`` above is the DISPLAY label ``select_tool_title``
    #: picks, which prefers a shell call's model-authored ``rawInput.description``
    #: -- so it is model-controlled and must never feed a security decision.
    #: This field is what kiro-agent's MCP wrapper stamps as
    #: ``@<serverName>/<toolName>`` from its own tool config, and it is the only
    #: title the out-of-band directive claim (``directive_tool_from_call``) reads.
    #: Empty when the frame carried none.
    wire_title: str = ""
    #: A native KAS child's finished call only (``acp.kas_child_finished``): the
    #: string its PostToolUse hooks match, uncut -- the parser's redacted title of
    #: the call, as the parent's own call is matched by. ``title`` stays display text.
    hook_subject: str = ""
    tool_kind: str = ""
    tool_purpose: str = ""
    context_usage_pct: float = 0.0
    stop_reason: str = ""
    #: The stop reason the engine itself gave this turn, on ``EVENT_COMPLETE``: its word,
    #: with a content filter's folded to ``refusal`` as above. Empty when the engine gave
    #: none, and when ``stop_reason`` is the gateway's own word (a timeout, a stall, a
    #: completion it made).
    engine_stop_reason: str = field(default="", compare=False)
    #: Set on ``EVENT_COMPLETE`` when the turn ended in a model-side refusal.
    #: ``stop_reason`` is then always ``STOP_REASON_REFUSAL`` -- the Kiro
    #: service's ``CONTENT_FILTERED`` metadata is folded onto it here so the
    #: dashboard has one branch, and the structured fields travel alongside.
    #: ``None`` on every other terminal, including a plain ``end_turn`` whose
    #: metadata said nothing about a refusal.
    refusal: "RefusalInfo | None" = None
    #: Set on ``EVENT_MODEL_FALLBACK``: the engine's fallback decision, an
    #: ``engine_fallback.ModelFallbackNotice``. ``None`` on every other event.
    model_fallback: Any = None
    #: A ``HarnessNotice``, a ``raw_sdk_tasks`` ``TaskEndNotice`` / ``RetryNotice`` or a
    #: ``kas_wait_notices`` ``WaitNotice`` on ``EVENT_HARNESS_NOTICE``; a ``HarnessNotice``
    #: on the chunk an adapter notice rides.
    harness_notice: Any = None
    #: True when Kiro Crew fabricated this terminal event because the provider
    #: omitted its result frame. Consumers must not treat it as raw completion
    #: evidence even when compatibility requires ``stop_reason=end_turn``.
    synthetic_completion: bool = False
    #: True on the completion Kiro Crew synthesizes after the harness's
    #: "Tool uses were interrupted" marker: the turn was interrupted, it did not
    #: end the way a model ends a turn, whatever ``stop_reason`` says.
    tool_interrupted: bool = False
    #: Idle seconds at the stale-turn watchdog cutoff; absent on other completions.
    stale_idle_secs: float | None = None
    request_id: str | int = ""
    options: list[dict[str, str]] = field(default_factory=list)
    #: The options of a permission request as the engine sent them, each ``{"id",
    #: "kind", "label"}`` with ``None`` for a kind or label it left out. One with no kind
    #: also has ``"read_as"``, the kind the builder answers it as, when it has one. RAW, and
    #: for display only: ``options`` above can hold the defaults the builder puts in, this
    #: never does. ``None`` when the engine offered none.
    engine_options: list[dict[str, str | None]] | None = field(
        default=None, compare=False, repr=False
    )
    #: The offered allow ids by kind (``"once"``/``"always"``), as the builder classified them.
    offered_allow: dict[str, str] = field(default_factory=dict)
    tool_input: str = ""
    #: True when the provider-facing tool input had secret/exfiltration bytes
    #: removed before it was placed in ``tool_input``.  This is provenance only:
    #: the original bytes never ride this display event.  Approval surfaces use
    #: it to refuse a durable command grant for a value the user could not see.
    tool_input_redacted: bool = False
    #: ``tool_input`` before the lines of an edit's ``diff`` block were masked for
    #: display (``surfaced_text.mask_diff_lines``); ``""`` when none was. What judges
    #: the call reads ``tool_input_scan or tool_input``, so a mask never hides a line
    #: from a gate. Never shown, logged or stored.
    tool_input_scan: str = field(default="", compare=False, repr=False)
    #: The tool's result text. One consumer reads a control marker out of this
    #: string rather than out of a structured field: the MCP App render marker
    #: (``mcp_apps_render.find_marker``). A session directive is NOT selected
    #: from here: its marker is display-only and the parked record is claimed by
    #: the tool CALL's input digest (``session_directive.call_input_digest``),
    #: so a backend that re-serialises, duplicates or caps the result body
    #: cannot lose the directive. See
    #: docs/system-specs/modules/agent-host-contract.md §9.
    tool_output: str = ""
    #: SHA-256 and UTF-8 byte length of the full redacted result before the
    #: display-only ``tool_output`` bound. Empty digest plus -1 means the frame
    #: carried no result payload; a measured empty payload has byte length 0.
    tool_output_digest: str = ""
    tool_output_bytes: int = -1
    #: The redacted result up to ``hook_output.SPEC_HOOK_OUTPUT_CHAR_CAP``, for a
    #: hook Kiro Crew runs in kiro-cli's place; empty unless ``tool_output`` holds
    #: only part of it (the ACP layer cut it to
    #: ``session_directive.MAX_TOOL_RESULT_CHARS``).
    hook_tool_output: str = ""
    #: True when ``hook_tool_output`` holds only part of the redacted result.
    hook_tool_output_cut: bool = False
    #: True when the result was dropped as oversize and ``tool_output`` is the notice.
    tool_output_dropped: bool = False
    #: ``(fingerprint, section)`` for every credential redacted from the result,
    #: from ``security.credential_sources.tool_output_fingerprints``. Keyed
    #: digests only: the dashboard uses them to name where a credential in a
    #: later reply came from, and the value itself is never carried.
    tool_output_credentials: tuple[tuple[str, str | None], ...] = ()
    tool_final: bool = False  # True when this tool_result is the final (status=completed) update
    #: The backend's own status on this ``tool_call_update``, verbatim and
    #: unmapped: ``completed``, ``failed``, and whatever else it sends.
    #:
    #: ``tool_final`` is NOT a substitute. It is true only for ``completed``,
    #: because the transcript paths that read it credit and finalise a successful
    #: call -- so a FAILED tool leaves it false and every consumer keyed on it
    #: skips the frame. A durable record must not: a call that failed reached a
    #: terminal state and has to be recorded as failed rather than left open and
    #: swept up later as an unknown outcome.
    tool_status: str = ""
    #: The call's own fields as this frame gave them
    #: (:class:`kiro_crew.acp.tool_call_facts.ToolCallFacts`), on every tool call,
    #: update and result event built from a frame. RAW: whoever shows one redacts it.
    #: ``None`` on an event no frame is behind (a result read back from kiro-cli's
    #: session file).
    tool_facts: "ToolCallFacts | None" = field(default=None, compare=False, repr=False)
    #: ``_meta.kiro.mcpApp`` on a terminal KAS ``tool_call_update``: the MCP App
    #: the call names, as KAS sent it (:mod:`kiro_crew.acp.kas_mcp_apps`), and the
    #: update's ``rawInput``, the arguments the view is initialized with.
    mcp_app: dict | None = None
    mcp_app_input: dict | None = None
    usage: TurnUsage = field(default_factory=TurnUsage)
    raw_tool_params: dict | None = (
        None  # original tool params before diff conversion (for file-chip snapshots)
    )
    # MCP OAuth notification fields (EVENT_MCP_OAUTH_REQUEST):
    server_name: str = ""
    oauth_url: str = ""
    #: The parsed ask of an ``EVENT_ELICITATION_REQUEST``, as
    #: ``ElicitationRequest.as_dict()`` renders it for a card: ``mode``,
    #: ``message``, the ``fields`` of a form or the ``url`` of a URL ask, plus
    #: ``request_id`` and ``tool_call_id``. ``request_id`` and ``tool_call_id``
    #: on the event itself carry the same ids. None on every other kind.
    elicitation: dict[str, Any] | None = None
    #: True when this text chunk is a backend CONTROL NOTICE that arrived as
    #: ordinary assistant text -- today only the claude adapter's compaction
    #: notices, which it emits as plain ``agent_message_chunk`` content with no
    #: marker of any kind (see ``parse_claude_compaction_notice``).
    #:
    #: The chunk is still delivered, because classifying one is a GUESS about
    #: prose and a layer that dropped it would turn any wrong guess into deleted
    #: model output. This flag lets a consumer show the text while not counting it
    #: as the turn's own ANSWER -- the distinction the dashboard needs to decide
    #: whether a compacted turn still owes a reply. Recognition stays in the ACP
    #: layer: a consumer that re-parsed the text would be re-deciding a protocol
    #: question it does not own.
    control_notice: bool = False
    notice_proven: bool = False  #: The frame proves the adapter wrote it (``TextNotice.proven``).
    #: On ``EVENT_STEER_CONSUMED``: the steer is a background job's notice, not a message.
    job_notice: bool = False
    #: On ``EVENT_STEER_CONSUMED``: the engine's notice about work that runs beside the turn (a
    #: job, a workflow's step or end). It is read only once the text before it is complete.
    side_notice: bool = False
    #: True when this ``agent_message_chunk`` named no ``messageId``. Provenance
    #: only, and only meaningful for a harness in
    #: ``ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR``: there model text always names
    #: its item and the adapter's own chunks never do, so the missing id is what
    #: tells a provider failure written as text apart from the model's answer
    #: (``AcpSessionHandle._run_turn``). Other harnesses leave the id off model
    #: text too, and nothing reads the flag for them.
    unattributed: bool = False
    #: The backend's id for the model message a text chunk belongs to, from the
    #: chunk's ``messageId``. claude-agent-acp stamps the provider's API message
    #: id here, which is what its ``session/fork`` accepts as a fork point. Empty
    #: when the frame carried none.
    message_id: str = ""
    #: True when this event was SYNTHESIZED by the client rather than read off a
    #: backend frame. Only the claude compaction terminal sets it: an automatic
    #: compaction sends no terminal of its own, so one is manufactured once the
    #: turn ends (``AcpClient._settle_claude_compaction``). A consumer that
    #: treats a compaction terminal as a MID-TURN segment boundary must NOT do so
    #: for a synthesized one -- it arrives after every text chunk of the turn, so
    #: acting on it as a boundary discards whatever the backend produced after
    #: compacting.
    synthesized: bool = False
    # Native subagent list (EVENT_SUBAGENT_LIST) — kiro-cli per-subagent state.
    subagents: list[dict[str, Any]] | None = None
    #: True when the frame behind this event named no owner and was fanned out to
    #: several sessions on one runtime (see ``JsonRpcMessage.fanout_no_owner``).
    #: A consumer must not read such an event as ITS OWN activity -- it is
    #: another tenant's traffic. Set by the roster broadcast (which never names
    #: an owner), by the compaction, clear and agent-switch notices and the steer
    #: echoes when their frame was fanned out, and by the MCP registration
    #: notifications when the frame did not name this session -- a registration
    #: frame MAY carry a ``params.sessionId``, and one that does is owned by the
    #: session it names. An engine wait (``kas_wait_notices``) always sets it. A ``session/update`` names its session by protocol and is
    #: routed to it, so its events leave the flag clear.
    #: The same event kind reached through a routed ``session/update`` (the KAS
    #: sub-agent lifecycle path) leaves it False, because that frame belongs to
    #: exactly one session.
    runtime_global: bool = False
    # Owning sub-agent session id (EVENT_SUBAGENT_ACTIVITY) — ties a tool call
    # to a specific native sub-agent card.
    sub_session_id: str = ""
    auto_reject_reason: str = ""  #: an ``AUTO_REJECT_*`` on an auto-rejected ``Blocked:`` notice
    # Agent TODO-list snapshot (EVENT_TODO_UPDATE) — normalised
    # {description, tasks:[{id,text,completed}]}. Every todo_list command
    # returns the WHOLE list, so this is a full snapshot, never a delta.
    todo: dict[str, Any] | None = None
    # Provider-set canonical signal: True when this tool call is a shell/exec
    # command. Each provider maps its own vocabulary (ACP kind=="execute", CC
    # tool name "Bash") onto this one flag, so the dashboard validation layer
    # exempts shell commands from the tool-name length cap without hardcoding
    # provider-specific tool_kind literals (which silently re-break on every
    # engine migration / tool rename).
    is_shell: bool = False
    #: PROVENANCE flags for the child-fidelity gate (see child_low_fidelity).
    #: raw_params_trusted: raw_tool_params came from the tool_call cache (a
    #: frame this client parsed), not the permission payload's agent-authored
    #: inline fallback. shell_classified: is_shell reflects a resolved
    #: classification (cache hit), not the miss-default False.
    raw_params_trusted: bool = False
    shell_classified: bool = False
    tool_call_id_reused: bool = False  # args contradict the id's cached ones: refused
    #: A codex permission request's own ``{command, cwd}`` for a command Codex parsed
    #: as one read/search, when its tool_call frame carried none. A CANDIDATE only:
    #: it earns no trust here; for a child's request alone the session handle
    #: rebuilds the event as that child's unknown command with this text and cwd
    #: (``acp.codex_child_reads``). Never read by any gate.
    codex_read_command: dict[str, str] | None = None
    #: The command that only a codex approval request states, for a call shown under a title
    #: of its own ("Read file 'a'"); empty for every other call: the script, then the line
    #: around it when the adapter quoted or wrapped it. Codex builds the request from what it
    #: is about to run. Only the gate's deny rules and governance read it
    #: (``ToolCall.stated_commands``), so it can refuse the call and never grant it.
    stated_commands: tuple[str, ...] = ()
    #: The request's arguments as the owner's card shows them once a rule refused the call
    #: (:meth:`judge_as_stated_command`), with the script for the command, or the whole line
    #: when another program runs it; ``""`` when a card cannot show them as they are
    #: or the first frame was not seen, and then the refusal stands with no card.
    stated_input: str = ""
    #: The event as it came, once :meth:`judge_as_stated_command` changed this one. A second
    #: judgement reads that one, so only the rule that was set aside differs from the first.
    judged_as: AcpEvent | None = None
    #: spawn_target: the agent a KAS sub-agent spawn will start, read from the
    #: engine-written ``_meta.kiro.consent.resource`` of a consent-classified
    #: request (``_dispatch.kas_consent_tool``). Empty on every other event. The
    #: hook gate vets it against ``capabilities.spawn`` before anything is asked.
    spawn_target: str = ""
    #: tool_identity_trusted: tool_name below came from a provenance-verified
    #: adapter-authored identity channel, never a title or inline fallback.
    #: Security gates must require this flag in addition to a recognized name.
    tool_identity_trusted: bool = False
    #: mcp_identity_trusted: mcp_server_name/tool_name below were populated
    #: from a provenance-verified source — the origin-scoped tool_call caches
    #: (permission path) or ``_meta.kiro`` on the tool_call frame itself —
    #: never an inline/agent-authored fallback. Mirrors ``raw_params_trusted``:
    #: ``child_mcp_identity_trusted`` requires this flag IN ADDITION to
    #: non-empty identity fields, so a future population path that forgets it
    #: fails CLOSED (identity not counted as verified) instead of silently
    #: passing on non-emptiness alone.
    mcp_identity_trusted: bool = False
    #: connection_mcp_identity: ``(server, tool)`` Kiro Crew's own pi gate extension
    #: named in its nonce-bound envelope, from its registration table. Read ONLY by
    #: the Crew-owned Connection approval (``crew_oauth_proxy.connection_identity``);
    #: it never sets ``mcp_identity_trusted``, which other auto-approve gates read.
    connection_mcp_identity: tuple[str, str] | None = None
    #: mcp_identity_unreadable: the frame PRESENTED an MCP identity half the
    #: name bound refused (``tool_surface.mcp_identity_unreadable``) -- on the
    #: preceding tool_call frame (carried per scoped toolCallId) or on this
    #: permission frame's own ``mcpTool.identity``. Not the same as naming no
    #: identity: the call names a tool Crew cannot retain, so the exact per-tool
    #: deny that name is under cannot be checked, and every site that answers a
    #: permission request refuses it outright instead of judging it by title.
    mcp_identity_unreadable: bool = False
    #: mcp_identity_unreadable_reason: which check set ``mcp_identity_unreadable``,
    #: a key of ``deny_notice.UNREADABLE_IDENTITY_REASONS`` (the first that fired);
    #: empty when the identity is readable. The refusal names it in its log line,
    #: its audit row and the notice steered to the model.
    mcp_identity_unreadable_reason: str = ""
    #: kas_builtin_ids: this permission event was built for a member of
    #: ``ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL`` (KAS), so a bare built-in
    #: ``tool_name`` is a KAS id (``read_file``) that ``platform.tool_names``
    #: maps to its kiro-cli policy name. False on every other harness, whose
    #: bare ids the gate reads under their own name only.
    kas_builtin_ids: bool = False
    #: takes_rejection_reason: a person's reason for rejecting this request reaches
    #: the model. True only for a KAS request that offered a one-time Deny
    #: (``reject_once``): KAS reads ``_meta.kiro.rejectionReason`` on that answer
    #: and on no other. False everywhere else, so no surface asks for a reason
    #: the backend would drop.
    takes_rejection_reason: bool = False
    #: spec_granted_builtins: on a KAS session's OWN permission request (never a
    #: sub-session's), the built-ins the active agent's spec grants that the KAS
    #: policy keeps at ``ask`` (``AcpSessionHandle.kas_crew_answered``). Written by
    #: the session handle from the projection it registered, never from the
    #: frame. The gate's ``spec-builtin-grant`` tier reads it, after every deny
    #: tier and governance, and approves only a host-identified built-in it names.
    #: Empty everywhere else, which grants nothing.
    spec_granted_builtins: frozenset[str] = frozenset()
    #: spec_hook_held: on the same requests, the ``@server/tool`` grants a
    #: PreToolUse hook kept at ``ask`` (``AcpSessionHandle.kas_hook_held``), written
    #: the same way. The gate's ``batch-guard-grant`` row approves one only for a
    #: surface that says it fires the PreToolUse hooks on the request. Empty
    #: everywhere else, which grants nothing.
    spec_hook_held: frozenset[str] = frozenset()
    #: spec_granted_commands: on the same requests, the agent's
    #: ``toolsSettings.shell.allowedCommands`` as Python regexes
    #: (``AcpSessionHandle.kas_crew_answered_commands``), written the same way. The
    #: ``spec-builtin-grant`` tier approves a shell call whose recovered command
    #: fullmatches one. Empty everywhere else, which grants nothing.
    spec_granted_commands: tuple[str, ...] = ()
    #: spec_shell_allowlist: on the same requests, the only shell commands the
    #: agent's spec lets run when it sets ``toolsSettings.shell.denyByDefault``
    #: (``AcpSessionHandle.kas_spec_shell_allowlist`` on KAS,
    #: ``AcpClient._spec_shell_allowlist`` on claude); ``None`` when it does not.
    #: A restriction: the gate's ``spec-shell-allowlist`` tier refuses every other
    #: shell call.
    spec_shell_allowlist: tuple[str, ...] | None = None
    #: spec_write_allowlist: on the same requests, the only paths the agent's write
    #: tool may touch when its spec sets ``toolsSettings.fs_write.fallbackAction:
    #: "deny"``, as absolute globs (``AcpSessionHandle.kas_spec_write_allowlist`` on
    #: KAS, ``AcpClient._spec_write_allowlist`` on claude); ``None`` when it does not. A restriction: the gate's ``spec-write-allowlist``
    #: tier refuses every other file write.
    spec_write_allowlist: tuple[str, ...] | None = None
    #: spec_write_cwd: on the same requests, the session's own directory
    #: (``AcpSessionHandle._bound_cwd`` on KAS, ``AcpClient._spec_write_cwd`` on
    #: claude), which a relative write target names a path under, as the harness
    #: resolves it against its workspace root. ``""`` elsewhere: a
    #: relative target is then not covered.
    spec_write_cwd: str = ""
    #: session_cwd: on a permission request, the folder the host started or bound
    #: the session in (``AcpSessionHandle._bound_cwd``, ``AcpClient._work_dir``),
    #: never the agent's text. The read-only tier keeps auto-approving a Windows read
    #: of a share at or under it (``hooks.share_read_needs_card``). ``""`` elsewhere.
    session_cwd: str = ""
    #: asking_session: on a permission request, the Crew session key the host runs the
    #: asking session under, never the agent's text. It finds that session's own browser
    #: (``deferred_approvals.call_key``). ``""`` elsewhere.
    asking_session: str = ""
    #: scratch_binding: the ``KIROCREW_SCRATCH`` value the host gave this session's
    #: process (``work_scratch_dir``), stamped by the host, never by the agent. ``""``
    #: when it has none or another process runs the call (``runs_in_session_shell``),
    #: and the self-kill floor then reads the variable as on main.
    scratch_binding: str = ""
    #: spec_denied_grant: on the same requests, the grants the agent's spec gets only
    #: once Crew checks its ``deniedCommands`` / write ``deniedPaths``, with those
    #: denies (``AcpSessionHandle.kas_spec_denies``, a
    #: ``platform.spec_denied_grant.SpecDeniedGrant``); ``None`` everywhere else.
    spec_denied_grant: Any = None
    #: spec_unjudged_denies: on the same requests, a Bot worker's ``deniedCommands``
    #: entries neither KAS nor the gate can judge
    #: (``AcpSessionHandle.kas_spec_unjudged_denies``). The gate's
    #: ``spec-unjudged-denies`` tier then refuses a shell call that is not read-only.
    #: Empty everywhere else, which refuses nothing.
    spec_unjudged_denies: tuple[dict[str, Any] | str, ...] = ()
    #: spec_shell_readonly: on the same requests, whether the agent's spec sets
    #: ``autoAllowReadonly: true`` beside ``denyByDefault``
    #: (``AcpSessionHandle.kas_spec_shell_readonly``). The gate's
    #: ``spec-shell-allowlist`` tier then lets a read-only command past, for the
    #: read-only tier to answer. ``False`` everywhere else, which lifts nothing.
    spec_shell_readonly: bool = False
    #: spec_granted_paths: on the same requests, the agent's write ``allowedPaths``
    #: as absolute globs (``AcpSessionHandle.kas_crew_answered_paths``). The
    #: ``spec-builtin-grant`` tier approves a file write every target of which one
    #: covers. Empty everywhere else, which grants nothing.
    spec_granted_paths: tuple[str, ...] = ()
    #: spec_granted_read_paths: the same for the agent's read ``allowedPaths``
    #: (``AcpSessionHandle.kas_crew_answered_read_paths``), against the one target
    #: of a ``read_file``. Empty grants nothing.
    spec_granted_read_paths: tuple[str, ...] = ()
    #: spec_parent_limits: on a KAS sub-agent run's requests, the gate-only limits of
    #: each agent above it (``AcpSessionHandle.kas_parent_limits``). Only refuses.
    spec_parent_limits: tuple[Any, ...] = ()
    #: native_child_call: a permission request a native KAS sub-agent made under
    #: this session's own id, told apart by the tool-call id its
    #: ``agentSubtaskId`` frame recorded (``_is_native_child_call``), one the
    #: engine itself names a sub-agent on, or one naming no tool call at all.
    #: Unlike a foreign-session child it has no
    #: ``sub_session_id``, so this is what keeps the chat's "Trust all tools" from
    #: answering its deny override card (``dashboard.grant_answers``).
    native_child_call: bool = False
    #: requesting_subagent: the sub-agent a KAS request names as its asker
    #: (``_meta.kiro.requester.subagent.agentName``), for the card to show. Display only.
    requesting_subagent: str = ""
    #: child_calls_marked: the transport that built this request reads a backend
    #: whose sub-agent calls it is proven to tell apart
    #: (``security.deny_waiver.child_calls_marked``), so ``native_child_call`` and
    #: ``sub_session_id`` can be trusted to be set on a child's call. False by
    #: default and for every other backend (codex included): "Trust all tools"
    #: then answers no deny override card on it, a person or YOLO does.
    child_calls_marked: bool = False
    #: KAS ``_meta.kiro.autoApproval.by`` (``classifier``/``preset``) on a request, else ``""``.
    kas_auto_approval: str = ""
    #: KAS's line on a call it found unsafe and left to a person (``flagged_reason``), else ``""``.
    kas_flagged: str = ""
    #: True when the shell this request's command would run in on Windows is KNOWN
    #: to start without loading a profile (``kas_engine_features.engine_shell_loads_no_profile``).
    #: False keeps the name-grant profile refusal.
    shell_loads_no_profile: bool = False
    # Canonical, NON-model-authored tool identity from adapter-authored
    # ``_meta.kiro`` or ``_meta.goose`` (see ``_dispatch._kiro_tool_name``).
    # ``title`` is LLM-authored prose — for shell tools ``select_tool_title``
    # even prefers the model's ``description`` — so a security gate MUST key on
    # these, never on ``title``. ``mcp_server_name`` is populated ONLY for
    # MCP-served tools (empty for built-ins/shell), so a non-empty value is the
    # trusted signal "a real MCP tool call" rather than a forged shell result.
    # Empty when the backend emits neither trusted harness channel (fail-closed:
    # callers that gate on these get no match).
    tool_name: str = ""
    mcp_server_name: str = ""
    #: The harness's own id for the tool: KAS's ``_meta.kiro.toolId``
    #: (``run_command``), else ``backend#name`` from the preceding ``tool_call``
    #: frame's stated name (``claude#Grep``; see ``acp.harness_tool_names``).
    #: Strands and Antigravity have their own sources. Never the model's arguments.
    #: Empty when the harness identifies no tool.
    harness_tool_id: str = ""
    #: KAS said this request is an organisation's ``ask``: its ``_meta.kiro.consent``
    #: names a ``matchedRule`` of effect ``ask`` under scope ``organization`` or
    #: ``administration`` (``permission_requests.kas_managed_ask``). Engine-written,
    #: like ``harness_tool_id``; False on every other harness.
    kas_managed_ask: bool = False
    #: KAS's folder round of a shell call, read as a listing (``kas_folder_round``).
    folder_round: bool = False
    #: The kiro-cli read built-in (``fs_read``, ``web_fetch``, ...) a claude
    #: permission request is for, mapped from the ``_meta.claudeCode.toolName``
    #: claude-agent-acp stamped on the preceding ``tool_call`` frame. Set only on
    #: a permission event and only from that cached stamp; empty on every other
    #: backend and for every other tool.
    harness_builtin_tool: str = ""
    #: The DeepSeek Harness tool a permission request is for (``read``, ``bash``),
    #: as the preceding ``tool_call`` frame stated it in ``title``. Set only on a
    #: deepseek permission event, only from that cached name, and empty when a
    #: second ``tool_call`` frame named the same id differently in the turn; empty
    #: on every other backend.
    deepseek_tool_name: str = ""
    #: claude-agent-acp's ``_meta.claudeCode.toolName`` on a call or refinement.
    #: Includes built-in names so a directive selector can distinguish an
    #: explicit tool name from an absent stamp. Empty on other backends.
    claude_mcp_tool_name: str = ""
    #: Why a DeepSeek Harness READ_ONLY turn refuses this request outright: its
    #: launch did not prove stock dsh registers the read tools. Set only on a
    #: deepseek permission event; empty once proved and on every other backend.
    deepseek_read_only_issue: str = ""
    #: Why a Side Chat READ_ONLY turn refuses this request before any gate tier
    #: could approve it. Set only on a Strands side session's event, for every call
    #: that is not the harness's own proven file read; empty everywhere else.
    side_read_only_refusal: str = ""
    # Diff content block fields — authoritative before/after text from kiro-cli
    # for write tools. Used by chat_runner to derive the "before" snapshot
    # without a racy disk read (the write has already landed by the time the
    # event is processed). ``diff_old_text`` is None when no diff block was
    # present (fallback to disk read); empty string means "file was created"
    # (no previous content). ``diff_path`` is the path from the content block.
    diff_old_text: str | None = None
    diff_path: str = ""
    #: The argument naming a ``read`` call's file, on a harness whose read tool has one
    #: (``acp.read_path_arg``); empty everywhere else.
    read_path_arg: str = ""
    #: The typed status carried by an ``EVENT_STRUCTURED_STATUS`` event, and
    #: attached to a tool-stall ``EVENT_COMPLETE`` when the watchdog classified
    #: the stall (``wait_reason=waiting_input``, ``safe_retry``). ``None`` on
    #: every other event. Populated ONLY by the execution layer — never from a
    #: text chunk — so a consumer may trust ``wait_reason`` without re-checking
    #: provenance.
    status: "StructuredStatus | None" = None

    @property
    def shell_command(self) -> str | None:
        """The raw shell command for a shell tool call, else None.

        ``title`` for a shell tool may be an LLM-authored ``description``
        rather than the literal command (``select_tool_title`` prefers
        ``description``), so security gates must evaluate THIS instead of the
        title. Returns None for non-shell tools or when no command can be
        recovered — in the latter case the caller must fall back to
        deny-by-default (``is_shell`` with an unrecoverable command must NOT be
        gated on the untrusted title alone; see ``HookManager.on_tool_call``).

        The command is recovered from two shapes because different event kinds
        populate different fields:
        - ``raw_tool_params`` dict (tool_call / tool_call_update events), or
        - ``tool_input`` JSON string (permission_request events, where the ACP
          ``toolCall`` params are resolved into ``tool_input`` and
          ``raw_tool_params`` is NOT set — this is the dashboard's primary
          gate path, so the fallback is load-bearing, not a nicety).

        Two parameter shapes are recognized within each source:
        - Bash-style: a literal ``command`` string — returned verbatim.
        - Structured AWS CLI (kiro-cli ``use_aws``): ``service_name`` +
          ``operation_name`` (+ ``parameters``/``positional_args``). kiro-cli
          reports ``use_aws`` with the shell tool kind, so without this shape
          the deny-by-default backstop in ``HookManager.on_tool_call`` rejects
          EVERY ``use_aws`` call ("shell command could not be verified"), which
          breaks SSM outright for kiro-backend users. The
          structured fields are the ground truth of what executes (kiro-cli
          builds the CLI invocation from them, never from the display title),
          so synthesizing ``aws <service> <operation> …`` gives the gate real
          bytes to evaluate: destructive subcommands still match the built-in
          deny globs (``*delete-stack*``), and shell payloads embedded in
          parameters (e.g. ``ssm send-command`` ``commands``) are scanned by
          the sensitive-path / exfiltration checks via the serialized tail.
        """
        if not self.is_shell:
            return None
        if isinstance(self.raw_tool_params, dict):
            cmd = _command_from_tool_params(self.raw_tool_params)
            if cmd:
                return cmd
        # Fallback: recover the command from the tool_input JSON payload.
        if self.tool_input:
            try:
                parsed = json.loads(self.tool_input)
            except (ValueError, TypeError):
                return None
            if isinstance(parsed, dict):
                cmd = _command_from_tool_params(parsed)
                if cmd:
                    return cmd
        return None

    @property
    def stated_command(self) -> str:
        """The script of :attr:`stated_commands`, or ``""``."""
        return self.stated_commands[0] if self.stated_commands else ""

    def judge_as_stated_command(self) -> None:
        """Go on as the shell call it is, once a rule refused its command: the card and the
        record then read the command, as :attr:`stated_input` shows it."""
        if not self.stated_input:
            return
        self.judged_as = replace(self)
        self.title = str(json.loads(self.stated_input)["command"])
        self.tool_input = self.stated_input
        self.tool_kind, self.is_shell = "execute", True

    @property
    def path_scope_trusted(self) -> bool:
        """True when a file grant may be keyed on this event's tool and path.

        A path grant (``trust_patterns.path_trust_target``) binds a built-in tool
        name to the path in its arguments, so both must come from the harness's
        own ``tool_call`` frame: the params from the cache (``raw_params_trusted``,
        never the permission payload's inline copy), the built-in identity from the
        cache (``mcp_identity_trusted`` with no server), and a resolved not-shell
        classification.
        """
        return (
            self.raw_params_trusted
            and self.mcp_identity_trusted
            and self.shell_classified
            and not self.is_shell
            and not self.folder_round
            and not self.mcp_server_name
            and isinstance(self.raw_tool_params, dict)
        )

    @property
    def child_low_fidelity(self) -> bool:
        """True for a backend-subagent event whose SECURITY context is absent.

        Gates every auto-approve path for runtime-routed child permission
        requests. ``tool_input`` alone is NOT fidelity: an edit refinement can
        cache a rendered diff string without ``raw_tool_params``, leaving the
        path-scope checks blind while a truthy ``tool_input`` suggests
        otherwise. Nor is a bare ``raw_tool_params`` dict: the permission
        frame's inline ``toolCall.input`` fallback is agent-authored, and a
        shell-cache MISS defaults ``is_shell`` to False — trusting either
        would let a benign inline dict on a shell tool masquerade as full
        context. Fidelity therefore requires PROVENANCE: params resolved from
        the tool_call cache (``raw_params_trusted``), a resolved shell
        classification (``shell_classified``), and — for a shell tool — a
        recoverable command string. Non-child events are never low-fidelity
        (their caches are slot-owned and complete by construction).
        """
        if not self.sub_session_id:
            return False
        if not self.raw_params_trusted or not isinstance(self.raw_tool_params, dict):
            return True
        if not self.shell_classified:
            return True
        if self.is_shell and not self.shell_command:
            return True
        return False

    @property
    def child_mcp_identity_trusted(self) -> bool:
        """True for a child MCP event whose IDENTITY is verified even when its
        arguments are not.

        ``child_low_fidelity`` conflates two independent provenances: the tool's
        identity and its arguments. A remote (HTTP) MCP server's ``tool_call``
        frame legitimately streams an empty ``rawInput``, so the params cache
        stays empty and every such child permission request is low-fidelity —
        yet the ``_meta.kiro`` server/tool identity from that same frame DID
        reach the caches and is non-model-authored. This property isolates that
        verified-identity half so two kinds of grant can honor it: UNCONDITIONAL
        grant paths — ones whose approve decision consumes no agent-authored
        event data (``parent_policy=auto``, per-source auto-approve, an app's
        scoped grant; Trust and YOLO need neither half, see
        ``child_unconditional_grant_eligible``) — and IDENTITY-KEYED matching
        paths, whose matched input is this same verified identity and nothing else (the
        TrustDropdown's non-shell grant via ``approval_command``, the hook
        gate's app-own-server grant, and an ``auto_approve_tools`` pattern
        matched against ``@server/tool`` — the hook reports these with
        ``ToolHookResult.identity_grant``). Every matching path whose input the
        agent CAN author — the title, the payload's ``kind``, inline params,
        trust-reads over a command — stays gated on the composite
        ``child_low_fidelity``: a forged title must never satisfy them.

        Requirements, each fail-closed on its cache: a child origin
        (``sub_session_id``), no RESOLVED shell classification to the contrary
        (``not is_shell`` — a frame whose ``kind`` resolved to execute cached
        True, and its deny gates need the command bytes this event lacks; the
        kiro-cli transport identity must never waive that. The one exception
        is not a waiver but a different classification: codex-acp emits its
        MCP calls through its shell builder, so a frame carrying the
        adapter-authored ``_meta.is_mcp_tool_call`` marker is classified as
        MCP by ``_dispatch.classify_tool_call`` and never caches shell in the
        first place — its ``server``/``tool`` pair is what the adapter
        resolved, not model text), the canonical
        ``mcp_server_name`` + ``tool_name`` pair recovered from the tool_call
        cache (empty on a miss, and populated only for genuinely MCP-served
        tools — a host shell/builtin can never carry a server name), and the
        explicit ``mcp_identity_trusted`` provenance flag set by the trusted
        population sites — non-emptiness alone is NOT proof of provenance, so
        an identity pair written by any future inline/agent-authored fallback
        stays untrusted until that site earns the flag.

        ``shell_classified`` is deliberately NOT required: a backend may omit
        ``kind`` on its MCP tool_call frames, leaving the shell cache
        unwritten. The trusted transport identity is itself proof the call is
        MCP-served and therefore not a host shell command — but that proof
        stays confined to THIS identity-only property. Minting a resolved
        ``shell_classified`` from it instead would flip ``child_low_fidelity``
        to False and un-gate the content-matching auto-approve paths, letting
        a kindless mutating call with a read-looking, agent-authored title
        auto-approve without a prompt. A non-child event returns False:
        parents never need the split.
        """
        return bool(
            self.sub_session_id
            and not self.is_shell
            and self.mcp_identity_trusted
            and self.mcp_server_name
            and self.tool_name
        )

    @property
    def child_unconditional_grant_eligible(self) -> bool:
        """True when an UNCONDITIONAL grant that is not Trust or YOLO may honor this event.

        An unconditional grant is one whose approve decision consumes no
        agent-authored event data. A chat's or job's Trust and a YOLO (the
        ``--approval yolo`` override included) answer every child request, one
        with neither its arguments nor a verified identity too, so they do not
        ask this; the audit row marks such a call ``unverified_child``. The
        others ask it: an app's scoped grant, the native-crew rung,
        ``parent_policy=auto`` with no mode behind it, per-source auto-approve,
        an app turn's ``auto``. Each of those is eligible when the event has full
        fidelity (``not child_low_fidelity``) OR its canonical MCP identity is
        verified (``child_mcp_identity_trusted``) — for the latter only the
        ARGUMENTS remain unverified, which the grant never reads (the same
        blindness the interactive card has; the identity split changes WHO
        approves, not what any gate can scan). Matching paths whose input the
        agent can author — the title, the payload's ``kind``, inline params,
        trust-reads over a command, the 'reads' classification — must stay
        gated on the composite ``child_low_fidelity`` instead: a forged title
        must never satisfy them. A matching path keyed on the verified identity
        alone (see ``child_mcp_identity_trusted``) may read this property too:
        the dashboard's TrustDropdown match gates on it, because its key is that
        identity and the admission condition is this same boolean. Non-child
        events are always eligible (never low-fidelity).
        """
        return not self.child_low_fidelity or self.child_mcp_identity_trusted


@dataclass
class AcpPromptStats:
    """Stats from the last ACP prompt."""

    event_count: int = 0
    text_chunks: int = 0
    tool_calls: list[tuple[str, str]] = field(default_factory=list)
    context_pct: float = 0.0
    # Raw token counts from the adapter's usage_update {used, size}. context_pct
    # is derived as used/size*100, but the dashboard token TEXT must use the
    # real served window (size) — re-deriving it on the frontend from the model
    # id (e.g. assuming 1M for "[1m]") can disagree with the window the adapter
    # actually divided by, inflating the displayed "X / Y tokens". 0 = unknown.
    context_used_tokens: int = 0
    context_window_tokens: int = 0
    # True once a real ``usage_update {used, size}`` has set the token counts
    # above. When set, those counts (and the ``context_pct`` derived from them)
    # are AUTHORITATIVE: kiro's separately-streamed ``_kiro.dev/metadata``
    # ``contextUsagePercentage`` must NOT overwrite ``context_pct`` (it can
    # disagree with used/size — measuring a different window — which would make
    # the dashboard show a headline % inconsistent with the "used / total"
    # token text). Also gates the pct-only ``_backfill_context_window`` so a
    # registry-derived window never clobbers real served counts. Defaults False
    # and re-inits per turn, carried across turns alongside the counts.
    context_tokens_from_usage: bool = False
    # Per-turn billing credits summed from kiro's _kiro.dev/metadata
    # meteringUsage (unit="credit"). 0 for providers that bill in tokens.
    credits: float = 0.0
    # Per-turn token counts from the PromptResponse (the claude-agent-acp
    # adapter reports them there; kiro-cli's response carries none, so these
    # stay 0 on the kiro path). Accumulated like ``credits``; reset per turn
    # by ``carry_over()``.
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # Per-turn cost delta in USD, derived from the adapter's session-cumulative
    # ``usage_update.cost.amount`` via ``apply_cost_cumulative``. Reset per turn
    # by ``carry_over()``.
    cost_usd: float = 0.0
    # Last seen session-cumulative cost — the baseline the next reading is
    # delta'd against. SESSION state: survives ``carry_over()`` like the
    # context fields, or every turn would re-bill the whole session's spend.
    cost_session_usd: float = 0.0
    # The ACP session ``cost_session_usd`` was measured on. Lets a restore of
    # that SAME session keep the baseline (see ``restore_cost_session``).
    cost_baseline_sid: str = ""
    # True while the adapter's counter holds spend Crew never saw: a restored
    # session's ledger is brought back from the harness's own transcript, so
    # its first reading includes everything billed before this process. The
    # next reading is adopted as the baseline and bills nothing.
    cost_baseline_unknown: bool = False
    # True while ``context_pct`` reads 0.0 only because a compaction dropped the
    # counts and no fresh telemetry has re-derived them. Distinguishes "the
    # transcript is empty" from "the transcript's size is unknown" — the two are
    # indistinguishable by value, and a consumer that reads the second as the
    # first sees a session that just hit its context ceiling as brand new.
    # Cleared the moment a real percentage or usage_update lands.
    context_pct_unknown: bool = False
    # The structured refusal this turn's metadata reported, if any. Written by
    # the ``_kiro.dev/metadata`` tracker when the notification carries a
    # ``refusal`` payload (``ACP_BACKENDS_STRUCTURED_REFUSAL``), read by the
    # ``EVENT_COMPLETE`` builder to fold onto the terminal. PER-TURN: the
    # notification precedes the terminal by milliseconds and describes only
    # this turn, so ``carry_over()`` drops it -- a refusal that survived into
    # the next turn would brand an ordinary answer as declined.
    refusal: "RefusalInfo | None" = None
    # The KAS engine's own measurement of this turn (``kas_profile`` module): the
    # context breakdown and time to first token. PER-TURN, dropped by
    # ``carry_over()``, so a replayed or late frame cannot reach a later turn.
    kas_profile: "dict[str, Any] | None" = None
    # The context-window occupancy, in tokens, after each model call this turn,
    # kept as a running sum, the number of readings and the first reading (see
    # ``note_metadata_frame``). Fixed size however many calls the turn makes.
    # PER-TURN: ``carry_over()`` drops all three.
    call_context_sum: int = 0
    call_readings: int = 0
    first_call_reading: int = 0
    # Credit entries the turn's ``meteringUsage`` listed. kiro-cli lists one per
    # model call, which is how ``to_turn_usage`` tells a reading that belongs to
    # no call (the frame sent when a session opens) from one that does.
    # PER-TURN like ``credits``.
    metered_calls: int = 0
    # The backend request ids a KAS ``turn_completion`` frame listed. ASSIGNED
    # per frame like ``credits`` (a replayed frame lists the same ids), and
    # PER-TURN: ``carry_over()`` drops them.
    request_ids: tuple[str, ...] = ()
    # The frame's entries ``request_ids`` does not carry; assigned with it.
    request_ids_dropped: int = 0
    # See ``TurnUsage.unbilled_answers``. PER-TURN.
    unbilled_answers: int = 0
    # The model Claude Code's last answer came from, ``""`` when it gave no usable name and
    # None when it said nothing of one (``parse_usage_model``). PER-TURN.
    answered_by: str | None = None
    thinking_chunks: int = 0  # PER-TURN

    def carry_over(self) -> "AcpPromptStats":
        """Return fresh per-turn stats carrying this turn's context state.

        Event/tool/credit counters are per-turn and start at zero; the context
        state describes the SESSION and must survive the re-init, or every turn
        boundary would re-report an empty context.
        """
        return AcpPromptStats(
            context_pct=self.context_pct,
            context_used_tokens=self.context_used_tokens,
            context_window_tokens=self.context_window_tokens,
            context_tokens_from_usage=self.context_tokens_from_usage,
            context_pct_unknown=self.context_pct_unknown,
            cost_session_usd=self.cost_session_usd,
            cost_baseline_sid=self.cost_baseline_sid,
            cost_baseline_unknown=self.cost_baseline_unknown,
        )

    def reset_context_state(self) -> None:
        """Drop ALL context state when the runtime is re-bound to a new session.

        The inverse commitment of :meth:`carry_over`: that method preserves the
        context fields because they describe the SESSION — which is exactly why
        they must NOT survive a warm-pool handoff, where the runtime outlives
        whatever it did before the re-bind. Stale stats handed to a new chat
        make ``check_context_usage`` fire compaction on an empty conversation.

        Everything returns to dataclass defaults, window included: a handoff
        may re-apply a different model post-claim, and a window measured before
        the re-bind has no claim to describe the next session.

        ``context_pct_unknown`` deliberately resets to ``False``, NOT ``True``:
        the claimed runtime serves a fresh, never-prompted ``session/new``, so
        "confirmed empty" is the accurate reading. Flagging it unknown would
        collide with the flag's existing meaning — "the backend compacted this
        session in place" — which the background-session recycle decision reads
        as a recycle-now signal (``pct == 0.0 and unknown``); a just-claimed
        provider must not match that predicate.
        """
        self.context_pct = 0.0
        self.context_used_tokens = 0
        self.context_window_tokens = 0
        self.context_tokens_from_usage = False
        self.context_pct_unknown = False
        # The adapter's cumulative cost counter belongs to the OLD session; the
        # fresh session/new starts it at zero, so a kept baseline would
        # under-count the first turns (any new reading below the stale baseline
        # only survives via the monotonic reset guard).
        self.cost_session_usd = 0.0
        self.cost_baseline_unknown = False

    def note_pct_reported(self) -> None:
        """Mark ``context_pct`` as backed by real telemetry.

        Called wherever a percentage or usage_update is applied, so a zero that
        follows a compaction stops reading as "unknown" once the backend says
        what the compacted transcript actually costs.
        """
        self.context_pct_unknown = False

    def terminal_refusal(self, stop_reason: str) -> tuple[str, "RefusalInfo | None"]:
        """Fold this turn's refusal evidence onto a terminal's stop reason.

        A structured refusal recorded from metadata wins: the terminal's own
        reason is unreliable there (Kiro reports ``end_turn`` after streaming
        the canned explanation as text), so the reason is rewritten to
        ``STOP_REASON_REFUSAL`` and the payload attached. Every other reason --
        including a bare ``refusal`` (Anthropic's spelling, passed through by
        every harness) -- is returned untouched with ``None``: the dashboard's
        refusal branch keys on the stop reason, and its card renders ``None``
        as the field-less card, so a payload with nothing in it would add
        nothing.
        """
        if self.refusal is not None:
            return STOP_REASON_REFUSAL, self.refusal
        return stop_reason, None

    def begin_cost_session(self, session_id: str) -> None:
        """Start the cost baseline for a session this process just created.

        A ``session/new`` opens a fresh ledger in the adapter, so its counter
        starts at zero and every later reading is spend Crew can see.
        """
        self.cost_session_usd = 0.0
        self.cost_baseline_sid = session_id or ""
        self.cost_baseline_unknown = False

    def restore_cost_session(self, session_id: str) -> None:
        """Set the cost baseline for a session restored by load or resume.

        The claude harness restores a resumed session's cost ledger from its
        own transcript, so the counter does NOT restart at zero: it carries the
        session's whole lifetime spend. A baseline measured on this same session
        (the adapter process restarted under a live client) still describes
        that ledger and is kept. A fresh handle in the same process starts from
        the last reading this process saw (``cost_last_seen``). A session never
        measured here -- after a gateway restart, or on a different session --
        has no baseline, so the next reading is adopted instead of billed.
        """
        sid = session_id or ""
        if sid and sid == self.cost_baseline_sid and not self.cost_baseline_unknown:
            return
        seen = last_seen_cost(sid)
        self.cost_session_usd = seen or 0.0
        self.cost_baseline_sid = sid
        self.cost_baseline_unknown = seen is None

    def apply_cost_cumulative(self, cumulative: float) -> None:
        """Fold a session-cumulative cost reading into the per-turn delta.

        The adapter reports cost as a running session total, so the per-turn
        figure is the movement since the last reading. Two readings carry spend
        Crew cannot attribute, and both bill nothing and rebase:

        - the first reading after ``restore_cost_session`` found no usable
          baseline: it includes spend billed before this process;
        - a reading BELOW the stored baseline: the ledger was restored to a
          total Crew never saw, so taking it whole would re-bill the lifetime.

        Under-counting one turn is bounded; re-billing a session's lifetime is
        not. Each case logs a WARNING so a gap in the usage rows explains
        itself. The caller validates the value (finite, non-negative) at the
        ``parse_usage_cost`` chokepoint.
        """
        if self.cost_baseline_unknown:
            logger.warning(
                "cost baseline unknown for restored session %s: adopting "
                "cumulative $%.6f as the baseline; this reading bills $0 "
                "(%d measured sessions dropped at the cache cap so far)",
                self.cost_baseline_sid or "(unknown)",
                cumulative,
                evicted_count(),
            )
            self.cost_baseline_unknown = False
            self.cost_session_usd = cumulative
            note_cost_reading(self.cost_baseline_sid, cumulative)
            return
        delta = cumulative - self.cost_session_usd
        if delta < 0:
            logger.warning(
                "cost cumulative for session %s fell from $%.6f to $%.6f: "
                "rebasing; this reading bills $0",
                self.cost_baseline_sid or "(unknown)",
                self.cost_session_usd,
                cumulative,
            )
            delta = 0.0
        self.cost_usd += delta
        self.cost_session_usd = cumulative
        note_cost_reading(self.cost_baseline_sid, cumulative)

    def apply_prompt_token_usage(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int,
        cache_write_tokens: int,
    ) -> None:
        """Accumulate the PromptResponse's turn-scoped token counts.

        Accumulated (not assigned) to mirror ``credits``: the counters are
        per-turn and ``carry_over()`` zeroes them at the turn boundary, so a
        turn that sees one response reads identically either way, and one that
        sees several sums them. Callers validate at the
        ``parse_prompt_token_usage`` chokepoint.
        """
        self.input_tokens += int(input_tokens)
        self.output_tokens += int(output_tokens)
        self.cache_read_tokens += int(cache_read_tokens)
        self.cache_write_tokens += int(cache_write_tokens)

    def note_metadata_frame(self, pct: float | None, metering: object) -> None:
        """Record what one ``_kiro.dev/metadata`` frame says about the turn's calls.

        kiro-cli sends one frame after every model call, carrying the
        ``contextUsagePercentage`` that call left, and closes the turn with a
        frame whose ``meteringUsage`` lists one credit entry per call and
        repeats the last percentage. So a frame with metering is counted by its
        credit entries and its percentage is not recorded a second time; any
        other frame records one call's context in tokens.

        ``pct`` is the caller's sanitized percentage, ``None`` when the frame had
        none. A reading needs a known window, so with the window unknown the
        turn still counts its metered calls but sums no context. A real
        ``usage_update`` makes the meter authoritative and the percentage is not
        applied, so nothing is recorded from it either. Shared by the
        ``AcpClient`` and ``AcpSessionHandle`` metadata trackers, called after
        the percentage has been applied, so the two paths cannot drift.
        """
        if isinstance(metering, list):
            self.metered_calls += sum(
                1 for entry in metering if isinstance(entry, dict) and entry.get("unit") == "credit"
            )
            return
        if pct is None or self.context_tokens_from_usage:
            return
        if self.context_window_tokens > 0:
            reading = round(self.context_window_tokens * pct / 100.0)
            if self.call_readings == 0:
                self.first_call_reading = reading
            self.call_context_sum += reading
            self.call_readings += 1

    def to_turn_usage(self) -> "TurnUsage":
        """One ``TurnUsage`` carrying every billing dimension this turn filled.

        The single source of truth for stats → event conversion: every
        ``EVENT_COMPLETE`` construction site uses this instead of hand-filling
        fields, so a backend that bills in cost/tokens (the claude seam) and
        one that bills in credits (kiro) both surface whatever they reported.
        A backend that sends neither cost, token counts nor per-call metadata
        leaves those dimensions at their zero defaults, so the result is
        byte-identical to ``TurnUsage(credits=...)`` (harness parity).

        The model-call count and context sum come from ``note_metadata_frame``.
        A turn that recorded exactly one reading more than it metered calls
        leaves out its first reading: that is the frame a session sends when it
        opens, which arrives ahead of the first call and measures no call. Any
        other mismatch keeps every reading, and so does a turn whose metering
        frame never arrived (a cancelled first turn whose frame missed the
        bounded read after its answer then counts the session-open reading). A
        turn that compacts mid-way records kiro-cli's post-compaction report
        like a call's reading, so its sum is approximate.
        """
        context_sum = self.call_context_sum
        readings = self.call_readings
        if self.metered_calls and readings == self.metered_calls + 1:
            context_sum -= self.first_call_reading
            readings -= 1
        return TurnUsage(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            # Anthropic's "cache write" is a cache-creation charge.
            cache_creation_tokens=self.cache_write_tokens,
            cost_usd=self.cost_usd,
            credits=self.credits,
            num_turns=self.metered_calls or readings,
            context_sum_tokens=context_sum,
            request_ids=self.request_ids,
            request_ids_dropped=self.request_ids_dropped,
            unbilled_answers=self.unbilled_answers,
        )

    @staticmethod
    def sanitize_pct(value: object) -> float | None:
        """Coerce a raw context-usage percentage to a real [0, 100] float.

        Both the kiro-cli ``contextUsagePercentage`` and the KAS
        ``usagePercentage`` fields feed this. Returns ``None`` for a missing or
        unparseable value (the caller leaves the meter untouched). A malformed
        number (NaN, ±inf, or a huge finite like 1e308) is clamped — NaN via its
        self-inequality — so ``context_pct`` is always valid JSON and never
        overflows the downstream ``round(win * pct / 100)``.
        """
        if value is None:
            return None
        try:
            pct = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            # OverflowError: a JSON integer beyond float range — malformed
            # telemetry must degrade to "absent", never abort the active turn.
            return None
        return 0.0 if pct != pct else min(max(pct, 0.0), 100.0)

    def backfill_context_window(self, pct: float, model_id: str) -> None:
        """Derive window/used tokens from the model registry when only a
        percentage is available.

        kiro-cli 2.10+ metadata and KAS ``context_usage`` both give a percentage
        with no ``usage_update {used, size}``. Shared by the AcpClient and
        AcpSessionHandle paths so both report the same context-meter token
        counts. No-op once a real usage_update has
        set authoritative counts. ``model_id`` is the caller's resolved id (the
        kiro-agent ``currentModelId``, else the user-picked alias). Resolves the
        window through ``model_registry.model_window`` (operator window > kiro-list
        cache > registry > heuristic) and only backfills a KNOWN window, leaving 0 for a
        genuinely-unknown model so the frontend's own authoritative window drives
        the meter. A real ``usage_update.size`` always wins. A surviving
        ``context_window_tokens`` (e.g. kept across a compaction reset — the
        model did not change) outranks the registry, since the served size can
        differ from the static entry.
        """
        if self.context_tokens_from_usage:
            return  # a real usage_update already set authoritative counts
        win = self.context_window_tokens
        if not win or win <= 0:
            if not model_id:
                return
            # Deferred import: model_registry is a leaf module, but importing it
            # at module scope would drag it into the very early types import.
            from kiro_crew import model_registry

            if not model_registry.has_known_window(model_id):
                return
            reg_win = model_registry.model_window(model_id)
            if not reg_win or reg_win <= 0:
                return
            win = int(reg_win)
            self.context_window_tokens = win
        # sanitize_pct already clamps live telemetry, but a caller may pass a raw
        # pct here; guard the multiply so a stray NaN/inf can never overflow.
        safe_pct = 0.0 if pct != pct else min(max(pct, 0.0), 100.0)
        self.context_used_tokens = round(win * safe_pct / 100.0)

    def reset_after_compaction(self) -> None:
        """Drop the usage counts after a successful compaction.

        The compacted transcript's true size is unknown until the next turn's
        telemetry reports it, and the pre-compaction counts no longer describe
        the session. Keeping them would re-broadcast a stale meter, and —
        worse — a stale ``context_tokens_from_usage=True`` gates
        ``_track_metadata`` / ``_backfill_context_window``, so even a fresh
        post-compaction metadata percentage could never correct it. The window
        is kept: the model did not change, so the served window still holds.

        The zeroed ``context_pct`` is flagged unknown, not empty: a consumer
        that recycles or compacts on a threshold would otherwise read a session
        sitting at its ceiling as freshly started and leave it in place, paying
        the backend's own auto-compaction over and over.
        """
        self.context_tokens_from_usage = False
        self.context_used_tokens = 0
        self.context_pct = 0.0
        self.context_pct_unknown = True

    def rebase_to_window(self, window_tokens: int) -> None:
        """Re-anchor the token stats to a new model's context window.

        Called after a mid-session ``session/set_model``: the previous model's
        window no longer describes the session, and ``context_tokens_from_usage``
        must drop so the next metadata percentage can re-derive against the new
        model (a stale True gates ``_backfill_context_window`` forever when the
        new model streams only ``contextUsagePercentage``). ``context_used_tokens``
        is kept — the transcript is unchanged and token counts are roughly
        model-independent — and ``context_pct`` is recomputed against the new
        window when it is known. Pass 0 for an unknown window: window AND pct
        zero out (the old model's pct must not ship in the reset broadcast),
        so downstream consumers fall back to their own model-derived value
        until the next turn's telemetry re-derives real numbers.
        """
        self.context_tokens_from_usage = False
        if window_tokens and window_tokens > 0:
            self.context_window_tokens = int(window_tokens)
            if self.context_used_tokens > 0:
                pct = self.context_used_tokens / window_tokens * 100.0
                self.context_pct = round(min(max(pct, 0.0), 100.0), 1)
        else:
            self.context_window_tokens = 0
            self.context_pct = 0.0


# The structured-status extension lives in its own module; this path stays the
# import path for every name it defines.
from kiro_crew.acp.types_status import (  # noqa: E402,F401 - re-exported for importers
    _STATUS_BOOL_FIELDS,
    _STATUS_STR_FIELDS,
    _STATUS_STR_MAX,
    PROGRESS_SOURCE_CHECKPOINT,
    PROGRESS_SOURCE_PROCESS_EVIDENCE,
    PROGRESS_SOURCE_STREAM_EVENT,
    PROGRESS_SOURCE_TOOL_OUTPUT,
    STATUS_EXTENSION_KEY,
    STATUS_EXTENSION_VERSION,
    STATUS_ORIGIN_EXECUTION_LAYER,
    STATUS_ORIGIN_LIVENESS_ORACLE,
    STATUS_PHASE_RECOVERING,
    STATUS_PHASE_RUNNING,
    STATUS_PHASE_STARTING,
    STATUS_PHASE_WAITING,
    STATUS_PHASES,
    WAIT_REASON_CHILDREN,
    WAIT_REASON_DEPENDENCY,
    WAIT_REASON_INPUT,
    WAIT_REASON_PERMISSION,
    WAIT_REASON_RETRY,
    WAIT_REASONS,
    StructuredStatus,
)
