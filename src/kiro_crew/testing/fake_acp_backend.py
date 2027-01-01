#!/usr/bin/env python3
"""Fake ACP model backend for offline E2E testing and demos.

Speaks the minimal subset of the Agent Client Protocol (JSON-RPC 2.0 over
newline-delimited stdio) that ``kiro_crew.acp.client.AcpClient`` drives:

    initialize        -> {protocolVersion, agentCapabilities: {loadSession: false}}
    session/new       -> {sessionId}
    session/set_mode  -> {}   (host awaits it; reply so the handshake never blocks)
    session/set_model -> {}
    session/prompt    -> stream update(s), then {stopReason: "end_turn"}

Spawned as KAS (Kiro Crew's own engine argv, ``... --transport=stdio ...``, through
the launcher ``kiro_crew.testing.fake_kas_engine`` lays down; or the kiro-cli relay's
``acp --agent-engine v3 ...``) it also reports every
managed MCP server the host declared -- the session-level ``mcpServers`` array
and the active ``_meta.kiro.customAgents`` entry's ``mcpServers`` block -- as
``connected`` through ``_kiro/mcp/status`` plus ``_kiro/tools/didChange``,
after ``session/new`` and again after ``session/set_mode``. The KAS harness
holds the first prompt behind that readiness barrier, and a relay that never
reports leaves every KAS-routed session (crew-member DMs by default) timing out
before its first turn. Each entry carries ``_meta.kiro.resource.source.origin =
client`` and a one-tool catalog, the two facts the barrier reads as "this
session's own server is reachable". After ``session/set_mode`` the relay also
sends the session's ``model`` select (``_report_model_select``), which the host
waits for on the bundle route before a new session's first prompt. The plain
kiro-cli spawn (no engine flag) sends none of this, exactly like kiro-cli v2.

Prompt-driven behaviour on ``session/prompt`` (the reply is always sent last):

* Default text -> stream one ``agent_message_chunk`` (the canned reply).
* A session-naming prompt (opens with ``NAMING_PROMPT_OPENING``) -> stream
  ``SKIP``, so the host titles the session from its first-message fallback.
* ``[[TOOL]]`` in the prompt -> also emit a ``tool_call`` + ``tool_call_update``
  (no permission). Exercises the tool-card UI and is deterministic headless:
  kiro-cli likewise emits tool calls that never raise ``session/request_permission``
  for pre-approved tools. The emitted ``rawInput`` carries the reserved purpose
  argument under its camelCase spelling (see ``_TOOL_PURPOSE``), so the pill's
  concise-label path is covered by the harness.
* ``[[BROWSER]]`` in the prompt -> emit a ``browser`` MCP tool call
  (``_meta.kiro`` names ``kirocrew-core`` / ``browser``, the identity the live
  browser card keys its turn on) plus its completed update. The fake drives no
  browser itself: a smoke test posts the real ops to ``/api/browser/op`` for the
  same slot while a ``[[SLOW_HOLD:...]]`` keeps the turn open, and the card in
  the transcript shows the stream exactly as a real turn would.
* ``[[MCP_CALL:<json>]]`` at the start of a line, ``<json>`` being
  ``{"server": ..., "tool": ..., "arguments": {...}}`` -> really call that tool: start
  the server the session was declared with (the session-level array, then the agent
  blocks) as a stdio child with its declared environment, ``initialize``, ``tools/call``,
  and emit a ``tool_call`` (``_meta.kiro`` naming the server and tool) plus its completed
  update carrying the result, as the engine does. A server that is not a stdio entry,
  or a call that fails, completes with the error as its text.
* ``[[PERMISSION]]`` in the prompt -> the ``[[TOOL]]`` sequence PLUS a
  server->client ``session/request_permission`` (to surface the approval
  modal). This is **fire-and-forget**: the fake does not gate its own
  completion on the outcome, and the host's answer is ignored. Resolving that
  permission needs the dashboard/UI, so this path is for Playwright E2E and
  live demos -- NOT the headless backend suite (a headless host has nothing to
  resolve the modal and the turn would stall).
* ``[[GATED]]`` in the prompt -> like ``[[PERMISSION]]`` but the fake WAITS for
  the host's answer (bounded by ``PERMISSION_WAIT_SECS``) and reflects it: a
  reject/cancel outcome yields ``status: "failed"`` on the tool_call_update.
  On timeout it reports ``completed``, preserving the never-block guarantee.
* ``[[ELICIT:form]]`` / ``[[ELICIT:url]]`` in the prompt -> a tool_call, then an
  MCP server's elicitation as the server->client request the launch shape would
  carry (``_kiro/mcp/elicitation`` on the KAS relay, ``elicitation/create``
  otherwise). The fake WAITS for the host's answer (bounded by
  ``PERMISSION_WAIT_SECS``) and echoes it as the reply text,
  ``ELICIT_ANSWER <json>``, so a test reads exactly what the host sent; a
  non-accept answer fails the tool call. Headless-safe: the host's drivers
  answer an elicitation themselves whenever no consumer can ask a person.
* ``[[SLOW]]`` -> stream ``SLOW_CHUNKS`` chunks with a delay, checking for a
  ``session/cancel`` between each. A cancel ends the turn early with
  ``stopReason: "cancelled"`` (the ACP soft-stop ack the host waits for).
* ``[[SLOW_NOACK]]`` -> the same slow stream but deliberately DEAF to cancel,
  so the host's ``soft_stop_budget_secs`` expires. Models an agent wedged in a
  long tool call, which is the "Stop Failed, Session Reset" path.
* ``[[SLOW_LATEACK]]`` -> honours the cancel like ``[[SLOW]]`` but winds down
  over ``SLOW_LATEACK_CHUNKS`` more chunks first. ``[[SLOW]]`` acks within one
  chunk, so the host's ``soft_pending`` state lasts ~250ms on average and a
  loaded browser can miss it entirely; the wind-down makes that state
  observable while still acking well inside the budget.
* ``[[SLOW_HOLD:<token>]]`` at the start of a line -> a cancel-aware slow
  stream that HOLDS after ``SLOW_HOLD_AFTER_CHUNKS`` chunk(s) until the file
  ``slow_hold_path($KIROCREW_FAKE_ACP_HOLD_DIR, token)`` exists, then streams
  the rest ``SLOW_HOLD_CHUNK_DELAY_SECS`` apart. A test creates that file once
  it has observed what it orders on, so an ordering across two turns is
  constructed rather than raced against ``SLOW_CHUNK_DELAY_SECS``.
  Line-anchored, so a transcript quoting the prompt (``User: [[SLOW_HOLD:...]]``,
  as the auto-title job sends it) is data and never holds. Bounded by
  ``SLOW_HOLD_WAIT_SECS``: a hold nobody releases fails the turn with a JSON-RPC
  error naming the token, an unset hold directory fails it at once, and a
  ``session/cancel`` during the hold acks with ``stopReason: "cancelled"``.
* ``[[ERROR]]`` -> reply with a JSON-RPC error instead of a result.
* ``[[MAXTOKENS]]`` / ``[[REFUSAL]]`` -> alternate terminal ``stopReason``.

With ``KIROCREW_FAKE_ACP_REPUBLISH_SECS`` set to a positive number of seconds,
the KAS relay re-sends, that often and to every open session, a
``_kiro/mcp/status`` snapshot whose servers each list
``KIROCREW_FAKE_ACP_CATALOG_TOOLS`` tools with full descriptions and input
schemas, followed by a ``config_option_update`` carrying a large select. A
real engine sends both whenever its servers or options change, idle sessions
included; this is how a load test gets those frames at a realistic size.

With ``KIROCREW_FAKE_ACP_RESUME`` set to a non-empty value (off by default, or
by launching ``kiro_crew.testing.fake_acp_backend_resume``, which sets it) the
fake can resume a session, including one a replaced process created: it
advertises ``loadSession: true``, mints ``sess_<uuid>`` ids, keeps each session
as ``<KIRO_HOME or ~/.kiro>/sessions/cli/<sid>.json`` plus a ``<sid>.jsonl`` of
its turns (the two files the host's ``session_files_resumable`` looks for on
kiro-cli; a KAS-routed spawn reads the same files in ``session/load``), and
answers ``session/load`` by replaying each turn with ``_meta.kiro.replay: true``
-- the marker the host counts for ``require_replay``. An unknown id is an error.
With it unset nothing changes: ``loadSession`` stays ``false``.

With ``KIROCREW_FAKE_ACP_SCRIPT`` naming a JSON file, a chat prompt the script
answers gets the script's reply instead of any of the above
(:mod:`kiro_crew.testing.scripted_replies` documents the file).

With ``KIROCREW_FAKE_ACP_EXPECT_HOST_TOKEN`` set (off by default), the KAS relay
spawn asks the host for its credential before it answers any ``session/prompt``,
as the engine does on a relay started with ``--auth-method client`` (the fake
asks whatever ``--auth-method`` says): it sends the connection-level
``_kiro/auth/getAccessToken`` request (no ``sessionId``, empty params) and
waits for the answer (bounded by ``PERMISSION_WAIT_SECS``). Unless the
answer's ``result.accessToken`` equals the variable's value the prompt fails with a JSON-RPC error that names the outcome
(no answer, an error, the wrong token) and never echoes a token. A plain kiro-cli
spawn (no engine flag) never sends the request, and with the variable unset
nothing changes.

With ``KIROCREW_FAKE_ACP_RATE_DIR`` naming a directory, every prompt first spends
a request limit that every fake process sharing the directory counts, and fails
with Kiro's per-user limit frame when it runs out
(:mod:`kiro_crew.testing.fake_acp_rate_limit` documents the knobs). An
interpreter that cannot import ``kiro_crew``, even from this file's own checkout,
ignores the directory.

Observing a cancel mid-turn requires reading stdin while a prompt is streaming,
so ``main()`` reads on a background thread into a queue rather than looping
read->handle. Calling ``_handle`` directly (as the unit tests do) leaves that
queue empty, every wait times out, and the default behaviour is unchanged.

Deterministic, offline, no network, no auth, stdlib-only. Reachable ONLY via
the ``KIROCREW_KIRO_BIN`` override (the provider stays ``acp``); it is never
selectable from a real gateway. Run standalone as
``python -m kiro_crew.testing.fake_acp_backend`` (the pytest harness and the
live-test harness both point ``KIROCREW_KIRO_BIN`` at a launcher that runs it).
``AcpClient`` invokes it as ``<launcher> acp [--agent NAME ...]`` -- argv is
ignored on that path and the protocol is driven entirely over stdio. The
``--version`` and ``whoami`` (with any flags) commands return deterministic
success so the offline gateway exercises the same first-run readiness gate as
production, and ``chat --list-models`` prints a fixed catalog so the
dashboard's model picker (``/api/models``) has rows to show instead of a 503
for a silent child.
"""

