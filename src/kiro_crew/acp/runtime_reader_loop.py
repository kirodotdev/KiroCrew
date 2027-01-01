"""The single stdout reader.

Routing every frame by id and sessionId, the host's notification aliases, oversize-frame
recovery, and the error an awaited request fails with.

Each function here whose first parameter is ``self`` is an ``AcpRuntime`` method: the class
binds it by name, so it reads and writes the runtime's own state on the instance, and a patch
of the method on the class or on an instance reaches every caller.

Instance fields written: ``_answer_tasks``, ``_last_activity``, ``_last_read``, ``_load_replay_frames``,
``_pending_requests``, ``_routed_requests``, ``_session_activity_at``,
``_unrouted_child_frames``.

Instance fields read: ``_acp_backend``, ``_announced_children``, ``_announced_overflow``,
``_agent_capabilities``, ``_fold_mcp_frame``, ``_follow_shared_model_picker``, ``_kas_host_auth``, ``_launch_cwd_roots``,
``_map_launch_cwd_paths``, ``_max_answer_tasks``, ``_note_workflow_step``,
``_note_workflow_step_end``, ``_mcp_secret_server``, ``_native_skill_projection``, ``_process``, ``_repeated_payloads``,
``_session_harness_states``, ``_session_inits_in_flight``, ``_session_queues``, ``_start_collectors``,
``_subagent_owner``, ``_subagent_roster_overflow``, ``_subagent_sessions``,
``_turn_active_sessions``, ``_workflow_sink``, ``mcp_connect_progress``,
``recording_allowed``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from kiro_crew import kas_registry_loopback
from kiro_crew.acp import (
    kas_agent_config_error,
    kas_background_jobs,
)
from kiro_crew.acp import kas_mcp_apps as _kas_mcp_apps
from kiro_crew.acp import kas_mcp_lazy_sign_in as _lazy_sign_in
from kiro_crew.acp import (
    kas_secret_storage,
    kas_shared_model_picker,
    kas_wait_notices,
    tool_commands,
)
from kiro_crew.acp._frame_record import record_frame
from kiro_crew.acp.client import _loggable_request_id
from kiro_crew.acp.compaction_errors import compaction_failure_detail
from kiro_crew.acp.elicitation import is_elicitation_request
from kiro_crew.acp.harness import NotificationAliases
from kiro_crew.acp.kas_agent_config_error import METHOD_KAS_CUSTOM_AGENT_CONFIG_ERROR
from kiro_crew.acp.kas_hung_start import session_answered
from kiro_crew.acp.runtime_frame_accounting import (
    _DROP_NO_SESSION,
    _ROSTER_OVERFLOW_REJECT_REASON,
    is_unread_session_start_notice,
)
from kiro_crew.acp.runtime_host_requests import _UNREGISTERED_REJECT_REASON
from kiro_crew.acp.runtime_wire import answer_read_hooks
from kiro_crew.acp.session_frame_queue import drop_superseded_if_parked, is_resent_state
from kiro_crew.acp.session_handle import (
    AcpFrameTooLarge,
    AcpModeNotFound,
    AcpRuntimeDead,
    AcpRuntimeError,
)
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.structured_error_data import OVERSIZE_REPLY_DATA
from kiro_crew.acp.transport_framing import (
    _STDOUT_BUFFER_LIMIT,
    OversizeLineUnrecoverable,
    _drain_oversize_line,
)
from kiro_crew.acp.types import (
    METHOD_AGENT_SWITCHED,
    METHOD_COMPACTION_STATUS,
    METHOD_KAS_MCP_STATUS,
    METHOD_KAS_OPEN_EXTERNAL_URL,
    METHOD_REQUEST_PERMISSION,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_WORKFLOWS
from kiro_crew.agent_spec_format import NATIVE_SKILL_ALIAS_PREFIX
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.dashboard.side_readonly_spec import _home_relative
from kiro_crew.json_line import parse_json_object_line
from kiro_crew.metrics.events import CHILD_PERMISSION_ROUTED, emit_counter

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

#: The runtime's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.runtime")


# How many in-flight request ids to name in the oversize-frame warning. A dropped
# frame can carry a response; when its head names the awaited request, that
# request fails with AcpFrameTooLarge, and otherwise its caller times out, which
# naming what was in flight at the drop makes attributable. Capped so the line
# stays bounded.
_DROP_IDS_IN_LOG = 8

# The ``id`` of a JSON-RPC envelope near the front of a dropped oversize frame. A
# numeric id only: this runtime numbers its own requests, and a string id or a
# nested mode ``"id": "<name>"`` is never one of them.
_OVERSIZE_FRAME_ID_RE = re.compile(rb'"id"\s*:\s*(\d{1,18})\s*[,}]')
# A reply envelope whose first member (after ``jsonrpc``) is its ``result`` or
# ``error``: kiro-cli's order, which writes the envelope ``id`` last.
_OVERSIZE_REPLY_FIRST_RE = re.compile(
    rb'^\s*\{\s*(?:"jsonrpc"\s*:\s*"2\.0"\s*,\s*)?"(?:result|error)"\s*:'
)
# That envelope's own ``id``, closing the line: ``,"id":N}``. A nested object's id
# would be followed by the envelope's own closing brace as well.
_OVERSIZE_TRAILING_ID_RE = re.compile(rb',\s*"id"\s*:\s*(\d{1,18})\s*\}\s*$')


def _is_replayed_turn_frame(params: object) -> bool:
    """Whether a ``session/update`` is a turn the engine replays on ``session/load``.

    KAS marks each one ``update._meta.kiro.replay: true``
    (``test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl``).
    """
    update = params.get("update") if isinstance(params, dict) else None
    meta = update.get("_meta") if isinstance(update, dict) else None
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return isinstance(kiro, dict) and kiro.get("replay") is True


def _oversize_frame_request_id(head: bytes, tail: bytes = b"") -> int | None:
    """The request id a dropped oversize frame answered, when its head or tail names one.

    A frame carrying ``"method"`` is a request or notification FROM the host, whose
    id counter is independent of ours, so it never names one of our requests.
    A host that writes the envelope ``id`` after its ``result`` (kiro-cli) has it
    only in the line's *tail*.
    """
    if _OVERSIZE_REPLY_FIRST_RE.match(head):
        # The payload opens the envelope, so an id or a "method" in the head is a
        # nested field; the envelope's own id is the last member of the line.
        if b'"method"' in tail:
            return None
        trailing = _OVERSIZE_TRAILING_ID_RE.search(tail)
        return int(trailing.group(1)) if trailing is not None else None
    if b'"method"' in head:
        return None
    match = _OVERSIZE_FRAME_ID_RE.search(head)
    if match is None:
        return None
    # The envelope's own id precedes its payload; one found after ``result`` /
    # ``error`` began is a nested field, not the envelope's.
    for key in (b'"result"', b'"error"'):
        at = head.find(key)
        if 0 <= at < match.start():
            return None
    return int(match.group(1))


# A notification envelope: ``method`` first (after ``jsonrpc``), then ``params``.
_OVERSIZE_NOTIFICATION_RE = re.compile(
    rb'^\s*\{\s*(?:"jsonrpc"\s*:\s*"2\.0"\s*,\s*)?"method"\s*:\s*"([^"\\]{1,128})"\s*,'
    rb'\s*"params"\s*:\s*\{'
)
# The ``update`` object's opening.
_OVERSIZE_UPDATE_RE = re.compile(rb'[{,]\s*"update"\s*:\s*\{')
# A JSON string, or the opening of a nested object or array.
_OVERSIZE_TOKEN_RE = re.compile(rb'"(?:[^"\\]|\\.)*"|[{\[]')
# One string member of an object. The ``{`` or ``,`` before the key keeps a quoted
# key inside a string value (``\"toolCallId\"``) from matching.
_OVERSIZE_MEMBER_RES = {
    key: re.compile(rb'[{,]\s*"' + key + rb'"\s*:\s*"((?:[^"\\]|\\.){1,512})"')
    for key in (b"sessionId", b"sessionUpdate", b"toolCallId", b"status")
}
# The update's own ``_meta``, which the engine writes last, so it closes the line
# with the update, ``params`` and the envelope.
_OVERSIZE_META_RE = re.compile(rb'[{,]\s*"_meta"\s*:\s*')
_OVERSIZE_META_CLOSES_RE = re.compile(r"\s*\}\s*\}\s*\}\s*\Z")
# The statuses of a finished call, whose update carries the call's result.
_OVERSIZE_RESULT_STATUSES = ("completed", "failed")


def _first_nested(head: bytes, start: int) -> int:
    """Where the first nested object or array after *start* opens, outside strings.

    The end of *head* when none opens there.
    """
    for token in _OVERSIZE_TOKEN_RE.finditer(head, start):
        if token.group() in (b"{", b"["):
            return token.start()
    return len(head)


def _oversize_member(head: bytes, key: bytes, start: int, end: int) -> str | None:
    """The string value of member *key* in ``head[start:end]``, if one is there."""
    found = _OVERSIZE_MEMBER_RES[key].search(head, start, end)
    if found is None:
        return None
    try:
        value = json.loads(b'"' + found.group(1) + b'"')
    except ValueError:
        return None
    return value if isinstance(value, str) else None


def _oversize_update_meta(tail: bytes) -> dict[str, Any] | None:
    """The ``_meta`` object that closes the update in the line's *tail*, else None.

    A ``_meta`` nested in it, or in a content block, does not close the update.
    """
    for found in _OVERSIZE_META_RE.finditer(tail):
        try:
            text = tail[found.end() :].decode("utf-8")
            meta, end = json.JSONDecoder().raw_decode(text)
        except ValueError:
            continue
        if isinstance(meta, dict) and _OVERSIZE_META_CLOSES_RE.match(text, end) is not None:
            return meta
    return None


def _oversize_tool_result_stand_in(
    head: bytes, tail: bytes, size: int, session_update: tuple[str, ...]
) -> bytes | None:
    """A ``tool_call_update`` line to route in place of a dropped oversize one.

    It keeps the dropped update's method, ``sessionId``, ``toolCallId`` and
    ``status``, read from the line's head, where the engine writes them ahead of
    the output, and the ``_meta`` that closes the update, read from the tail, and
    carries one text block saying the result was too large to show. ``None`` when
    the head is not a finished call's update (``completed`` or ``failed``) naming a
    session and a call, or when the tail holds no whole ``_meta`` closing the update.
    """
    envelope = _OVERSIZE_NOTIFICATION_RE.match(head)
    if envelope is None:
        return None
    method = envelope.group(1).decode("utf-8", "replace")
    if method not in session_update:
        return None
    opened = _OVERSIZE_UPDATE_RE.search(head, envelope.end())
    if opened is None:
        return None
    # Each member is read only among its object's leading string members, ahead of
    # any nested value, so a nested object's member is never taken for its own.
    # ``sessionId`` is a member of ``params``, ``update`` its first nested value.
    params_end = _first_nested(head, envelope.end())
    if params_end != opened.end() - 1:
        return None
    session_id = _oversize_member(head, b"sessionId", envelope.end() - 1, params_end)
    start = opened.end() - 1
    scalars_end = _first_nested(head, opened.end())
    kind = _oversize_member(head, b"sessionUpdate", start, scalars_end)
    tool_call_id = _oversize_member(head, b"toolCallId", start, scalars_end)
    if kind != "tool_call_update" or not session_id or not tool_call_id:
        return None
    # ``_meta`` can route the update to a sub-agent or mark it replayed, and only
    # the one that closes the update is known to be its last word, so a stand-in
    # is sent only with that ``_meta``.
    meta = _oversize_update_meta(tail)
    if meta is None:
        return None
    # Only a finished call's update is its result: a pending one is oversize for
    # its input, and an in-progress one is a slice of output still coming.
    status = _oversize_member(head, b"status", start, scalars_end)
    if status not in _OVERSIZE_RESULT_STATUSES:
        return None
    update: dict[str, Any] = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": tool_call_id,
        "status": status,
    }
    text = f"This tool result was too large to show (frame {_oversize_sizes(size)})."
    update["content"] = [{"type": "content", "content": {"type": "text", "text": text}}]
    update["_meta"] = meta
    frame = {
        "jsonrpc": "2.0",
        "method": method,
        "params": {"sessionId": session_id, "update": update},
    }
    return json.dumps(frame).encode() + b"\n"


def _oversize_frame_message(size: int) -> str:
    """The error an awaited request fails with when its reply was dropped as oversize."""
    return (
        f"The agent backend's reply was {size:,} bytes, over Kiro Crew's "
        f"{_STDOUT_BUFFER_LIMIT:,}-byte frame limit, so it was dropped. On kiro-cli, a "
        "session/new or session/load reply lists every agent in "
        f"{_home_relative(kiro_agents_dir())} with its "
        "description and welcomeMessage, so an agent package whose specs carry very large "
        "welcomeMessage text is the usual cause: trim those fields, or remove agents you "
        "do not use."
    )


#: JSON-RPC "internal error", the code a backend's own failed reply carries.
_OVERSIZE_REPLY_ERROR_CODE = -32603


def _oversize_sizes(size: int) -> str:
    """A dropped frame's size and the limit, in MB, rounded.

    The exact byte counts go to the log line the drop writes.
    """
    mb = 1024 * 1024
    return f"{size / mb:.1f} MB, limit {_STDOUT_BUFFER_LIMIT / mb:.0f} MB"


def _oversize_reply_message(size: int) -> str:
    """The one sentence a user sees when a chat prompt's reply was dropped as oversize."""
    return f"The reply was too large to show ({_oversize_sizes(size)}). Try asking for a shorter answer."