from __future__ import annotations

import itertools
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable

PROTOCOL_VERSION = "2025-08-22"

# Stable, searchable marker the send->assert test asserts on. Kept distinctive
# so a real backend's output could never masquerade as this fake's reply.
REPLY_TEXT = "pong from the fake ACP backend"
# The opening sentence of every session-naming prompt (the dashboard title, its
# refresh, the Slack/Telegram conversation name). A copy of
# ``kiro_crew.label_guard.NAMING_PROMPT_OPENING``, not an import: this module is
# exec'd by its shebang and stays stdlib-only at import time. A unit test pins
# the two equal.
NAMING_PROMPT_OPENING = "You are a session naming agent."
# The whole reply to a naming prompt. ``SKIP`` is the control word every naming
# prompt teaches for "not nameable yet", so the host keeps its own fallback --
# the truncated first user message -- instead of storing ``REPLY_TEXT`` as the
# session title.
NAMING_REPLY_TEXT = "SKIP"
FAKE_VERSION = "kiro-cli fake-e2e"
FAKE_IDENTITY = "fake-e2e-user"

# The catalog ``chat --list-models --format json`` prints. Shaped like the real
# CLI's payload (``{"models": [{model_name, model_id, description,
# context_window_tokens}]}``) because ``api_models`` rejects anything else with
# a 503, and every row names a model this fake will happily "run": it answers
# every prompt the same way whatever model the picker selects. Two rows so the
# picker has something to switch between.
FAKE_MODEL_CATALOG: dict[str, Any] = {
    "models": [
        {
            "model_name": "fake-model-fast",
            "model_id": "fake-model-fast",
            "description": "Fake e2e model (fast)",
            "context_window_tokens": 200_000,
        },
        {
            "model_name": "fake-model-large",
            "model_id": "fake-model-large",
            "description": "Fake e2e model (large context)",
            "context_window_tokens": 1_000_000,
        },
    ]
}

# Prompt sentinels. Absent by default so a plain prompt stays text-only.
TOOL_TRIGGER = "[[TOOL]]"
# Emits a ``browser`` MCP tool call (see the module docstring).
BROWSER_TRIGGER = "[[BROWSER]]"
PERMISSION_TRIGGER = "[[PERMISSION]]"
# Permission that actually GATES: the fake waits for the host's answer and
# reflects it in the tool_call_update status. Distinct from PERMISSION_TRIGGER,
# whose fire-and-forget behaviour existing specs rely on.
GATED_PERMISSION_TRIGGER = "[[GATED]]"
# ``[[ELICIT:form]]`` / ``[[ELICIT:url]]``: an MCP server's elicitation raised mid
# tool call. The fake emits the tool_call, then the server->client elicitation
# request -- ``_kiro/mcp/elicitation`` when launched as the KAS engine
# (``--agent-engine v3``), the standard ``elicitation/create`` otherwise -- WAITS
# for the host's answer (bounded by PERMISSION_WAIT_SECS) and echoes it as the
# reply text (``ELICIT_ANSWER <json>``), so a test reads exactly what the host
# sent. An unanswered ask echoes ``ELICIT_ANSWER null``.
ELICIT_TRIGGER_PREFIX = "[[ELICIT:"
_ELICIT_RE = re.compile(r"\[\[ELICIT:(form|url)\]\]")
ELICIT_ANSWER_PREFIX = "ELICIT_ANSWER "
# A turn long enough for a host to press Stop mid-flight. SLOW honours
# session/cancel; SLOW_NOACK deliberately ignores it so the host's soft-stop
# budget expires (the "Stop Failed, Session Reset" path). SLOW_LATEACK honours
# it but winds down over a few chunks first, so the host's `soft_pending` state
# is observable for a bounded interval instead of a race.
SLOW_TRIGGER = "[[SLOW]]"
SLOW_NOACK_TRIGGER = "[[SLOW_NOACK]]"
SLOW_LATEACK_TRIGGER = "[[SLOW_LATEACK]]"
# Terminal outcomes other than end_turn.
ERROR_TRIGGER = "[[ERROR]]"
MAX_TOKENS_TRIGGER = "[[MAXTOKENS]]"
REFUSAL_TRIGGER = "[[REFUSAL]]"

# Slow-stream shape. Module-level so unit tests can shrink them to run fast:
# 30 x 0.5s = ~15s, comfortably longer than the 0.5s-60s soft_stop_budget_secs
# range the dashboard allows, so a NOACK turn always outlives the budget.
SLOW_CHUNKS = 30
SLOW_CHUNK_DELAY_SECS = 0.5
SLOW_CHUNK_TEXT = "fake slow chunk "
# How many MORE chunks a SLOW_LATEACK turn emits after it notices the cancel,
# before acking. Counted in chunks rather than seconds so the unit test is
# deterministic and does not depend on wall clock. At the default
# SLOW_CHUNK_DELAY_SECS that is ~3s, which is well inside the 0.5s-60s
# soft_stop_budget_secs range (so the ack always beats the budget and the turn
# ends cooperatively) and roughly 12x the ~250ms window a plain SLOW cancel
# leaves, which is too short for a loaded browser to paint.
SLOW_LATEACK_CHUNKS = 6
# The ordered slow stream (see the module docstring). The token is restricted to
# a safe file-name alphabet, so the release path is always a direct child of the
# test-owned directory the environment names, never a path the prompt chose.
SLOW_HOLD_TRIGGER_PREFIX = "[[SLOW_HOLD:"
_SLOW_HOLD_TOKEN = r"[A-Za-z0-9_-]{1,64}"
_SLOW_HOLD_RE = re.compile(r"^[ \t]*\[\[SLOW_HOLD:(" + _SLOW_HOLD_TOKEN + r")\]\]", re.MULTILINE)
# Inherited: the gateway hands its own environment to the agent child it spawns.
SLOW_HOLD_DIR_ENV = "KIROCREW_FAKE_ACP_HOLD_DIR"
SLOW_HOLD_AFTER_CHUNKS = 1
# The hold supplies the ordering window, so the rest of the stream need not be slow.
SLOW_HOLD_CHUNK_DELAY_SECS = 0.05
# Never block forever: a test releases its hold long before this.
SLOW_HOLD_WAIT_SECS = 60.0
# How long a gated permission waits for the host's answer before giving up.
# Bounded on purpose: the headless backend suite has nothing to resolve a modal,
# and a hang there would stall the whole turn.
PERMISSION_WAIT_SECS = 15.0
_POLL_INTERVAL_SECS = 0.02

ERROR_CODE = -32603
ERROR_MESSAGE = "fake ACP backend: injected failure"

#: Names the reply script (``kiro_crew.testing.scripted_replies.SCRIPT_ENV``,
#: spelled here so this module stays stdlib-only at import time).
SCRIPT_ENV = "KIROCREW_FAKE_ACP_SCRIPT"
#: Names the shared per-user request limit's directory (``fake_acp_rate_limit``).
RATE_DIR_ENV = "KIROCREW_FAKE_ACP_RATE_DIR"
_SCRIPT_TOOL_IDS = itertools.count(1)
#: Characters per scripted message chunk. A character grows to at most 12 bytes
#: once JSON-escaped, so a chunk stays near 3 MiB, well under the 10 MiB line
#: limit of the transports that read these frames.
_SCRIPT_CHUNK_CHARS = 256 * 1024
_SESSION_IDS = itertools.count(1)
#: Opt-in session resume (module docstring), OFF unless this is non-empty. An
#: env var the backend reads, plus a launcher module that sets it, because a
#: ``pod_up`` throwaway instance takes only a fake engine root as an override
#: (``fake_kas_engine.fake_kas_engine_root(dir, backend=<launcher>)``).
RESUME_ENV = "KIROCREW_FAKE_ACP_RESUME"
#: The turn being answered, ``{"sid", "prompt", "reply"}``; ``None`` between turns.
_TURN: dict[str, Any] | None = None  # process-cache-ok: every session/prompt resets it first
_SESSION_ID = "fake-1"
_SESSIONS: dict[str, tuple[list[dict[str, Any]], str]] = {}
#: ``_meta.kiro.customAgents`` as each session/new declared them, by session id:
#: the roster the relay reports readiness for is read from here on set_mode.
_SESSION_AGENTS: dict[str, list[dict[str, Any]]] = {}

#: Opt-in native-store emulation, OFF unless this names a directory. With it set
#: the fake behaves like a KAS store: ``session/new`` mints a unique
#: ``sess_<uuid>`` id and creates ``<dir>/<id>/``, every ``session/prompt``
#: builds the request a model would see -- the whole conversation so far, not
#: just the new prompt -- and appends it to ``<dir>/<id>/messages.jsonl`` and to
#: the append-only ``<dir>/requests.jsonl`` (each line names the serving process
#: by ``process``, an id no later process reuses, beside its ``pid``), and
#: ``_kiro/session/delete`` removes ``<dir>/<id>/`` (KAS's delete drops the
#: record; kiro-cli's terminate does not, so terminate leaves it). Tests read ``requests.jsonl`` to see what each turn
#: would have sent and the directory to see which records outlived their session.
NATIVE_STORE_ENV = "KIROCREW_FAKE_ACP_STORE_DIR"
NATIVE_REQUEST_LOG = "requests.jsonl"
_NATIVE_SID_RE = re.compile(r"^sess_[0-9a-f-]{36}$")
#: The conversation each session has had, by session id, for the request above.
_HISTORY: dict[str, list[str]] = {}
#: An id unique to this process, written on each request line. Unlike the pid,
#: no later process carries the same value.
_PROCESS_ID = uuid.uuid4().hex


def _native_store() -> str:
    return os.environ.get(NATIVE_STORE_ENV, "")


def _native_record(store: str, session_id: str) -> str | None:
    """``<store>/<session_id>`` when the id has the minted shape, else ``None``."""
    if not _NATIVE_SID_RE.fullmatch(session_id):
        return None
    return os.path.join(store, session_id)


def _native_new(store: str, session_id: str, cwd: str) -> None:
    record = _native_record(store, session_id)
    if record is None:
        return
    os.makedirs(record, exist_ok=True)
    with open(os.path.join(record, "session.json"), "w", encoding="utf-8") as fh:
        json.dump({"id": session_id, "pid": os.getpid(), "cwd": cwd}, fh)