#
# kiro-cli returns this when session/set_mode names an agent it cannot resolve:
# no ``<name>.json`` in its agents directory, or one published after the process
# started, which kiro-cli 2.26.0 does not pick up. The wire shape is a
# bare -32603 "Internal error", so nothing about the frame says which.
# The name charset is bounded to what a real spec filename can hold (see
# validation of agent names elsewhere) rather than a greedy match, so a hostile
# or malformed backend string is not echoed back into a user-facing message.
_MODE_NOT_FOUND_RE = re.compile(r"""Mode ['"](?P<name>[A-Za-z0-9._-]{1,64})['"] not found""")


def _format_runtime_rpc_error(error: object) -> str:
    """Format an awaited-request JSON-RPC error into user-facing text.

    Awaited requests are the handshake ones — ``initialize``, ``session/new``,
    ``session/set_mode`` — so this is NOT the same population as
    ``client._format_acp_error``, which rewrites PROMPT-time provider failures
    (throttling, auth, 5xx) and has no branch that matches a missing agent spec.
    The two are deliberately separate rather than merged: their inputs come from
    different protocol phases and share no shape.

    Exactly one shape is rewritten today: ``Mode '<name>' not found``. Left raw it
    surfaces to the user as ``RPC error: {'code': -32603, 'message': 'Internal
    error', 'data': "Mode 'kirocrew' not found"}`` — which names an internal ACP
    concept and reads as a backend bug. For an authored spec the cause is a local
    file and the fix is one command. For a skill-view alias it is neither: the
    alias is generated, so setup does not restore it, and the file may be on
    disk but unloaded by this process, so that text names the retry and the
    projection switch instead. Every other shape falls through to the raw dict,
    so a shape nobody has classified is surfaced rather than swallowed.
    """
    if isinstance(error, dict):
        match = _MODE_NOT_FOUND_RE.search(str(error.get("data", "") or ""))
        if match:
            name = match.group("name")
            if name.startswith(NATIVE_SKILL_ALIAS_PREFIX):
                # A skill-view alias is Crew-generated, not an installed spec, so
                # setup cannot restore it, and "Mode not found" does not mean the
                # file is missing: kiro-cli also answers it for a spec that was
                # published after the process started.
                from kiro_crew.acp.skill_projection import remembered_view_source

                source = remembered_view_source(name)
                who = f"agent '{source}'" if source else "this agent"
                return (
                    f"kiro-cli could not switch to the skill view '{name}' that Kiro "
                    f"Crew generated for {who}. It may be on disk in "
                    f"{kiro_agents_dir()} but not loaded by this kiro-cli process. "
                    f"Start a new session to retry. If it keeps failing, turn "
                    f"projection off with kirocrew config set "
                    f"agent.native_skill_projection false (or "
                    f"KIROCREW_NATIVE_SKILL_PROJECTION=0 in the gateway's "
                    f"environment) and restart the gateway."
                )
            # ``--clean`` is not the repair: it skips merging the existing
            # config, so it drops the operator's own MCP servers and tools.
            return (
                f"Agent spec '{name}' is not installed: kiro-cli found no "
                f"'{name}.json' in {kiro_agents_dir()}. Every turn fails until it "
                f"is restored — repair with `kirocrew setup --agent-only`, "
                f"then restart the gateway."
            )
    return f"RPC error: {error}"