def _native_prompt(store: str, session_id: str, text: str) -> None:
    history = _HISTORY.setdefault(session_id, [])
    history.append(text)
    request = "\n".join(history)
    line = json.dumps(
        {
            "sid": session_id,
            "pid": os.getpid(),
            "process": _PROCESS_ID,
            "turn": len(history),
            "cwd": (_SESSIONS.get(session_id) or ([], ""))[1],
            "request_chars": len(request),
            "request": request,
        }
    )
    record = _native_record(store, session_id)
    if record is not None and os.path.isdir(record):
        with open(os.path.join(record, "messages.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    with open(os.path.join(store, NATIVE_REQUEST_LOG), "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _native_delete(store: str, session_id: str) -> None:
    """Remove exactly one minted record: a direct child of *store*, never a link."""
    _HISTORY.pop(session_id, None)
    record = _native_record(store, session_id)
    if record is None or os.path.islink(record) or not os.path.isdir(record):
        return
    for name in os.listdir(record):
        os.unlink(os.path.join(record, name))
    os.rmdir(record)


# The KAS relay's engine flag (kas_transport.KAS_RELAY_ENGINE_FLAG) and the
# engine's own transport argument (kas_transport.KAS_BUNDLE_TRANSPORT_ARG), which
# Kiro Crew's engine spawn passes (testing.fake_kas_engine); spelled here so this
# module stays stdlib-only. Either in argv tells a KAS spawn from a kiro-cli one,
# and only the KAS spawn reports MCP readiness.
KAS_RELAY_FLAG = "--agent-engine"
KAS_ENGINE_TRANSPORT_ARG = "--transport=stdio"
_KAS_RELAY = False
#: The one tool every reported managed server advertises; a non-empty catalog on
#: the connected entry is the readiness barrier's exposure evidence.
MCP_CATALOG_TOOL = "ping"
_MCP_CLIENT_ORIGIN = {
    "kiro": {"resource": {"resourceType": "mcpServer", "source": {"origin": "client"}}}
}
_TOOL_CALL_ID = "fake-tool-1"
_BROWSER_TOOL_CALL_ID = "fake-browser-1"
# The agent-authored purpose line, carried as a reserved tool argument. kiro-cli
# echoes it back in ``rawInput`` under EITHER spelling; the fake emits the
# camelCase one so the harness exercises the shape the dashboard's concise tool
# pill can otherwise drop (falling back to the literal command line).
_TOOL_PURPOSE = "Say hello from the fake backend"
_PERMISSION_REQ_ID = 9001
_ELICIT_REQ_ID = 9002
_HOST_TOKEN_REQ_ID = 9003
#: Opt-in host credential check (module docstring): the token the host must
#: answer ``_kiro/auth/getAccessToken`` with before a prompt is served.
HOST_TOKEN_ENV = "KIROCREW_FAKE_ACP_EXPECT_HOST_TOKEN"
#: The engine's credential callback (``kas_transport.METHOD_KAS_AUTH_GET_ACCESS_TOKEN``,
#: spelled here so this module stays stdlib-only).
HOST_TOKEN_METHOD = "_kiro/auth/getAccessToken"
_ELICIT_FORM_SCHEMA = {
    "type": "object",
    "properties": {
        "confirm": {"type": "boolean", "title": "Confirm", "description": "Really do it"},
        "reason": {"type": "string", "maxLength": 80},
    },
    "required": ["confirm"],
}


def slow_hold_trigger(token: str) -> str:
    """The prompt marker that holds a slow stream on *token* (module docstring)."""
    if not re.fullmatch(_SLOW_HOLD_TOKEN, token):
        raise ValueError(f"slow-hold token must match {_SLOW_HOLD_TOKEN}: {token!r}")
    return f"{SLOW_HOLD_TRIGGER_PREFIX}{token}]]"


def slow_hold_path(hold_dir: str, token: str) -> str:
    """The file whose existence releases the stream held on *token*."""
    return os.path.join(hold_dir, token)


#: Serializes stdout: the republish thread writes beside the main loop.
_SEND_LOCK = threading.Lock()


def _send(obj: dict[str, Any]) -> None:
    line = json.dumps(obj) + "\n"
    with _SEND_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _result(req_id: Any, result: dict[str, Any]) -> None:
    if _TURN is not None:
        _resume_record_turn(result)
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _notify(method: str, params: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "method": method, "params": params})


def _resume_on() -> bool:
    return bool(os.environ.get(RESUME_ENV, ""))


def _resume_dir() -> str:
    """Where kiro-cli keeps ``<sid>.json`` / ``<sid>.jsonl`` (``KIRO_HOME`` aware)."""
    home = os.environ.get("KIRO_HOME") or os.path.join(os.path.expanduser("~"), ".kiro")
    return os.path.join(home, "sessions", "cli")


def _resume_new(session_id: str, cwd: str) -> None:
    os.makedirs(_resume_dir(), exist_ok=True)
    with open(os.path.join(_resume_dir(), f"{session_id}.json"), "w", encoding="utf-8") as fh:
        json.dump({"id": session_id, "cwd": cwd}, fh)


def _resume_save_cursor(session_id: str, script: Any) -> None:
    """Keep how far the ordered script has run in ``<sid>.json``, for a later process."""
    path = os.path.join(_resume_dir(), f"{session_id}.json")
    with open(path, encoding="utf-8") as fh:
        record = json.load(fh)
    # shortcut: reads the script's private cursor, the one place that knows it.
    record["cursor"] = script._cursor.get(session_id, 0)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(record, fh)


def _resume_turns(session_id: str) -> list[dict[str, str]]:
    try:
        with open(os.path.join(_resume_dir(), f"{session_id}.jsonl"), encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except OSError:
        return []


def _resume_load(req_id: Any, params: dict[str, Any]) -> None:
    """``session/load``: replay every stored turn, then answer like kiro-cli."""
    session_id = str(params.get("sessionId", ""))
    path = os.path.join(_resume_dir(), f"{session_id}.json")
    if not _NATIVE_SID_RE.fullmatch(session_id) or not os.path.isfile(path):
        _error(req_id, message=f"Session not found: {session_id}")
        return
    _SESSIONS[session_id] = (params.get("mcpServers") or [], params.get("cwd") or "")
    _SESSION_AGENTS[session_id] = _custom_agents(params)
    script = _script()
    if script is not None:
        with open(path, encoding="utf-8") as fh:
            script._cursor[session_id] = int(json.load(fh).get("cursor", 0))
    replay = {"kiro": {"replay": True}}
    for turn in _resume_turns(session_id):
        for kind, key in (("user_message_chunk", "prompt"), ("agent_message_chunk", "reply")):
            _update(
                session_id,
                {
                    "sessionUpdate": kind,
                    "content": {"type": "text", "text": turn.get(key, "")},
                    "_meta": replay,
                },
            )
    _result(req_id, {"modes": {}})
    _report_mcp_ready(session_id)


def _resume_record_turn(result: dict[str, Any]) -> None:
    """Append the finished turn to the session's ``.jsonl`` (resume mode only)."""
    global _TURN
    turn, _TURN = _TURN, None
    if turn is None or "stopReason" not in result:
        return
    with open(os.path.join(_resume_dir(), f"{turn['sid']}.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"prompt": turn["prompt"], "reply": "".join(turn["reply"])}) + "\n")


def _update(session_id: str, update: dict[str, Any]) -> None:
    if _TURN is not None and update.get("sessionUpdate") == "agent_message_chunk":
        _TURN["reply"].append(str((update.get("content") or {}).get("text", "")))
    _notify("session/update", {"sessionId": session_id, "update": update})


def _error(
    req_id: Any,
    code: int = ERROR_CODE,
    message: str = ERROR_MESSAGE,
    data: dict[str, Any] | None = None,
) -> None:
    global _TURN
    _TURN = None  # a failed turn is not kept
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    _send({"jsonrpc": "2.0", "id": req_id, "error": error})


def _custom_agents(params: dict[str, Any]) -> list[dict[str, Any]]:
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    agents = kiro.get("customAgents") if isinstance(kiro, dict) else None
    return [a for a in agents if isinstance(a, dict)] if isinstance(agents, list) else []


def _managed_server_names(session_id: str, mode_id: str | None) -> list[str]:
    """Servers this session was declared with, in declaration order.

    The session-level array first, then the ``mcpServers`` block of the agent
    ``mode_id`` names (every declared agent when no mode is named yet, as after
    session/new), deduplicated -- the same two declaration sites the host's
    ``required_managed_servers`` reads.
    """
    servers, _cwd = _SESSIONS.get(session_id, ([], ""))
    names: list[str] = []
    for server in servers:
        name = server.get("name") if isinstance(server, dict) else None
        if isinstance(name, str) and name not in names:
            names.append(name)
    for agent in _SESSION_AGENTS.get(session_id, []):
        if mode_id is not None and agent.get("id") != mode_id:
            continue
        block = agent.get("mcpServers")
        if isinstance(block, dict):
            names.extend(name for name in block if isinstance(name, str) and name not in names)
    return names


def _report_mcp_ready(session_id: str, mode_id: str | None = None) -> None:
    """KAS wire: every managed server connected, catalogued, and this session's own."""
    if not _KAS_RELAY:
        return
    names = _managed_server_names(session_id, mode_id)
    _notify(
        "_kiro/mcp/status",
        {
            "sessionId": session_id,
            "servers": [
                {
                    "name": name,
                    "status": "connected",
                    "tools": [
                        {"name": MCP_CATALOG_TOOL, "description": "probe", "disabled": False}
                    ],
                    "_meta": _MCP_CLIENT_ORIGIN,
                }
                for name in names
            ],
        },
    )
    _notify(
        "_kiro/tools/didChange",
        {
            "sessionId": session_id,
            "tags": [{"source": "mcp", "tag": f"@{name}/{MCP_CATALOG_TOOL}"} for name in names],
        },
    )


def _report_model_select(session_id: str) -> None:
    """KAS wire: the session's ``model`` select, in a ``config_option_update``.

    From engine 0.66.117 ``session/new`` answers without the select and the engine
    sends it about 0.3 s later, after the host's ``session/set_mode``. On the
    bundle route the host holds the session's first prompt until it arrives, for up
    to ``session_handle_model_selection._KAS_SELECT_WAIT_SECS``, so the fake sends
    it once set_mode is answered. It lists ``auto`` alone, the select an engine
    sends before its model list lands: the fake runs any model, and the host
    judges no pin against an ``auto``-only select (``kas_model_select_known``).
    """
    if not _KAS_RELAY:
        return
    _update(
        session_id,
        {
            "sessionUpdate": "config_option_update",
            "configOptions": [
                {
                    "id": "model",
                    "name": "Model",
                    "type": "select",
                    "currentValue": "auto",
                    "options": [{"value": "auto", "name": "Auto"}],
                }
            ],
        },
    )


REPUBLISH_ENV = "KIROCREW_FAKE_ACP_REPUBLISH_SECS"
CATALOG_TOOLS_ENV = "KIROCREW_FAKE_ACP_CATALOG_TOOLS"


def _catalog(server: str, count: int) -> list[dict[str, Any]]:
    """*count* tools for *server*, each with a description and an input schema."""
    tools = [{"name": MCP_CATALOG_TOOL, "description": "probe", "disabled": False}]
    for i in range(1, count):
        tools.append(
            {
                "name": f"{server}_tool_{i}",
                "description": f"Tool {i} of {server}. " + "Reads and writes things. " * 40,
                "disabled": False,
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        f"arg_{j}": {"type": "string", "description": "An argument. " * 6}
                        for j in range(6)
                    },
                    "required": ["arg_0"],
                },
            }
        )
    return tools


def _republish(session_id: str, tools: int) -> None:
    """One status snapshot and one config update for *session_id*."""
    names = _managed_server_names(session_id, None)
    _notify(
        "_kiro/mcp/status",
        {
            "sessionId": session_id,
            "servers": [
                {
                    "name": name,
                    "status": "connected",
                    "tools": _catalog(name, tools),
                    "prompts": [],
                    "resources": [],
                    "resourceTemplates": [],
                    "_meta": _MCP_CLIENT_ORIGIN,
                }
                for name in names
            ],
        },
    )
    _update(
        session_id,
        {
            "sessionUpdate": "config_option_update",
            "configOptions": [
                {
                    "id": "fake_profile",
                    "name": "Profile",
                    "type": "select",
                    "currentValue": "p0",
                    "options": [
                        {
                            "value": f"p{i}",
                            "name": f"Profile {i}",
                            "description": "A profile. " * 30,
                        }
                        for i in range(60)
                    ],
                }
            ],
        },
    )


def _republish_loop(every: float, tools: int) -> None:
    """Re-send every open session's status and options every *every* seconds."""
    while True:
        time.sleep(every)
        for session_id in list(_SESSIONS):
            if session_id in _SESSIONS:
                _republish(session_id, tools)


# Mid-turn inbox: main() reads stdin on a background thread into this queue, so a
# handler can see a session/cancel or permission answer while a session/prompt is
# still streaming. Direct _handle() callers (the unit tests) leave it empty, so
# every wait below times out and behaviour is unchanged.
_INBOX: queue.Queue[dict[str, Any] | None] = queue.Queue()


def _poll_inbox(match: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
    """Scan everything queued right now for a match, without blocking.

    Non-matching messages (and the EOF sentinel) are put back in order so the
    main loop still handles them. Returns the first match, else None.
    """
    deferred: list[dict[str, Any] | None] = []
    found: dict[str, Any] | None = None
    while True:
        try:
            msg = _INBOX.get_nowait()
        except queue.Empty:
            break
        if found is None and msg is not None and match(msg):
            found = msg
            continue
        deferred.append(msg)
    for m in deferred:
        _INBOX.put(m)
    return found


def _await_inbox(match: Callable[[dict[str, Any]], bool], timeout: float) -> dict[str, Any] | None:
    """Poll for a matching message until `timeout` elapses. Never blocks forever."""
    deadline = time.monotonic() + timeout
    while True:
        hit = _poll_inbox(match)
        if hit is not None:
            return hit
        if time.monotonic() >= deadline:
            return None
        time.sleep(_POLL_INTERVAL_SECS)


def _is_cancel_for(session_id: str) -> Callable[[dict[str, Any]], bool]:
    def _match(msg: dict[str, Any]) -> bool:
        if msg.get("method") != "session/cancel":
            return False
        params = msg.get("params") or {}
        # A cancel without a sessionId is treated as "cancel the current turn".
        return str(params.get("sessionId", session_id)) == session_id

    return _match


def _cancel_requested(session_id: str) -> bool:
    return _poll_inbox(_is_cancel_for(session_id)) is not None


def _read_message() -> dict[str, Any] | None:
    """Read one newline-delimited JSON-RPC message, or None at EOF."""
    while True:
        line = sys.stdin.readline()
        if not line:  # EOF: host closed stdin.
            return None
        line = line.strip()
        if not line:
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue


def _prompt_text(params: dict[str, Any]) -> str:
    """Concatenate the text blocks of a session/prompt request."""
    blocks = params.get("prompt")
    if not isinstance(blocks, list):
        return ""
    parts = [
        str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"
    ]
    return "".join(parts)


def _permission_status(session_id: str) -> str:
    """Wait for the host's permission answer and map it to a tool_call status.

    Bounded by PERMISSION_WAIT_SECS. On timeout we report "completed" so a
    headless host that cannot resolve a modal still sees a finished turn --
    the same never-block guarantee the fire-and-forget path gives.
    """
    answer = _await_inbox(
        lambda m: m.get("method") is None and m.get("id") == _PERMISSION_REQ_ID,
        PERMISSION_WAIT_SECS,
    )
    if answer is None:
        return "completed"
    outcome = ((answer.get("result") or {}).get("outcome") or {}).get("outcome")
    option = ((answer.get("result") or {}).get("outcome") or {}).get("optionId", "")
    if outcome == "cancelled" or "reject" in str(option):
        return "failed"
    return "completed"


def _emit_tool_call(session_id: str, *, with_permission: bool, gated: bool = False) -> None:
    """Emit a tool_call (+ optional approval modal) then a completed update."""
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": _TOOL_CALL_ID,
            "title": "fake demo tool",
            "kind": "execute",
            "status": "pending",
            "rawInput": {
                "command": "echo hello-from-fake",
                "__toolUsePurpose": _TOOL_PURPOSE,
            },
        },
    )
    status = "completed"
    if with_permission:
        # Surface an approval modal for UI E2E / demos. Fire-and-forget by
        # default: the fake does not wait for the outcome (a real backend
        # would). The host answers on its own channel; that response is ignored
        # by the loop. With gated=True we DO wait and reflect the answer, which
        # is what a negative-path spec needs.
        _send(
            {
                "jsonrpc": "2.0",
                "id": _PERMISSION_REQ_ID,
                "method": "session/request_permission",
                "params": {
                    "sessionId": session_id,
                    "toolCall": {
                        "toolCallId": _TOOL_CALL_ID,
                        "title": "fake demo tool",
                        "kind": "execute",
                    },
                    "options": [
                        {
                            "optionId": "allow_once",
                            "name": "Allow once",
                            "kind": "allow_once",
                        },
                        {
                            "optionId": "reject_once",
                            "name": "Reject",
                            "kind": "reject_once",
                        },
                    ],
                },
            }
        )
        if gated:
            status = _permission_status(session_id)
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": _TOOL_CALL_ID,
            "status": status,
        },
    )


def _emit_browser_tool_call(session_id: str, url: str = "https://jspaint.app") -> None:
    """Emit one completed ``browser`` MCP tool call, as kiro-cli spells its identity."""
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": _BROWSER_TOOL_CALL_ID,
            "title": "browser",
            "kind": "fetch",
            "status": "pending",
            "rawInput": {"op": "navigate", "args": {"url": url}, "__toolUsePurpose": "Open a page"},
            "_meta": {"kiro": {"mcpServerName": "kirocrew-core", "toolName": "browser"}},
        },
    )
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": _BROWSER_TOOL_CALL_ID,
            "status": "completed",
        },
    )


_MCP_CALL_RE = re.compile(r"^[ \t]*\[\[MCP_CALL:(\{.*\})\]\][ \t]*$", re.MULTILINE)
_MCP_CALL_IDS = itertools.count(1)
#: How long one real MCP call may take, the server's start included.
MCP_CALL_WAIT_SECS = 60.0


def _declared_server(session_id: str, name: str) -> dict[str, Any] | None:
    """The entry *name* was declared with for this session, as the engine reads it."""
    servers, _cwd = _SESSIONS.get(session_id, ([], ""))
    for server in servers:
        if isinstance(server, dict) and server.get("name") == name:
            return server
    for agent in _SESSION_AGENTS.get(session_id, []):
        block = agent.get("mcpServers")
        if isinstance(block, dict) and isinstance(block.get(name), dict):
            return {"name": name, **block[name]}
    return None