def _runtime_rpc_exception(error: object) -> AcpRuntimeError:
    """The exception an awaited request fails with; :func:`_format_runtime_rpc_error`'s text.

    A missing mode is an :class:`AcpModeNotFound` carrying the name, so the
    ``set_mode`` path can recover from a skill-view alias the host has not
    loaded yet without parsing the sentence it would show a user.
    """
    message = _format_runtime_rpc_error(error)
    if isinstance(error, dict):
        match = _MODE_NOT_FOUND_RE.search(str(error.get("data", "") or ""))
        if match:
            return AcpModeNotFound(message, match.group("name"))
    exc = AcpRuntimeError(message)
    # The error frame itself, for a caller that reads more than the sentence (the
    # model-substitution advisory a refused ``session/new`` carries).
    exc.rpc_error = error
    return exc


#: The reason a child's question declined with no turn of its owner running is
#: recorded under, as the permission answer's ``owner_no_active_turn``.
_CHILD_QUESTION_DECLINE_REASON = "owner_no_active_turn"


def _audit_child_question_declined(
    runtime: AcpRuntime,
    msg: JsonRpcMessage,
    owner: str,
    child_sid: str,
    reason: str = _CHILD_QUESTION_DECLINE_REASON,
) -> None:
    """SEL-record a child's declined question, off the loop and before the reply.

    Under the operation every elicitation decision is recorded under
    (``ELICITATION_AUDIT_TOOL``), keyed on the owner's session (the child's own,
    when no owner is known), naming the child and *reason*. The decision is
    already made, so a failed record is logged and nothing else.
    """
    from kiro_crew.acp.elicitation import ELICITATION_DECLINE
    from kiro_crew.acp.session_handle_elicitation import ELICITATION_AUDIT_TOOL

    request_id = msg.id if isinstance(msg.id, (str, int)) else ""
    session_key = f"acp:{owner or child_sid}"

    def _audit() -> None:
        try:
            from kiro_crew.sel import sel

            sel().log_tool_invocation(
                session_key=session_key,
                agent="kirocrew",
                source="acp_runtime",
                tool_name=ELICITATION_AUDIT_TOOL,
                outcome=ELICITATION_DECLINE,
                request_id=request_id,
                metadata={"reason": reason, "child_session_id": child_sid},
            )
        except Exception:
            logger.exception("SEL audit for a child's declined question failed")

    task = asyncio.ensure_future(asyncio.to_thread(_audit))
    runtime._audit_tasks.add(task)
    task.add_done_callback(runtime._audit_tasks.discard)


async def _decline_child_question(
    runtime: AcpRuntime,
    msg: JsonRpcMessage,
    owner: str,
    child_sid: str,
    reason: str = _CHILD_QUESTION_DECLINE_REASON,
) -> None:
    """Decline a child's question no turn of its owner can show. Never raises.

    Recorded first (:func:`_audit_child_question_declined`), then answered. Bounded
    as the permission auto-answer is: a write that cannot land in 30s means the
    backend is not reading, so the runtime is marked dead.
    """
    from kiro_crew.acp.elicitation import ELICITATION_DECLINE, elicitation_reply

    _audit_child_question_declined(runtime, msg, owner, child_sid, reason)
    reply = elicitation_reply(msg.method, ELICITATION_DECLINE, person=False)
    try:
        await asyncio.wait_for(runtime.send_response(msg.id, reply), timeout=30.0)
    except asyncio.TimeoutError:
        runtime._mark_dead(
            "question-decline write stalled (backend not reading)", stdin_stalled=True
        )
    except Exception:  # noqa: BLE001 - an answer task must not raise into the loop
        logger.debug("declining a child's question failed", exc_info=True)


async def _route_owned_child_frame(
    self: AcpRuntime, msg: JsonRpcMessage, session_id: str, owner: str
) -> None:
    """Deliver one backend-child frame to the registered session that owns it.

    The two child routes share this governance: the ownerless roster's child on a
    single-session runtime, and a child announced on its owner's own session.

    A permission REQUEST is routed only while the owner has an in-flight prompt
    (an outstanding routed request = the dispatch loop is consuming the queue).
    Between turns nothing reads the queue until the next prompt's drain, so a
    background child's request would sit unanswered -- the original hang with
    extra steps. It is answered fail-closed NOW instead. A child's question
    (an elicitation request) is declined then, for the same reason.

    An owner whose queue reads turns the agent starts on its own (a watched
    ``AgentTurnQueue``, claude) has a reader between turns too: the frame goes to
    that queue, so a background child's request opens a turn and an approval card
    there rather than being refused. Not while that queue can open no turn (a
    prompt whose reader left before its terminal): the request is answered
    fail-closed as for any owner with no reader.
    """
    opens_turn = getattr(self._session_queues.get(owner), "opens_turn", None)
    _owner_turn_active = owner in self._turn_active_sessions or (
        opens_turn is not None and opens_turn(msg)
    )
    # The child is working for its owner whatever happens to the frame below --
    # answered, routed or dropped between turns -- so it counts as the owner's
    # activity, which keeps the owner off the idle sweep.
    self._session_activity_at[owner] = time.monotonic()
    if is_elicitation_request(msg) and not _owner_turn_active:
        self._unrouted_child_frames += 1
        # The one answer-task set and its bound, as the permission answer below.
        if not await self._wait_for_answer_capacity(
            msg,
            request_kind="child question",
            session_id=session_id,
            audit_reason="answer_task_cap_runtime_dead",
        ):
            return
        _t = asyncio.ensure_future(_decline_child_question(self, msg, owner, session_id))
        self._answer_tasks.add(_t)
        _t.add_done_callback(self._answer_tasks.discard)
        await asyncio.sleep(0)
    elif msg.id is not None and msg.is_method(METHOD_REQUEST_PERMISSION) and not _owner_turn_active:
        self._unrouted_child_frames += 1
        await self._spawn_answer_task(
            msg,
            session_id,
            # Registered + announced — the owner just has no in-flight prompt.
            # A distinct SEL tag keeps normal background-child behavior
            # distinguishable from a real misconfiguration in the audit trail.
            reason="owner_no_active_turn",
        )
        # Yield so spawned answer tasks actually RUN between frames: with 129+
        # frames already buffered, readline() returns without suspending, and
        # the reader would hit the flood cap before any answer task had a
        # chance to complete — falsely killing a responsive runtime. One
        # loop-tick lets quick answers drain; a genuinely wedged backend still
        # accumulates blocked tasks and trips the cap.
        await asyncio.sleep(0)
    elif not _owner_turn_active:
        # An UPDATE between the owner's turns (either session/update spelling).
        # Nothing reads the queue until the next prompt's dispatch loop, and
        # _run_turn clears the per-toolCallId caches at turn start and then
        # discards stale non-permission frames from the queue — so a
        # between-turns update can never contribute a cache write or an activity
        # event. Queueing it would only grow an unbounded queue in gateway memory
        # while the slot idles (session queues have no depth cap). Unlike a
        # REQUEST there is no protocol obligation to answer, so take the
        # counted-drop path.
        self._note_dropped_frame(session_id, msg.method)
    else:
        # Hang-resilience series: a child permission request delivered to the
        # mode-parity pipeline. Counted so routed requests are observable next to
        # the dropped-frame counter — a permission request that is neither routed
        # nor answered leaves its crew waiting on a prompt nobody can see.
        if msg.id is not None and msg.is_method(METHOD_REQUEST_PERMISSION):
            emit_counter(CHILD_PERMISSION_ROUTED, {"surface": "runtime"})
        await self._session_queues[owner].put(msg)