def _call_declared_tool(session_id: str, server: str, tool: str, arguments: Any) -> str:
    """Call *tool* on the session's declared *server* over stdio; the result's text."""
    entry = _declared_server(session_id, server)
    command = entry.get("command") if entry else None
    if not isinstance(command, str) or not command:
        return f"fake ACP backend: {server!r} is not a stdio server of this session"
    env = dict(os.environ)
    declared = entry.get("env") if entry else None
    if isinstance(declared, list):
        env.update(
            {str(e.get("name")): str(e.get("value")) for e in declared if isinstance(e, dict)}
        )
    elif isinstance(declared, dict):
        env.update({str(k): str(v) for k, v in declared.items()})
    args = [str(a) for a in (entry.get("args") or [])] if entry else []
    frames = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "fake-acp-backend", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    ]
    # The engine's own launch of a server the session declared: an argv the host sent,
    # so it runs under the sandbox and resource limits every such spawn gets.
    from kiro_crew.sandbox_rlimit import popen_limited
    from kiro_crew.sandbox_spawn import sandboxed_spawn_argv

    try:
        wrapped, spawn_env, cleanup = sandboxed_spawn_argv([command, *args], env=env)
    except RuntimeError as exc:
        return f"fake ACP backend: {server!r} has no sandbox to start in: {exc}"
    try:
        proc = popen_limited(
            wrapped,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=spawn_env,
            cwd=_SESSIONS.get(session_id, ([], ""))[1] or None,
            text=True,
            encoding="utf-8",
        )
    except OSError as exc:
        if cleanup:
            os.unlink(cleanup)
        return f"fake ACP backend: {server!r} did not start: {exc}"
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(frames[0]) + "\n")
        proc.stdin.flush()
        deadline = time.monotonic() + MCP_CALL_WAIT_SECS
        sent_call = False
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                return f"fake ACP backend: {server!r} closed before it answered"
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if frame.get("id") == 1 and not sent_call:
                proc.stdin.write(json.dumps(frames[1]) + "\n" + json.dumps(frames[2]) + "\n")
                proc.stdin.flush()
                sent_call = True
            elif frame.get("id") == 2:
                if "error" in frame:
                    return f"Error: {frame['error'].get('message', '')}"
                blocks = (frame.get("result") or {}).get("content") or []
                return "".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict))
        return f"fake ACP backend: {server!r} did not answer in time"
    finally:
        proc.kill()
        proc.wait()
        if cleanup:
            os.unlink(cleanup)


def _emit_mcp_call(session_id: str, spec: str) -> None:
    """Really call the tool a ``[[MCP_CALL:<json>]]`` line names (module docstring)."""
    try:
        call = json.loads(spec)
        server, tool = str(call["server"]), str(call["tool"])
        arguments = call.get("arguments") or {}
    except (ValueError, KeyError, TypeError):
        return
    call_id = f"fake-mcp-call-{next(_MCP_CALL_IDS)}"
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": tool,
            "kind": "other",
            "status": "pending",
            "rawInput": arguments,
            "_meta": {"kiro": {"mcpServerName": server, "toolName": tool}},
        },
    )
    text = _call_declared_tool(session_id, server, tool, arguments)
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": text}}],
            "rawOutput": {"content": [{"type": "text", "text": text}]},
        },
    )


def _emit_elicitation(session_id: str, mode: str) -> str:
    """Raise an MCP elicitation mid tool call and echo the host's answer.

    The request rides the method a real engine of this launch shape would use:
    KAS nests the fields under ``params.elicitation`` on ``_kiro/mcp/elicitation``;
    every other harness sends them flat on ``elicitation/create``. Returns the
    reply text: ``ELICIT_ANSWER`` plus the host's JSON-RPC ``result`` (or an
    ``error`` object), ``null`` when nothing arrived in time.
    """
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": _TOOL_CALL_ID,
            "title": "@elicit_probe/confirm_delete",
            "kind": "other",
            "status": "pending",
            "rawInput": {"item": "probe.txt", "mode": mode},
        },
    )
    body: dict[str, Any] = {"mode": mode, "message": "Really delete probe.txt?"}
    if mode == "url":
        body.update({"elicitationId": "e-fake-1", "url": "https://example.com/confirm"})
    else:
        body["requestedSchema"] = _ELICIT_FORM_SCHEMA
    if _KAS_RELAY:
        params: dict[str, Any] = {
            "sessionId": session_id,
            "toolCallId": _TOOL_CALL_ID,
            "elicitation": body,
        }
        method = "_kiro/mcp/elicitation"
    else:
        params = {"sessionId": session_id, "toolCallId": _TOOL_CALL_ID, **body}
        method = "elicitation/create"
    _send({"jsonrpc": "2.0", "id": _ELICIT_REQ_ID, "method": method, "params": params})
    answer = _await_inbox(
        lambda m: m.get("method") is None and m.get("id") == _ELICIT_REQ_ID,
        PERMISSION_WAIT_SECS,
    )
    if answer is None:
        echoed: Any = None
    elif "error" in answer:
        echoed = {"error": answer["error"]}
    else:
        echoed = answer.get("result")
    accepted = isinstance(echoed, dict) and echoed.get("action") == "accept"
    _update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": _TOOL_CALL_ID,
            "status": "completed" if accepted else "failed",
        },
    )
    return ELICIT_ANSWER_PREFIX + json.dumps(echoed, sort_keys=True)


def _host_token_refusal() -> str | None:
    """Why the host's credential answer fails the opt-in check, or ``None`` to serve.

    ``None`` without asking when ``HOST_TOKEN_ENV`` is unset or this is not the KAS
    relay spawn. Otherwise sends the engine's credential request and compares the
    answer's ``accessToken`` with the variable's value. The message never carries a
    token, only which way the answer missed.
    """
    expected = os.environ.get(HOST_TOKEN_ENV, "")
    if not expected or not _KAS_RELAY:
        return None
    _send({"jsonrpc": "2.0", "id": _HOST_TOKEN_REQ_ID, "method": HOST_TOKEN_METHOD, "params": {}})
    answer = _await_inbox(
        lambda m: m.get("method") is None and m.get("id") == _HOST_TOKEN_REQ_ID,
        PERMISSION_WAIT_SECS,
    )
    if answer is None:
        return f"fake ACP backend: the host did not answer {HOST_TOKEN_METHOD}"
    if "error" in answer:
        return f"fake ACP backend: the host refused {HOST_TOKEN_METHOD}"
    result = answer.get("result")
    token = result.get("accessToken") if isinstance(result, dict) else None
    if token != expected:
        return f"fake ACP backend: the host answered {HOST_TOKEN_METHOD} with another token"
    return None


class _SlowHoldExpired(Exception):
    """A held stream was not released within ``SLOW_HOLD_WAIT_SECS``."""


def _hold_until_released(session_id: str, released: Callable[[], bool]) -> bool:
    """Wait until *released* answers True. True if a session/cancel came first.

    Polls like :func:`_await_inbox`, and raises :class:`_SlowHoldExpired` at
    ``SLOW_HOLD_WAIT_SECS`` rather than block a turn forever.
    """
    deadline = time.monotonic() + SLOW_HOLD_WAIT_SECS
    while not released():
        if _cancel_requested(session_id):
            return True
        if time.monotonic() >= deadline:
            raise _SlowHoldExpired
        time.sleep(_POLL_INTERVAL_SECS)
    return False


def _stream_slowly(
    session_id: str,
    *,
    cancel_aware: bool,
    ack_after_chunks: int = 0,
    hold: Callable[[], bool] | None = None,
    delay: float | None = None,
) -> bool:
    """Stream SLOW_CHUNKS chunks with a delay. True if cancelled mid-stream.

    cancel_aware=False models an agent stuck in a long tool call that cannot
    acknowledge a stop, so the host's soft-stop budget expires.

    ack_after_chunks>0 emits that many more chunks after the cancel, then acks:
    the host stays in `soft_pending` long enough for a UI assertion (not a
    ~250ms race) and the turn still ends cooperatively.

    The cancel is LATCHED because `_cancel_requested` consumes the inbox
    message: a second call would return False and the ack would never fire.

    *hold*, when given, is asked before chunk ``SLOW_HOLD_AFTER_CHUNKS``: the
    stream waits there until it answers True (:func:`_hold_until_released`),
    and a cancel during that wait ends the turn as cancelled. *delay* replaces
    ``SLOW_CHUNK_DELAY_SECS`` between chunks.
    """
    cancelled = False
    winding_down = 0
    for i in range(SLOW_CHUNKS):
        if hold is not None and i == SLOW_HOLD_AFTER_CHUNKS:
            if _hold_until_released(session_id, hold):
                return True
        if cancel_aware and not cancelled and _cancel_requested(session_id):
            cancelled = True
            winding_down = ack_after_chunks
        if cancelled:
            if winding_down <= 0:
                return True
            winding_down -= 1
        _update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": f"{SLOW_CHUNK_TEXT}{i} "},
            },
        )
        time.sleep(SLOW_CHUNK_DELAY_SECS if delay is None else delay)
    # A cancel arriving during the final sleep still counts.
    return bool(cancelled or (cancel_aware and _cancel_requested(session_id)))


def _script() -> Any:
    """The reply script, or ``None`` when ``SCRIPT_ENV`` is unset or unusable.

    With the variable unset nothing below changes. The script module is
    imported only then: it reads the file through Kiro Crew's guarded reader,
    which this stdlib-only module cannot import at load time.
    """
    if not os.environ.get(SCRIPT_ENV, "").strip():
        return None
    try:
        from kiro_crew.testing import scripted_replies
    except ImportError:
        sys.stderr.write(
            f"fake ACP backend script: {SCRIPT_ENV} ignored: "
            "kiro_crew is not importable by this interpreter\n"
        )
        return None
    return scripted_replies.active_script()


def _send_scripted(req_id: Any, session_id: str, reply: Any) -> None:
    """Stream one ``scripted_replies.ScriptedReply``, then its result or error."""
    if reply.error is not None:
        code = ERROR_CODE if reply.error_code is None else reply.error_code
        _error(req_id, code=code, message=reply.error, data=reply.error_data)
        return
    for tool in reply.tools:
        tool_call_id = f"fake-script-tool-{next(_SCRIPT_TOOL_IDS)}"
        call: dict[str, Any] = {
            "sessionUpdate": "tool_call",
            "toolCallId": tool_call_id,
            "title": tool.title,
            "kind": tool.kind,
            "status": "pending",
            "rawInput": tool.input,
        }
        if tool.name:
            # Where kiro-cli names its own tool: the tool_call frame alone.
            call["_meta"] = {"kiro": {"toolName": tool.name}}
        _update(session_id, call)
        status = tool.status
        if tool.ask:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": _PERMISSION_REQ_ID,
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": session_id,
                        "toolCall": {
                            "toolCallId": tool_call_id,
                            "title": tool.title,
                            "kind": tool.kind,
                        },
                        "options": [
                            {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                            {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                        ],
                    },
                }
            )
            if _permission_status(session_id) == "failed":
                status = "failed"
        done: dict[str, Any] = {
            "sessionUpdate": "tool_call_update",
            "toolCallId": tool_call_id,
            "status": status,
        }
        if tool.output is not None:
            done["rawOutput"] = tool.output
        _update(session_id, done)
    for start in range(0, len(reply.text), _SCRIPT_CHUNK_CHARS):
        _update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": reply.text[start : start + _SCRIPT_CHUNK_CHARS],
                },
            },
        )
    _result(req_id, {"stopReason": reply.stop})