async def _answer_unread_user_input(runtime: AcpRuntime, request_id: int | str) -> None:
    """Answer a ``_kiro/userInput`` nobody can see as "no person could answer".

    Off the reader loop, like ``_answer_ownerless_request``: a stalled stdin drain
    must not block stdout demux. A dead runtime has nobody left to answer.
    """
    # Here, not at module top: only a workflow sink's step question reaches this.
    from kiro_crew.kas_workflows.asks import user_input_no_answer

    try:
        await runtime.send_response(request_id, user_input_no_answer(person=False))
    except AcpRuntimeDead:
        pass


def _log_ownerless_compaction_failure(runtime: AcpRuntime, msg: JsonRpcMessage) -> None:
    """Record a failed compaction that names no session, once, before it is fanned out.

    No session owns the copies, so no session's dispatch loop logs one."""
    if msg.method != METHOD_COMPACTION_STATUS or not runtime.recording_allowed:
        return
    params = msg.params if isinstance(msg.params, dict) else {}
    status = params.get("status")
    status_type = status.get("type", "") if isinstance(status, dict) else str(status)
    if status_type == "failed":
        logger.warning(
            "Compaction failed on an unnamed session: %s",
            compaction_failure_detail(params, with_raw=True),
        )


async def _reader_loop(self: AcpRuntime) -> None:
    """Single reader task — owns stdout exclusively. Routes frames by type.

    Routing:
      1. Response with id in _pending_requests → resolve Future
      2. Response with id in _routed_requests → put in session queue
      3. An agent file kiro-cli could not load (_kiro/customAgent/config_error)
         → logged once per process, never routed
      4. Notification with params.sessionId → session queue
      5. Request (method + id) with no sessionId → answered ONCE at
         connection level (-32601), never broadcast
      6. No sessionId → broadcast to all queues
    """
    assert self._process and self._process.stdout
    stdout = self._process.stdout
    # This host's spellings for the three aliasable inbound events, read ONCE
    # per reader rather than per frame: they are fixed for the process's life
    # and this is the hot demux path.
    _aliases = self._notification_aliases()
    _session_update = _aliases.session_update
    _subagent_list_update = _aliases.subagent_list_update
    _mcp_init = _aliases.mcp_init
    # Children announced ON a session exist only for a host that asked for them:
    # one whose handshake declares clientCapabilities.subagents (today codex).
    # Read off the harness's own declaration, never off the backend's identity.
    # A backend with no runtime harness declared nothing, so it learns none; the
    # reader must not die over a question only this route asks.
    try:
        _announces_children = "subagents" in self._harness.client_capabilities
    except ValueError:
        _announces_children = False
    # A host whose own workflow engine opens step sessions Crew never registered
    # (``ACP_BACKENDS_NATIVE_WORKFLOWS``, today KAS): each step is learned from its
    # ``node_start`` and routed to the run's parent (``_note_workflow_step``). Only with
    # the runtime fabric on: off, no step is learned and its frames take main's path.
    from kiro_crew.edition_locks import runtime_fabric_on

    _learns_workflow_steps = (
        self._acp_backend in ACP_BACKENDS_NATIVE_WORKFLOWS and runtime_fabric_on()
    )
    # The step frames, loaded only for that runtime (main loads no workflow module
    # here). The ends are a tuple: a peer's ``method`` may be a list or an object.
    _step_start: str | None = None
    _step_ends: tuple[str, ...] = ()
    if _learns_workflow_steps:
        from kiro_crew.kas_workflows import wire as _wf

        _step_start, _step_ends = _wf.NOTIFY_NODE_START, (
            _wf.NOTIFY_NODE_COMPLETE,
            _wf.NOTIFY_RUN_COMPLETE,
        )
    # The host's reader of its own session frames, resolved once with the
    # declaration above; a backend with no runtime harness reads none.
    try:
        _take_session_frame = self._harness.take_session_frame
    except ValueError:
        _take_session_frame = None
    # The live map, never a copy: sessions register after the reader starts.
    # Read with getattr: a runtime built without __init__ has none.
    _harness_states: dict[str, Any] = getattr(self, "_session_harness_states", {})

    try:
        while True:
            stand_in: bytes | None = None
            try:
                line = await stdout.readuntil(b"\n")
            except asyncio.IncompleteReadError as exc:
                # EOF, possibly holding a trailing unterminated line. Keep
                # readline()'s old shape: hand the partial to the parser, and
                # an empty partial falls through to the exit branch below.
                line = exc.partial
            except asyncio.LimitOverrunError as exc:
                # ONE oversize frame must not kill the demux — same invariant
                # as the non-dict and non-numeric-id guards below. Tearing
                # the runtime down here ends EVERY multiplexed session
                # mid-turn, which is what users see as "process exited /
                # chat failure" after a single huge tool result.
                #
                # _drain_oversize_line consumes the whole line THROUGH its
                # terminating newline and discards it, so the stream is back
                # on a frame boundary and no byte-slice of the oversize line
                # ever reaches json.loads. Its budget is per call and needs no
                # cross-iteration state, because every call that returns ends
                # on a boundary — so a replay of oversize-but-terminated
                # frames is survivable frame after frame.
                #
                # An awaited request whose response was in a dropped frame is
                # never orphaned: when the frame's head names it, it fails at
                # once with AcpFrameTooLarge (below); otherwise
                # _send_and_await's wait_for(timeout=...) ends it, and the ids
                # in flight at the drop are logged so that timeout is
                # attributable.
                head = bytearray()
                tail = bytearray()
                try:
                    dropped = await _drain_oversize_line(stdout, exc, head=head, tail=tail)
                except asyncio.IncompleteReadError:
                    # The same observed EOF as the empty-line branch below,
                    # reached with a torn frame in hand; the exit is confirmed
                    # and retired the same way.
                    self._mark_dead("stdout closed mid-oversize-line")
                    await self._retire_tracking_after_exit()
                    return
                except OversizeLineUnrecoverable as fatal:
                    logger.error("stdout unrecoverable: %s", fatal)
                    self._mark_dead(f"stdout overrun: {fatal}")
                    return
                logger.warning(
                    "dropped an oversize stdout frame (%d bytes); resynced at "
                    "next frame (in-flight awaited=%s routed=%s): %s",
                    dropped,
                    sorted(self._pending_requests)[:_DROP_IDS_IN_LOG],
                    sorted(self._routed_requests)[:_DROP_IDS_IN_LOG],
                    exc,
                )
                # A reply to an awaited request fails THAT request now, with
                # the size and the limit, instead of the timeout it would
                # otherwise hit much later under an unrelated name.
                req_id = _oversize_frame_request_id(bytes(head), bytes(tail))
                pending = self._pending_requests.get(req_id) if req_id is not None else None
                if pending is not None and not pending.done():
                    self._pending_requests.pop(req_id, None)
                    pending.set_exception(AcpFrameTooLarge(_oversize_frame_message(dropped)))
                    continue
                # A routed request (a chat prompt) has no future: its session
                # reads the reply off its queue and would wait for it forever.
                # Hand that session an error reply in the dropped one's place.
                session_id = self._routed_requests.pop(req_id, None) if req_id is not None else None
                if session_id and session_id in self._session_queues:
                    await self._session_queues[session_id].put(
                        JsonRpcMessage(
                            id=req_id,
                            error={
                                "code": _OVERSIZE_REPLY_ERROR_CODE,
                                "message": _oversize_reply_message(dropped),
                                "data": OVERSIZE_REPLY_DATA,
                            },
                        )
                    )
                    continue
                # A tool result is routed as a stand-in naming the same call, so
                # the call shows that its output was too large instead of an
                # empty result. Any other dropped frame is gone.
                stand_in = _oversize_tool_result_stand_in(
                    bytes(head), bytes(tail), dropped, _session_update
                )
                if stand_in is None:
                    continue
                line = stand_in

            if not line:
                # EOF usually lands before the reap, and this reason is the text
                # every pending caller receives, so the exit is waited for first,
                # under the bound the retire below uses. A wait that times out or
                # cannot run (as the retire treats one) leaves the status unread,
                # and the reason then says ``<not reaped>``, never ``rc=None``.
                process = self._process
                rc: object = "?"
                if process is not None:
                    if process.returncode is None:
                        try:
                            await asyncio.wait_for(process.wait(), self._KILL_REAP_TIMEOUT)
                        except Exception:
                            logger.debug("AcpRuntime: exit status unread at EOF", exc_info=True)
                    rc = self._RC_NOT_REAPED if process.returncode is None else process.returncode
                self._mark_dead(self._exit_reason(rc))
                # The one death path that OBSERVES the exit rather than
                # causing it. ``kill()`` retires the registry entries after
                # its own reap; nothing else did, so an externally killed
                # root stayed in ``kiro_session_pids.txt`` until the
                # periodic sweep's next tick -- up to 300s of a dead pid a
                # reaper could resignal.
                await self._retire_tracking_after_exit()
                return

            self._last_activity = self._last_read = time.monotonic()

            # Only a JSON object is a frame. Every other line is skipped here
            # and never reaches the crash arm below, which would mark this
            # single-owner reader dead and end EVERY multiplexed session:
            # text that is not JSON, a bare scalar or array (`123`, `"foo"`,
            # `[1,2]`, `null`), nesting past the decoder's ceiling
            # (RecursionError), and an integer past the int-string digit
            # limit. Bytes that are not UTF-8 decode with replacement, as in
            # AcpClient._read_message, so one bad byte inside a string costs
            # that character, not the frame.
            parsed = parse_json_object_line(line, errors="replace")
            if parsed is None:
                if self.recording_allowed:
                    logger.debug("stdout line that is not a JSON object: %s", line[:200])
                continue
            data: dict[str, Any] = parsed

            # Opt-in raw-frame recording for the replay corpus. A no-op
            # unless KIROCREW_ACP_RECORD_FRAMES names a directory: it
            # returns before awaiting anything, so an ordinary run pays one
            # env lookup. When it IS set the frame is queued for the
            # recorder's own writer thread rather than written here,
            # because a filesystem syscall on this loop stalls every
            # multiplexed session. It never raises -- see
            # kiro_crew.acp._frame_record.
            # A secret-storage frame is never recorded: its value is an MCP
            # OAuth grant, and the recorder's redaction is best-effort.
            # A stand-in is Crew's own frame, not the host's, so it is not recorded.
            if (
                self.recording_allowed
                and stand_in is None
                and not kas_secret_storage.is_secret_method(data.get("method"))
            ):
                await record_frame(self._acp_backend, data, len(line))

            projection = getattr(self, "_native_skill_projection", None)
            if projection is not None:
                data = projection.frame(data)
            if self._launch_cwd_roots:
                self._map_launch_cwd_paths(data)
            msg = JsonRpcMessage.from_dict(data)
            # The result path reads a stand-in as output that was dropped.
            msg.output_dropped = stand_in is not None
            if tool_commands.is_tool_call_frame(data):
                tool_commands.note_tool_call(self)

            # Route responses: a frame with an id and a ``result`` member or an
            # error. A success may carry ``"result": null``, which parses to None
            # like an absent result, so the member is read off the frame itself.
            if msg.id is not None and ("result" in data or msg.error is not None):
                # JSON-RPC allows string ids, and this runtime only ever
                # issues int ids — but the id in the response is agent-
                # controlled. int("req-1") / int([...]) raises ValueError/
                # TypeError, which the catch-all below turns into
                # _mark_dead, poisoning EVERY multiplexed session over one
                # unmatched frame. Same invariant as the non-dict guard
                # above: skip the frame, don't kill the demux.
                try:
                    req_id = msg.id if isinstance(msg.id, int) else int(msg.id)
                except (TypeError, ValueError, OverflowError):
                    # OverflowError: json parses 1e9999 to float("inf"),
                    # which int() rejects differently from a bad string.
                    #
                    # Left per-frame on purpose (same for the unmatched-id
                    # line below), unlike the two session-routing drops:
                    # here the ID is the whole diagnostic value, and it is a
                    # distinct value per frame — aggregating by it would give
                    # the counter an unbounded key space, while aggregating
                    # without it would throw away the only datum that
                    # identifies the correlation bug. Both branches also
                    # require a response-shaped frame, i.e. one per request
                    # THIS runtime issued (bounded by turns), so neither has
                    # the after-teardown steady state that made the
                    # unknown-session line a flood.
                    logger.debug("Response with non-numeric id %r dropped", msg.id)
                    continue

                # Check awaited requests first (init, session/new, set_mode)
                future = self._pending_requests.pop(req_id, None)
                answered = answer_read_hooks(self).pop(req_id, None)
                if future and not future.done():
                    if msg.error:
                        future.set_exception(_runtime_rpc_exception(msg.error))
                    else:
                        future.set_result(msg.result or {})
                        if answered is not None:
                            # Before the next line is read, so what it queues sits
                            # in stdout order with the session's frames.
                            try:
                                answered()
                            except Exception:
                                logger.debug("an answer-read hook failed", exc_info=True)
                    continue

                # Check routed requests (prompt response → session queue)
                session_id = self._routed_requests.pop(req_id, None)
                if session_id and session_id in self._session_queues:
                    await self._session_queues[session_id].put(msg)
                    continue

                logger.debug("Unmatched response id=%d", req_id)
                continue

            # Inbound server→client REQUEST (method + id, no result/error).
            # A connection-level request Crew answers ITSELF is one this host's
            # harness names, and today that is the engine's credential callback
            # (_kiro/auth/getAccessToken) — answered only on a process spawned
            # with Crew as the auth owner (see _resolve_spawn_plan /
            # kas_transport.build_kas_argv). It carries no sessionId — the
            # first one arrives before session/new has even returned — so it is
            # handled here, OFF this loop: resolving and possibly refreshing a
            # token must not block stdout demux for every other multiplexed
            # session. On a cli-owned spawn the frame never arrives, and a
            # method the harness does not name falls through to the -32601
            # ownerless answer below rather than ever being paid with a
            # credential. The harness resolves that list from
            # ACP_BACKENDS_HOST_AUTH_CALLBACK, so it and this guard cannot
            # disagree about who answers what.
            if (
                msg.id is not None
                and msg.result is None
                and msg.error is None
                and self._kas_host_auth
                and msg.method in self._harness.host_answered_methods
            ):
                # Same bounded progress-or-dead admission as permission
                # answers: this is a request, so the counted-drop path that
                # is valid for notifications is not — and it shares the one
                # answer-task set so the combined total stays under the real
                # resource ceiling.
                if not await self._wait_for_answer_capacity(msg, request_kind="KAS auth"):
                    continue
                _auth_task = asyncio.ensure_future(
                    self._answer_host_request(msg.id, msg.method or "", msg.params)
                )
                self._answer_tasks.add(_auth_task)
                _auth_task.add_done_callback(self._answer_tasks.discard)
                continue
            # The consent URL of an MCP sign-in this runtime started. It
            # names no session, so it is answered here and handed to the
            # session that owns the sign-in; a host that never declared the
            # capability falls through to the -32601 answer below.
            if (
                msg.id is not None
                and msg.result is None
                and msg.error is None
                and msg.method == METHOD_KAS_OPEN_EXTERNAL_URL
                and self._harness.opens_external_urls
            ):
                if not await self._wait_for_answer_capacity(msg, request_kind="MCP sign-in"):
                    continue
                _url_task = asyncio.ensure_future(
                    self._answer_open_external_url(msg.id, msg.params)
                )
                self._answer_tasks.add(_url_task)
                _url_task.add_done_callback(self._answer_tasks.discard)
                continue
            # The engine's MCP sign-in store, answered only on a process whose
            # handshake declared secretStorage; otherwise -32601 below.
            if (
                msg.id is not None
                and msg.result is None
                and msg.error is None
                and kas_secret_storage.is_secret_method(msg.method)
                and self._mcp_secret_server is not None
            ):
                if not await self._wait_for_answer_capacity(msg, request_kind="MCP secret"):
                    continue
                _secret_task = asyncio.ensure_future(
                    self._answer_secret_request(
                        self._mcp_secret_server, msg.id, msg.method or "", msg.params
                    )
                )
                self._answer_tasks.add(_secret_task)
                _secret_task.add_done_callback(self._answer_tasks.discard)
                continue
            # The end of a mid-session sign-in. It names no session, so it goes
            # only to the one that was shown the link, never to every session.
            if (
                msg.id is None
                and msg.method == _lazy_sign_in.METHOD_KAS_MCP_OAUTH_COMPLETED
                and self._harness.opens_external_urls
            ):
                await _lazy_sign_in.settle_mid_session_sign_in(self, msg.params)
                continue
            # Any other request that arrives without a sessionId is
            # unroutable and is answered -32601 by
            # _answer_ownerless_request below, rather than being left to
            # hang.

            # A harness-native workflow engine's run notifications name a
            # run, not a session (node_start names the STEP's session, which
            # is registered nowhere). On a runtime whose owner installed a
            # sink they go to it, never to the session demux below: a
            # broadcast would hand one run's progress to every tenant.
            _sink = self._workflow_sink
            if (
                _sink is not None
                and msg.id is None
                and msg.method
                and _sink.claims_notification(msg.method)
            ):
                if runtime_fabric_on():
                    from kiro_crew.acp import front_upgrade_fabric

                    front_upgrade_fabric.note_step(self, msg.params)
                try:
                    _sink.on_notification(
                        msg.method, msg.params if isinstance(msg.params, dict) else {}
                    )
                except Exception:  # noqa: BLE001 -- one frame must not cost the demux
                    logger.warning(
                        "workflow sink failed on %s; frame dropped",
                        _loggable_request_id(msg.method),
                        exc_info=True,
                    )
                continue
            if (
                _sink is not None
                and msg.id is None
                and msg.method
                and _sink.watches_notification(msg.method)
            ):
                # Seen by the sink, then routed below as usual.
                try:
                    _sink.on_watched_notification(
                        msg.method, msg.params if isinstance(msg.params, dict) else {}
                    )
                except Exception:  # noqa: BLE001 -- the frame still routes
                    logger.warning(
                        "workflow sink failed watching %s",
                        _loggable_request_id(msg.method),
                        exc_info=True,
                    )

            # Route notifications by sessionId
            session_id = (msg.params or {}).get("sessionId")
            if session_id is not None and not isinstance(session_id, str):
                # A list or dict id is unhashable and would crash the reader below.
                self._note_dropped_frame(session_id, msg.method)
                continue
            # Read before routing, so a snapshot for a session that is not
            # registered yet (or any more) still says the shared queue moved.
            # Read with getattr: a runtime built without __init__ has none.
            _progress = getattr(self, "mcp_connect_progress", None)
            if _progress is not None:
                _progress.observe(msg)
            if msg.is_method(METHOD_KAS_MCP_STATUS):
                session_answered(self)
            if session_id:
                # The session's MCP report follows the frame HERE, once, whoever
                # reads it off the session's queue later and whether or not a
                # turn is running.
                self._fold_mcp_frame(session_id, msg)
                if msg.id is None:
                    # Kept here: these arrive before the session they name is
                    # registered, and its start reads them if its servers fail.
                    kas_registry_loopback.note_sandbox_frame(msg.method, msg.params)
                    if runtime_fabric_on():
                        from kiro_crew.mcp_gateway import http_rule

                        # The session's verdict on the HTTP front reads the same two;
                        # note_frame keeps only those, and skips a method that is not
                        # a string (an unhashable one never reaches a lookup here).
                        http_rule.note_frame(self, msg.method, msg.params)
                        from kiro_crew.acp import front_upgrade_fabric

                        front_upgrade_fabric.note_call(self, session_id, msg.params)
                        if msg.method in _session_update:
                            # Before the link of a sign-in the call may meet, which the
                            # reader takes later on this same stream.
                            from kiro_crew.acp import kas_mcp_open_calls_fabric

                            kas_mcp_open_calls_fabric.note_frame(self, session_id, msg.params)
                elif runtime_fabric_on():
                    from kiro_crew.acp import kas_unread_hooks_fabric

                    # The engine waits for this answer with no limit of its own.
                    if await kas_unread_hooks_fabric.answered(self, session_id, msg):
                        continue
            # Counted here, once a frame: it names no session, so each session gets it.
            kas_wait_notices.count_wait(msg)
            if msg.id is None and msg.method == METHOD_KAS_CUSTOM_AGENT_CONFIG_ERROR:
                # An agent file kiro-cli skipped. It arrives before the
                # session/new response, while the session it names is not
                # registered, and it is about a file every session shares, so
                # it is logged here rather than routed. Only a report past the
                # log's cap is counted as a drop.
                if not kas_agent_config_error.report(msg.params):
                    self._note_dropped_frame(session_id or _DROP_NO_SESSION, msg.method)
                continue
            if msg.id is None and msg.method == kas_shared_model_picker.STATE_NOTIFICATION:
                # The engine pushed a configuration view. A connection view from an
                # engine that serves the shared picker carries the account's hidden
                # models, which may have changed on another client; it is recorded
                # for the chat picker as a task, since the vault read must not hold
                # this loop, under the same cap as the other answer tasks. A session
                # view, a view without the row, or an engine that does not serve the
                # picker holds nothing Crew reads, so it is dropped here uncounted:
                # the engine pushes several at every start, and counting them buried
                # real routing loss in ``method_class=other``. Only a view the cap
                # turns away is a counted drop, since its row is then lost.
                if (
                    not kas_shared_model_picker.serves_shared_picker(self._agent_capabilities)
                    or kas_shared_model_picker.hidden_models_from_state(msg.params) is None
                ):
                    continue
                if len(self._answer_tasks) >= self._max_answer_tasks:
                    self._note_dropped_frame(_DROP_NO_SESSION, msg.method)
                    continue
                _picker_task = asyncio.ensure_future(self._follow_shared_model_picker(msg.params))
                self._answer_tasks.add(_picker_task)
                _picker_task.add_done_callback(self._answer_tasks.discard)
                continue
            if _learns_workflow_steps and msg.id is None and msg.method == _step_start:
                self._note_workflow_step(msg.params or {})
            elif _learns_workflow_steps and msg.id is None and msg.method in _step_ends:
                self._note_workflow_step_end(msg.method, msg.params or {})
            if not session_id and _subagent_list_update and msg.method == _subagent_list_update:
                # Snapshot backend-internal subagent session ids before the
                # broadcast below delivers the frame to the UI consumers.
                # Each frame carries the FULL current list, so replace.
                self._snapshot_subagent_sessions(msg.params or {})
            if session_id:
                # A frame tagged with a sessionId belongs to exactly one
                # session. Route to it if registered; otherwise DROP it.
                # Broadcasting a known-but-unregistered session's frame to
                # every other session would be cross-talk.
                if (
                    _take_session_frame is not None
                    and _take_session_frame(_harness_states.get(session_id), msg) is True
                ):
                    # Read into that session's own harness state, as the host
                    # reads it (``HarnessAdapter.take_session_frame``).
                    continue
                _child_frame = (
                    msg.is_method(METHOD_REQUEST_PERMISSION) or msg.method in _session_update
                )
                if (
                    _announces_children
                    and msg.method in _session_update
                    # Learn a child announced on this frame BEFORE routing it,
                    # so the child's own first frame already has a route.
                    and not self._note_announced_child(session_id, msg.params or {})
                ):
                    # The route map is full, so this child's frames could never
                    # reach its owner. Drop the announcement too, or the owner
                    # would draw a card that never shows output.
                    self._note_dropped_frame(session_id, msg.method)
                    continue
                queue = self._session_queues.get(session_id)
                _announced_owner = self._announced_children.get(session_id)
                if (
                    msg.id is not None
                    and msg.is_method(METHOD_REQUEST_PERMISSION)
                    and self._harness.holds_replayed_permission(session_id)
                ):
                    await self._spawn_answer_task(msg, session_id)
                elif queue is not None and _kas_mcp_apps.take_app_ask(self, session_id, msg):
                    # An MCP App view's call asked a person, between turns or
                    # not: the card's route shows it (AppChannel.ask_route).
                    self._session_activity_at[session_id] = time.monotonic()
                elif queue is not None:
                    if msg.is_method(METHOD_AGENT_SWITCHED):
                        self._note_switched_model(session_id, msg.params)
                    if not is_resent_state(msg):
                        # The engine re-sends that state to idle sessions too, so
                        # it must not keep one off the idle sweep.
                        self._session_activity_at[session_id] = time.monotonic()
                    # An idle session holds every frame until its next turn:
                    # its catalogs share one copy with the frames before it,
                    # and a parked queue keeps one of each re-sent state.
                    self._repeated_payloads.share(msg)
                    if isinstance(queue, KasJobsFrameQueue):
                        # A background job's state is recorded here, before any
                        # reader: a between-turns frame reaches no turn (the
                        # pre-turn drain discards it), and the record must not
                        # depend on one (``kas_background_jobs.observe_frame``).
                        kas_background_jobs.observe_frame(
                            session_id, msg, kas_background_jobs.runtime_tag(self)
                        )
                    drop_superseded_if_parked(queue, msg)
                    await queue.put(msg)
                elif (
                    _announced_owner is not None
                    and _announced_owner in self._session_queues
                    and (_child_frame or is_elicitation_request(msg))
                ):
                    # A child announced ON a registered session (codex-acp's
                    # native subagents, claude-agent-acp's Agent-tool children).
                    # The announcing frame named its owner, so this routes even
                    # while other sessions share the runtime; the governance
                    # below is the roster route's. A child's question
                    # (``elicitation/create``) routes too: it waits on an answer.
                    await self._route_owned_child_frame(msg, session_id, _announced_owner)
                elif (
                    session_id in self._subagent_sessions
                    and self._subagent_owner is not None
                    and list(self._session_queues) == [self._subagent_owner]
                    and _child_frame
                ):
                    # A frame for a backend-internal subagent the backend
                    # itself announced via `subagent/list_update`, on a
                    # runtime with an UNAMBIGUOUS consumer (exactly one
                    # registered session — the dashboard-slot shape).
                    #
                    # - session/update — under EITHER spelling: kiro-cli
                    #   2.21.x emits child updates as the extension method
                    #   `_kiro.dev/session/update` where earlier versions
                    #   used plain `session/update`. Routed so the
                    #   consumer's per-toolCallId caches capture the
                    #   child's REAL command bytes; the handle re-tags
                    #   them as crew activity, never as parent transcript.
                    #   Both spellings must route: a dropped child update
                    #   leaves the caches empty, child MCP identity
                    #   unverified, and every auto-approve path falls to
                    #   the interactive card.
                    # - session/request_permission: routed so the child's
                    #   approval flows through the exact policy pipeline a
                    #   main-agent approval takes — with the command bytes
                    #   above, mode behavior (normal/read/trust/yolo) is
                    #   IDENTICAL to the main agent's. Dropping a REQUEST
                    #   is never an option: it strands the backend's
                    #   response oneshot and wedges the child's whole tool
                    #   batch until process teardown, with every approval in
                    #   that batch hanging invisibly for as long as that
                    #   runtime lives.
                    #
                    # With several registered sessions the frame names no
                    # owner; a permission request then falls to the
                    # fail-closed auto-answer below and updates are
                    # counted drops as before.
                    await self._route_owned_child_frame(msg, session_id, self._subagent_owner)
                elif (
                    # Only an id the sink can key its one answer on (int or str);
                    # any other falls to the fail-closed answer below.
                    isinstance(msg.id, (int, str))
                    and _sink is not None
                    and msg.method
                    and _sink.claims_step_request(session_id, msg.method)
                ):
                    # A request on a workflow STEP's session, which the
                    # harness opened itself. The sink that owns this runtime
                    # recognised the step and now owes the one answer, so the
                    # fail-closed auto-reject below does not run. Admitted
                    # under the same bound as every other answer so a
                    # flooding backend still trips the dead-pipe cap, and a
                    # refusal there is recorded as ``_spawn_answer_task``'s is.
                    # A replay of a request the sink still owes (a
                    # ``session/load``) is its first reading's: no capacity,
                    # no second decision or row.
                    if _sink.holds_step_request(msg.id):
                        continue
                    if not await self._wait_for_answer_capacity(
                        msg,
                        request_kind="workflow step",
                        session_id=session_id,
                        audit_reason="answer_task_cap_runtime_dead",
                    ):
                        continue
                    try:
                        _step_task = _sink.on_step_request(
                            msg.id,
                            session_id,
                            msg.method,
                            msg.params if isinstance(msg.params, dict) else {},
                        )
                        if _step_task is not None:
                            # Counted with every other answer this runtime owes,
                            # so the capacity check above bounds them too.
                            self._answer_tasks.add(_step_task)
                            _step_task.add_done_callback(self._answer_tasks.discard)
                    except Exception:  # noqa: BLE001 -- answer rather than strand
                        logger.warning(
                            "workflow sink failed on a step request; auto-rejecting",
                            exc_info=True,
                        )
                        if msg.method == "_kiro/userInput":
                            # A question has no reject option: the permission
                            # fallback would send ``cancelled``, which KAS reads
                            # as yes. Recorded first, as a child's declined
                            # question is (``_decline_child_question``).
                            # Its id in the safe shape every step row uses.
                            from kiro_crew.kas_workflows import router_answers

                            _row = dataclasses.replace(msg, id=router_answers.log_id(msg.id))
                            _audit_child_question_declined(
                                self, _row, "", session_id, "workflow_sink_error"
                            )
                            _q = asyncio.ensure_future(_answer_unread_user_input(self, msg.id))
                            self._answer_tasks.add(_q)
                            _q.add_done_callback(self._answer_tasks.discard)
                        else:
                            await self._spawn_answer_task(
                                msg, session_id, reason="workflow_sink_error"
                            )
                elif msg.id is not None and msg.is_method(METHOD_REQUEST_PERMISSION):
                    # Unannounced, ambiguous, or announced past the
                    # recognition cap: nobody on this client can see or
                    # answer the prompt — answer NOW with the request's own
                    # least-destructive reject option so the backend
                    # subagent gets a tool error instead of hanging. Never
                    # auto-APPROVE: no policy engine has seen the tool call
                    # and, past the cap, the id cannot be shown to be this
                    # owner's child at all.
                    #
                    # The reason names WHICH of those it was. Past the cap a
                    # roster truncation, not the backend's silence, is what
                    # cost this child its approval card, and that is the one
                    # thing an operator can act on (the two counts in the
                    # snapshot warning above are the same signal).
                    # Answered here, so it reaches no session: counted like a
                    # dropped child update (``unrouted_child_frames``).
                    self._unrouted_child_frames += 1
                    await self._spawn_answer_task(
                        msg,
                        session_id,
                        reason=(
                            _ROSTER_OVERFLOW_REJECT_REASON
                            if self._subagent_roster_overflow or self._announced_overflow
                            else _UNREGISTERED_REJECT_REASON
                        ),
                    )
                    # Same yield rationale as the routed-owner branch above.
                    await asyncio.sleep(0)
                elif is_elicitation_request(msg):
                    # A question no registered session owns (a child past the
                    # announcement cap, or one never announced): nobody can
                    # show it, and it waits on an answer, so it is declined NOW,
                    # recorded and bounded as the permission answer above.
                    self._unrouted_child_frames += 1
                    if await self._wait_for_answer_capacity(
                        msg,
                        request_kind="child question",
                        session_id=session_id,
                        audit_reason="answer_task_cap_runtime_dead",
                    ):
                        _q = asyncio.ensure_future(
                            _decline_child_question(
                                self,
                                msg,
                                "",
                                session_id,
                                (
                                    _ROSTER_OVERFLOW_REJECT_REASON
                                    if self._subagent_roster_overflow or self._announced_overflow
                                    else _UNREGISTERED_REJECT_REASON
                                ),
                            )
                        )
                        self._answer_tasks.add(_q)
                        _q.add_done_callback(self._answer_tasks.discard)
                    await asyncio.sleep(0)
                elif msg.method in _mcp_init and (
                    # Read live, never hoisted beside _mcp_init: collectors
                    # appear and settle during one reader lifetime.
                    self._session_inits_in_flight
                    or self._start_collectors
                ):
                    self._stage_init_frame(msg)
                elif is_unread_session_start_notice(msg):
                    # A session-start notice Crew does not read, for a session
                    # not registered yet: no frame lost, so not counted.
                    pass
                else:
                    _replayed = (
                        session_id in self._load_replay_frames
                        and msg.method in _session_update
                        and _is_replayed_turn_frame(msg.params)
                    )
                    if _replayed:
                        self._load_replay_frames[session_id] += 1
                    # Counted, not logged per frame: this is the measured
                    # flood (transcript replay during session/load, plus any
                    # backend still streaming after teardown).
                    self._note_dropped_frame(session_id, msg.method, replay=_replayed)
                continue

            # No sessionId. An id-carrying frame that still has a method is
            # a server→client REQUEST that names no session — it expects
            # exactly ONE response, so the runtime answers it at connection
            # level (same shape as the KAS auth callback above) instead of
            # broadcasting. Broadcasting would hand it to EVERY registered
            # session's dispatch loop, each of which replies -32601 on the
            # shared stdin: one id, N responses — a JSON-RPC protocol
            # violation that widens with session sharing. A frame with an id
            # but no method, result or error is no request, so it takes the
            # broadcast below.
            if msg.id is not None and msg.method is not None:
                # Same volume bound as the permission auto-answers: each
                # reply can block on stdin drain() against a backend that
                # floods frames while never reading, so the task must be
                # retained (a bare ensure_future can be GC'd mid-flight)
                # and counted. Past the cap the frame takes the counted-
                # drop path — the flooding backend hangs on its own
                # unanswered request instead of growing the task set.
                if len(self._answer_tasks) >= self._max_answer_tasks:
                    self._note_dropped_frame(_DROP_NO_SESSION, msg.method)
                    continue
                _t = asyncio.ensure_future(self._answer_ownerless_request(msg.id, msg.method))
                self._answer_tasks.add(_t)
                _t.add_done_callback(self._answer_tasks.discard)
                continue

            # No sessionId → genuinely global notification; broadcast to all.
            held_back = runtime_fabric_on() and is_unread_session_start_notice(msg)
            if len(self._session_queues) > 1 and held_back:
                # Read by no session, and KAS's session list names every session on
                # the process (title, folder): fanned out, each co-tenant would get
                # the others' and hold them in its queue until its next turn. With the
                # runtime fabric off it is fanned out as on main.
                pass
            elif self._session_queues:
                # Snapshot: `await queue.put` yields, and a concurrent
                # unregister_session() could pop mid-iteration otherwise.
                _queues = list(self._session_queues.values())
                # Fanning one ownerless frame out to SEVERAL sessions means
                # at most one recipient produced it and nothing says which,
                # so mark it: a consumer that measures its own activity (the
                # subagent idle-stall clock) must not count another tenant's
                # traffic. A lone session IS the sole owner, so it is left
                # unmarked and keeps reading the frame as its own.
                if len(_queues) > 1:
                    msg.fanout_no_owner = True
                    _log_ownerless_compaction_failure(self, msg)
                for queue in _queues:
                    await queue.put(msg)
            elif is_unread_session_start_notice(msg):
                # Sent before a fresh runtime's first session is registered,
                # and read by no session: no frame lost, so not counted.
                pass
            else:
                # Same unbounded shape as the unknown-session branch: with
                # zero registered sessions EVERY global notification lands
                # here, so a backend that keeps streaming after the last
                # teardown floods at frame rate. Counted the same way, with
                # a sentinel for the session half of the key.
                self._note_dropped_frame(_DROP_NO_SESSION, msg.method)

    except asyncio.CancelledError:
        return
    except Exception as exc:
        logger.error(
            "Reader loop crashed: %s",
            exc if self.recording_allowed else type(exc).__name__,
            exc_info=self.recording_allowed,
        )
        self._mark_dead(f"reader crash: {exc}")
    finally:
        # Report the residual count on EVERY exit (EOF, overrun, cancel,
        # crash) so a trickle that never reached the interval is still
        # accounted for instead of vanishing with the task. Both throttled
        # summaries: the reader is the only thing that feeds either, so its
        # exit is the last chance to state what they were holding.
        self._flush_dropped_frames()
        self._flush_roster_overflow()