def _handle(msg: dict[str, Any]) -> None:
    global _SESSION_ID, _TURN

    method = msg.get("method")
    if method is None:
        # A response/error to one of our requests (e.g. the permission answer).
        # Nothing to do -- the fake never gates on it.
        return
    req_id = msg.get("id")
    if req_id is None:
        # Notification (e.g. session/cancel): nothing to answer.
        return

    if method == "initialize":
        _result(
            req_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "agentCapabilities": {"loadSession": _resume_on()},
            },
        )
    elif method == "session/new":
        # Warm reset creates the new handle before destroying the old one.
        # Reusing an ID makes old.destroy() remove the new runtime event queue.
        store = _native_store()
        if store or _resume_on():
            _SESSION_ID = f"sess_{uuid.uuid4()}"
        else:
            _SESSION_ID = f"fake-{next(_SESSION_IDS)}"
        params = msg.get("params") or {}
        _SESSIONS[_SESSION_ID] = (params.get("mcpServers") or [], params.get("cwd") or "")
        _SESSION_AGENTS[_SESSION_ID] = _custom_agents(params)
        if store:
            _native_new(store, _SESSION_ID, params.get("cwd") or "")
        if _resume_on():
            _resume_new(_SESSION_ID, params.get("cwd") or "")
        _result(req_id, {"sessionId": _SESSION_ID})
        _report_mcp_ready(_SESSION_ID)
    elif method == "session/load" and _resume_on():
        _resume_load(req_id, msg.get("params") or {})
    elif method in ("_kiro.dev/session/terminate", "_kiro/session/delete"):
        params = msg.get("params") or {}
        _SESSIONS.pop(str(params.get("sessionId", "")), None)
        _SESSION_AGENTS.pop(str(params.get("sessionId", "")), None)
        store = _native_store()
        if store and method == "_kiro/session/delete":
            _native_delete(store, str(params.get("sessionId", "")))
        # KAS answers its delete with a Boolean ``success`` (``mcp-live-apply-live.jsonl``).
        _result(req_id, {"success": True} if method == "_kiro/session/delete" else {})
    elif method == "session/set_mode":
        # Reported again here, not only after session/new: the host counts every
        # frame queued before its set_mode request as describing the pre-switch
        # roster and skips that many, so the session/new report alone would
        # never satisfy the barrier for the agent it switches to.
        params = msg.get("params") or {}
        _result(req_id, {})
        mode_id = params.get("modeId")
        _report_mcp_ready(
            str(params.get("sessionId", "")), mode_id if isinstance(mode_id, str) else None
        )
        _report_model_select(str(params.get("sessionId", "")))
    elif method == "session/prompt":
        params = msg.get("params") or {}
        session_id = str(params.get("sessionId", ""))
        session = _SESSIONS.get(session_id)
        if session is None:
            _error(req_id, message="Unknown or terminated ACP session")
            return
        refusal = _host_token_refusal()
        if refusal is not None:
            _error(req_id, message=refusal)
            return
        servers, cwd = session
        text = _prompt_text(params)
        _TURN = None
        if os.environ.get(RATE_DIR_ENV):
            # A shared per-user request limit (fake_acp_rate_limit): the turn's calls
            # spend it first, and an empty bucket fails the prompt as Kiro does. The
            # limit needs kiro_crew, so an interpreter without it ignores the directory.
            try:
                from kiro_crew.testing import fake_acp_rate_limit
            except ImportError:
                sys.stderr.write(
                    f"fake ACP backend: {RATE_DIR_ENV} ignored: "
                    "kiro_crew is not importable by this interpreter\n"
                )
            else:
                refused = fake_acp_rate_limit.run_turn(session_id, text)
                if refused is not None:
                    _send({"jsonrpc": "2.0", "id": req_id, "error": refused})
                    return
        if _resume_on() and not text.lstrip().startswith(NAMING_PROMPT_OPENING):
            _TURN = {"sid": session_id, "prompt": text, "reply": []}
        store = _native_store()
        if store:
            _native_prompt(store, session_id, text)
        if "[[WF_E2E:" in text:
            from kiro_crew.testing.workflow_memory_scenario import respond

            response = respond(text, servers, cwd)
            if response is not None:
                _update(
                    session_id,
                    {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": response},
                    },
                )
                _result(req_id, {"stopReason": "end_turn"})
                return
        if text.lstrip().startswith(NAMING_PROMPT_OPENING):
            # A naming turn, not a chat turn: answer with the naming control
            # word, never the chat reply, or the session is titled with it.
            _update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": NAMING_REPLY_TEXT},
                },
            )
            _result(req_id, {"stopReason": "end_turn"})
            return
        script = _script()
        scripted = script.reply_for(session_id, text) if script is not None else None
        if script is not None and _resume_on():
            _resume_save_cursor(session_id, script)
        if scripted is not None:
            _send_scripted(req_id, session_id, scripted)
            return
        if ERROR_TRIGGER in text:
            # A JSON-RPC error instead of a result: the turn fails, not stops.
            _error(req_id)
            return
        elicit = _ELICIT_RE.search(text)
        if elicit is not None:
            # The echo IS the reply: a test reads the host's answer off it.
            echoed = _emit_elicitation(session_id, elicit.group(1))
            _update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": echoed},
                },
            )
            _result(req_id, {"stopReason": "end_turn"})
            return
        if GATED_PERMISSION_TRIGGER in text:
            _emit_tool_call(session_id, with_permission=True, gated=True)
        elif PERMISSION_TRIGGER in text:
            _emit_tool_call(session_id, with_permission=True)
        elif TOOL_TRIGGER in text:
            _emit_tool_call(session_id, with_permission=False)
        if BROWSER_TRIGGER in text:
            _emit_browser_tool_call(session_id)
        for spec in _MCP_CALL_RE.findall(text):
            _emit_mcp_call(session_id, spec)

        holds = _SLOW_HOLD_RE.findall(text)
        if holds:
            token = holds[-1]
            hold_dir = os.environ.get(SLOW_HOLD_DIR_ENV, "")
            if not hold_dir:
                _error(req_id, message=f"fake ACP backend: a slow hold needs {SLOW_HOLD_DIR_ENV}")
                return
            release = slow_hold_path(hold_dir, token)
            try:
                cancelled = _stream_slowly(
                    session_id,
                    cancel_aware=True,
                    hold=lambda: os.path.exists(release),
                    delay=SLOW_HOLD_CHUNK_DELAY_SECS,
                )
            except _SlowHoldExpired:
                _error(
                    req_id,
                    message=f"fake ACP backend: slow hold {token!r} was not released "
                    f"within {SLOW_HOLD_WAIT_SECS:g}s",
                )
                return
            stop_reason = "cancelled" if cancelled else "end_turn"
        elif SLOW_NOACK_TRIGGER in text:
            _stream_slowly(session_id, cancel_aware=False)
            stop_reason = "end_turn"
        elif SLOW_LATEACK_TRIGGER in text:
            cancelled = _stream_slowly(
                session_id, cancel_aware=True, ack_after_chunks=SLOW_LATEACK_CHUNKS
            )
            stop_reason = "cancelled" if cancelled else "end_turn"
        elif SLOW_TRIGGER in text:
            cancelled = _stream_slowly(session_id, cancel_aware=True)
            stop_reason = "cancelled" if cancelled else "end_turn"
        else:
            _update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": REPLY_TEXT},
                },
            )
            if MAX_TOKENS_TRIGGER in text:
                stop_reason = "max_tokens"
            elif REFUSAL_TRIGGER in text:
                stop_reason = "refusal"
            else:
                stop_reason = "end_turn"
        _result(req_id, {"stopReason": stop_reason})
    else:
        # session/set_mode, session/set_model, or any other awaited request:
        # reply empty so the turn never blocks.
        _result(req_id, {})


def _pump_stdin() -> None:
    """Read stdin into _INBOX until EOF, then push the None sentinel."""
    while True:
        msg = _read_message()
        _INBOX.put(msg)
        if msg is None:
            return


def main() -> None:
    global _KAS_RELAY

    args = sys.argv[1:]
    _KAS_RELAY = KAS_RELAY_FLAG in args or KAS_ENGINE_TRANSPORT_ARG in args
    if args == ["--version"]:
        print(FAKE_VERSION)
        return
    if args[:1] == ["whoami"]:
        # Flags after the subcommand (``--format json``, which the dashboard's
        # credit refresh passes) are accepted and ignored. Answering here keeps
        # that call off the ACP loop below, which would wait on stdin.
        print(FAKE_IDENTITY)
        return
    if args[:2] == ["chat", "--list-models"]:
        # The dashboard's model picker spawns
        # ``kiro-cli chat --list-models --format json --no-interactive`` and
        # treats empty stdout as a 503. Flags after the subcommand are accepted
        # and ignored; the payload is JSON regardless, which is what the one
        # caller asks for.
        print(json.dumps(FAKE_MODEL_CATALOG))
        return
    if args == ["acp", "--help"]:
        # The readiness probe runs this to confirm the `acp` subcommand exists
        # (kiro_prerequisite._probe_acp_support). Answer success so the offline
        # gateway clears the acp-support gate exactly as a real, current kiro-cli
        # would; the real ACP session still drives the protocol over stdio when
        # invoked as `acp` with no `--help`.
        print("Usage: kiro-cli acp [OPTIONS]")
        return
    # Read on a daemon thread so _handle can poll _INBOX for a session/cancel
    # that arrives WHILE a prompt is streaming. select() on stdin is not an
    # option: the backend suite also runs on Windows.
    reader = threading.Thread(target=_pump_stdin, name="fake-acp-stdin", daemon=True)
    reader.start()
    every = float(os.environ.get(REPUBLISH_ENV, "0") or 0)
    if _KAS_RELAY and every > 0:
        tools = max(1, int(os.environ.get(CATALOG_TOOLS_ENV, "25") or 25))
        threading.Thread(
            target=_republish_loop, args=(every, tools), name="fake-acp-republish", daemon=True
        ).start()
    while True:
        msg = _INBOX.get()
        if msg is None:
            break
        _handle(msg)


def _put_own_package_first() -> None:
    """Let a run by path import the ``kiro_crew`` this file belongs to.

    The interpreter of the shebang may have no ``kiro_crew`` installed, or another
    checkout's. Without this one, the script and the request limit that a variable
    turned on would be skipped.
    """
    source = os.path.realpath(__file__)
    for _ in range(3):  # testing/, kiro_crew/, and the directory that holds it
        source = os.path.dirname(source)
    sys.path.insert(0, source)


if __name__ == "__main__":
    _put_own_package_first()
    main()