async def _follow_shared_model_picker(self: AcpRuntime, params: object) -> None:
    """Record the account's hidden models a pushed connection view states.

    A push of another view, or one stating no row, records nothing. The vault
    identity is read off the loop; it is the account the engine signed the read
    under, since the engine takes its credential from the vault per call.
    """
    hidden = kas_shared_model_picker.hidden_models_from_state(params)
    if hidden is None:
        return
    from kiro_crew.agent_sdk import kas_model_catalog

    logger.debug("KAS shared model picker: a pushed view states %d hidden model(s)", len(hidden))
    # Stamped before the vault read yields, so two views whose reads finish out of
    # order still land in the order the engine sent them.
    seq = kas_model_catalog.next_hidden_models_seq()
    identity = await asyncio.to_thread(kas_model_catalog.spawn_identity, self._harness)
    kas_model_catalog.record_hidden_models(hidden, identity=identity, seq=seq)


def _notification_aliases(self: AcpRuntime) -> NotificationAliases:
    """This host's inbound method spellings, or none when no harness serves it.

    The reader loop is the one seam that must not demand a harness. It is
    driven for every id in ``ACP_BACKENDS_KNOWN``, two of which the
    shared-process runtime has no harness for, and a refusal inside the single
    stdout owner would mark the runtime dead and take every multiplexed session
    with it. The SPAWN is where an unserved backend is refused, before any
    process exists.

    Declaring no aliases DROPS the three aliasable events rather than reading
    them as kiro's, which is the direction that cannot mistake one host for
    another. Routing a frame that names its own session sits upstream of this
    and is unaffected.
    """
    try:
        return self._harness.notification_aliases
    except ValueError:
        return NotificationAliases()
