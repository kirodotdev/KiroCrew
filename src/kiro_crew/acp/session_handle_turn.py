"""One turn end to end.

``prompt``, ``stream_command`` and ``observe_turn``, the per-turn reset and pre-turn drain in ``_run_turn``,
the abandoned-turn close and the turn-done wait.

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_abandoned_prompt_id``, ``_announced_subagent_roster``,
``_approved_shell_calls``, ``_awaiting_permission``, ``_between_turn_credits``, ``_cancel_ts``,
``_cancel_unacked``, ``_cancelled``, ``_codex_bare_failure``, ``_compaction_terminal_seen``,
``_counted_tool_call_ids``, ``_first_event_due_since``, ``_goose_active_run_id``,
``_goose_steers``, ``_held_steers_unanswered``, ``_host_refusals_dropped``,
``_input_wait_emitted``, ``_kas_compact_turn``, ``_kas_prompt_row``, ``_kas_subagent_roster``,
``_last_stop_reason``, ``_legacy_subagent_tool_ids``, ``_mcp_sign_in_ask``,
``_mcp_sign_in_asked``, ``_native_child_finished``, ``_native_child_overflow``,
``_native_child_sids``, ``_native_child_subjects``, ``_native_child_titles``,
``_native_child_tool_call_ids``, ``_parked_since``, ``_parked_total``,
``_pending_reject_notices``, ``_permission_gate_events``, ``_permission_options``,
``_prompt_starts``, ``_prompt_written``, ``_skill_reads``, ``_stale_eligible``,
``_stale_probe``, ``_status_rejected``, ``_steers_accepted``, ``_steers_proven``,
``_stray_cancel``, ``_tool_call_cache_overflow``, ``_tool_call_diff_path``,
``_tool_call_harness_tool_name``, ``_tool_call_identity_unreadable``,
``_tool_call_input_redacted``, ``_tool_call_inputs``, ``_tool_call_is_shell``,
``_tool_call_kind``, ``_tool_call_mcp_server``, ``_tool_call_raw_params``,
``_tool_call_tool_name``, ``_tool_dispatched``, ``_tool_output_seen``, ``_tool_tracker``,
``_turn_done``, ``_turn_steering_denied``, ``_working_logged_ts``, ``_working_seen_ts``,
``holds_engine_state``, ``last_compaction_transient``, ``last_infra_error``,
``last_prompt_stats``, ``prompts_written``, ``undelivered_host_refusals``.

Instance fields read: ``_abandoned_steering``, ``_awaited_responses``, ``_batch_window``,
``_cloud_replayed_permissions``, ``_drained_child_events``, ``_engine_fallback``, ``_mode_model_unjudged``,
``_mcp_sign_in_needed``, ``_mcp_sign_in_wanted``, ``_model``, ``_queue``, ``_resolved_model_id``,
``_runtime``, ``_sent_images``, ``_session_id``, ``_session_key``,
``_steering_cancel_tasks``.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.acp import (
    batch_guard,
    kas_approve_for_me,
    kas_background_jobs,
    kas_profile,
    kas_wire,
    mcp_block_refresh,
    raw_sdk_tasks,
    request_limit_gate,
    workflow_steer,
)
from kiro_crew.acp._dispatch import (
    add_credits,
    classify_notification,
    is_unattributed_error_candidate,
    parse_metadata,
    prompt_is_adapter_command,
    redact_text,
    reject_option_id,
    rejects_once,
    unattributed_terminal_error,
    with_codex_status,
)
from kiro_crew.acp.client import (
    AcpError,
    _effective_prompt_timeout_async,
    _loggable_request_id,
    parse_slash_command,
)
from kiro_crew.acp.elicitation import (
    ELICITATION_CANCEL,
    elicitation_reply,
    is_elicitation_request,
)
from kiro_crew.acp.end_token import drop_end_token
from kiro_crew.acp.failure_text_hold import hold_read_receipts
from kiro_crew.acp.kas_refused_sign_in import raise_prompt_error
from kiro_crew.acp.prompt_blocks import (
    SentImageLedger,
    StagedImages,
    build_prompt_blocks,
    command_drops_pictures,
    summarize_prompt_structure,
)
from kiro_crew.acp.request_limit_admission import unsent_completion
from kiro_crew.acp.session_handle_agent_turns import AGENT_STARTED_REQUEST_ID, KasJobsFrameQueue
from kiro_crew.acp.session_handle_lifecycle import _CANCEL_GRACE_SECS
from kiro_crew.acp.session_handle_mcp import hold_untold_first_turn
from kiro_crew.acp.session_handle_native_children import (
    AUTO_REJECT_STRANDED_BETWEEN_TURNS,
    _is_claude_subagent_update,
    _keep_working_claude_redactors,
)
from kiro_crew.acp.session_handle_runtime_contract import (
    AcpRuntimeDead,
    AcpRuntimeError,
    host_checks_sessions,
)
from kiro_crew.acp.session_handle_watchdog import _WORKING_NEVER_LOGGED, turn_opens
from kiro_crew.acp.stale_compaction import consume_stale_compaction_status
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_APPROVE_FOR_ME,
    ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR,
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_TOOL_CALL_FACTS,
    METHOD_CANCEL,
    METHOD_COMMANDS_EXECUTE,
    METHOD_KAS_SESSION_COMPACT,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_PROMPT,
    METHOD_REQUEST_PERMISSION,
    PROMPT_ANSWER_EVENTS,
    STOP_REASON_CANCELLED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_CONTENT_FILTERED_WIRE,
    STOP_REASON_END_TURN,
    STOP_REASON_REFUSAL,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    UPDATE_AVAILABLE_COMMANDS,
    UPDATE_CONFIG_OPTION,
    UPDATE_SESSION_INFO,
    AcpEvent,
    JsonRpcMessage,
    claude_steer_runs,
)
from kiro_crew.acp.types_stop import open_cancel_doubt
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_FAILURE_TEXT_BEFORE_ERROR
from kiro_crew.computer_use.live_source import PromptStart
from kiro_crew.context_assembly.mcp_servers import sign_in_started_block
from kiro_crew.deny_notice import DENY_CAUSE_UNROUTABLE, host_reject_reason
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.metrics.chat_runtime_share import (
    chat_leases_on,
    on_shared_process,
    record_turn_ended,
    record_turn_started,
)

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.session_handle")


# The stopReason values the pre-turn drain may NAME in its warning: the closed
# protocol values (``types.STOP_REASON_*``) only. A discarded terminal whose
# stopReason is any other wire string still COUNTS, but its value is logged as
# a placeholder — an unrecognized string could carry anything, and frame
# content never belongs in a log (the closed-values discipline of
# ``chat_runner``'s empty-turn line).
_DRAIN_CLOSED_STOP_REASONS = frozenset(
    (
        STOP_REASON_CANCELLED,
        STOP_REASON_COMPACTION_FAILED,
        STOP_REASON_CONTENT_FILTERED_WIRE,
        STOP_REASON_END_TURN,
        STOP_REASON_REFUSAL,
        STOP_REASON_STALE_RECOVER,
        STOP_REASON_TOOL_STALL,
    )
)

# The frames a backend sends between turns that only report session state,
# measured on KAS: after the ``session/new`` answer while MCP servers connect, and
# after each prompt's answer. Allowed by name, or as a notification
# ``classify_notification`` skips, which no turn reads either; every other frame
# keeps the WARNING, since a turn's content, bill, steer or notice can ride any
# carrier.
_DRAIN_STATE_UPDATES = frozenset((UPDATE_AVAILABLE_COMMANDS, UPDATE_CONFIG_OPTION))
# KAS ``session_info_update`` kinds (``_meta.kiro.kind``) that only report state.
# ``display_error`` has no constant: nothing in Crew reads it.
_DRAIN_STATE_KAS_KINDS = frozenset((kas_wire.KIND_CONTEXT_USAGE, "display_error"))


def _is_between_turn_state(msg: JsonRpcMessage | None) -> bool:
    """Whether a frame the pre-turn drain discards only reports session state.

    True for a notification (``method`` set, no ``id``) that
    ``classify_notification`` skips, which no turn would read either; for a
    standard ``session/update`` whose kind is in ``_DRAIN_STATE_UPDATES``; and for
    a KAS ``session_info_update`` whose ``_meta.kiro.kind`` is in
    ``_DRAIN_STATE_KAS_KINDS``. False for everything else, so a response, a
    request and any frame not named here keep the WARNING. The drain also keeps
    the sent-picture record across a frame this answers True for, so a carrier
    that can report a compaction or a clear must never be added here.
    """
    if msg is None or msg.method is None or msg.id is not None:
        return False
    action = classify_notification(msg)
    if action != "update":
        return action == "skip"
    params = msg.params if isinstance(msg.params, dict) else {}
    update = params.get("update")
    if not isinstance(update, dict):
        return False
    kind = update.get("sessionUpdate")
    # A non-str value would raise on a set lookup, outside the turn guard.
    if not isinstance(kind, str):
        return False
    if kind in _DRAIN_STATE_UPDATES:
        return True
    if kind != UPDATE_SESSION_INFO:
        return False
    kiro = kas_wire.kiro_meta(update)
    kas_kind = kiro.get(kas_wire.FIELD_KIND) if kiro is not None else None
    return isinstance(kas_kind, str) and kas_kind in _DRAIN_STATE_KAS_KINDS


# Commands that must stay on the PROMPT transport even where native
# commands/execute is available: kiro-cli 2.14.0 exits rc=0 WITHOUT a response
# on commands/execute for these (live-probe recorded in compact()'s docstring;
# the probe covered the string form, and no probe exists for their object
# form), and session.py's compaction flow additionally depends on watching
# compaction status mid-PROMPT-stream. Routing them natively would leave the
# dispatch loop draining an unanswered request until its deadline.
_PROMPT_TRANSPORT_COMMANDS = frozenset({"compact", "help"})
# Native command turns are bounded like send_command's 60s RPC wait, not like
# a chat turn: commands/execute answers in well under a second, and neither
# turn watchdog arms on a command turn (no text chunk streamed, no tool
# dispatched), so an unanswered request would otherwise drain silently for the
# full chat-turn ceiling (hours) while holding the session's turn slot.
_COMMAND_TURN_TIMEOUT_SECS = 60.0
# An OBSERVED turn (``observe_turn``) sends nothing: it reads a turn the engine
# started on its own. If the engine's ``turn_start`` has not arrived within this
# window the engine did not start one (it queued its nudge for a later turn, or
# its turn was already read), and the observer ends cleanly instead of holding
# the session for the chat-turn ceiling.
OBSERVE_IDLE_WINDOW_SECS = 20.0
# The request id an observed turn waits on: none. Every id this process issues is
# positive, so no response can ever match it.
_OBSERVE_NO_REQUEST = -1


async def wait_turn_done(self: AcpSessionHandle, timeout: float = 30.0) -> bool:
    """Wait for the current turn to complete. Returns True if done, False on timeout."""
    try:
        await asyncio.wait_for(self._turn_done.wait(), timeout)
        return True
    except asyncio.TimeoutError:
        return False


# ── Prompt ──


def _forget_sent_images(self: AcpSessionHandle) -> None:
    """A completed compaction summarized the conversation or a clear wiped it,
    dropping the pictures it was sent: a later prompt naming one inlines it
    again."""
    sent_images: SentImageLedger | None = getattr(self, "_sent_images", None)
    if sent_images is not None:
        sent_images.forget()


async def prompt(
    self: AcpSessionHandle,
    message: str,
    timeout: float | None = None,
    *,
    allow_image: bool = True,
    sign_in_ask: str = "",
    prompt_gate: Callable[[], None] | None = None,
) -> AsyncIterator[AcpEvent]:
    """Send session/prompt and yield AcpEvent objects until the turn completes.

    Dispatches events from the per-session queue with the same logic as
    AcpClient._dispatch_events. Detects turn boundaries via the JSON-RPC
    response matching the prompt's request_id.

    ``timeout=None`` (every dashboard turn) resolves from
    ``agent.chat_turn_timeout_secs`` so the transport wait follows a raised
    turn ceiling instead of cutting the turn at the 2h default underneath it.

    ``allow_image=False`` sends the message as text only: no path in it is
    read or inlined, whatever the agent advertises. For a prompt that is
    text ABOUT a session, where a path is quoted history, not an attachment.

    A picture this session's conversation already holds (the same file bytes)
    is not inlined again; see :class:`~kiro_crew.acp.prompt_blocks.SentImageLedger`.

    ``prompt_gate`` is called under the write lock, right before the prompt is
    written; whatever it raises ends the turn with nothing sent.
    """
    sent_images: SentImageLedger | None = getattr(self, "_sent_images", None)
    # This prompt's own staging, taken on the loop before the build: a build
    # abandoned on its worker thread (a cancel mid-encode) can only write to the
    # staging of the prompt that was cancelled, which nothing commits, never to
    # the next prompt's.
    staged: StagedImages | None = None

    async def _build() -> tuple[str, dict[str, Any]]:
        nonlocal staged
        if self._kas_compact_request(message):
            # The engine's own compaction verb, not prompt text: KAS reads a
            # ``/compact`` prompt as a request to write a summary, and the
            # context does not shrink. The verb takes no instructions, so any
            # text after ``/compact`` is not sent.
            self._kas_compact_turn = True
            return METHOD_KAS_SESSION_COMPACT, {"sessionId": self._session_id}
        if message.lstrip().startswith("/") and command_drops_pictures(
            parse_slash_command(message)[0],
            compacts_inline=self._compacts_inline(),
        ):
            # This backend compacts inside the turn, often with no
            # status frame to say so, and drops the pictures: forget them
            # before the turn.
            self._forget_sent_images()
        if sent_images is not None:
            staged = sent_images.staging()
        # Offloaded: the builder stats and reads image files (up to
        # MAX_IMAGE_BYTES each) and base64-encodes them. Inline, that
        # blocking I/O runs on the gateway loop and pauses every other
        # session's streaming for the duration.
        if runtime_fabric_on():
            from kiro_crew.turn_facts_fabric import names_no_file  # noqa: PLC0415 -- on only
        if runtime_fabric_on() and names_no_file(message):
            # Text alone: nothing to read, to attach or to note as sent.
            prompt_blocks = build_prompt_blocks(message, allow_image=False)
        else:
            prompt_blocks = await asyncio.to_thread(
                build_prompt_blocks,
                message,
                allow_image=allow_image,
                agent_accepts_image=self._runtime.supports_image_prompt,
                model=self._resolved_model_id or self._model,
                sent_images=staged,
            )
        # Content-free outbound STRUCTURE diagnostics: one
        # line per turn build recording block counts, per-type counts, and
        # the serialized byte size — NEVER any block text or bytes — so an
        # operator can tell a stale/invalid model id apart from a
        # structurally malformed payload the next time a turn is rejected
        # as "Improperly formed request". summarize_prompt_structure is
        # itself no-raise, so this cannot break the live turn.
        logger.debug(
            "acp prompt structure for session %s: %s",
            self._session_id,
            summarize_prompt_structure(prompt_blocks),
        )
        # What the model is told is seen by the batch guard (``acp.batch_guard``),
        # which reads its setting off the event loop first.
        await batch_guard.refresh_feeding(getattr(self, "_batch_window", None))
        # The [MCP SERVERS] block was built with the turn's context: a server
        # that connected since must not be named as still starting. Last, so
        # the servers are read as close to the write as the build allows.
        await mcp_block_refresh.refresh(self, prompt_blocks)
        kas = getattr(self._runtime, "acp_backend", "") == ACP_BACKEND_KAS
        if kas and isinstance(self._queue, KasJobsFrameQueue):
            # What a failed turn left unread rides this prompt (``kas_background_jobs``).
            # Only a jobs queue's reader sees the turn start that lets it go.
            kas_background_jobs.carry_owed_notices(
                self._session_id, prompt_blocks, message, self.advertised_commands()
            )
        batch_guard.note_prompt(getattr(self, "_batch_window", None), prompt_blocks)
        params: dict[str, Any] = {
            "sessionId": self._session_id,
            # An image reaches the model ONLY as an image block. Sending a
            # local image path as a single text block would ship a
            # filesystem path as prose (Slack, dashboard) and the model
            # would never see the picture. Gated on the agent's advertised
            # capability; when it is absent the path stays in the text as a
            # tool-openable reference rather than being dropped.
            "prompt": prompt_blocks,
        }
        if kas:
            # The engine's per-turn context breakdown and time to first token
            # (see ``kas_profile``). Positive KAS gate: no other harness is sent a
            # ``_meta`` it never defined.
            params["_meta"] = copy.deepcopy(kas_profile.PROMPT_META)
            kas_approve_for_me.hide_agents_words(self, params["_meta"]["kiro"])
        return METHOD_PROMPT, params

    # Explicit aclose in a finally: abandoning THIS wrapper (gen.aclose()
    # at any yield) must finalize the inner turn generator NOW — its
    # finally is what unmarks the turn and re-sets _turn_done. Left to the
    # event loop's async-generator GC hook, the handle would read as
    # turn-active until some later collection pass.
    if self._kas_compact_request(message) and not self._kas_compact_advertised():
        # An engine that does not list the verb would answer it with a
        # JSON-RPC error, and the prompt does not compact on KAS. Report a
        # failed compaction without sending anything.
        self.last_compaction_transient = False
        # No turn runs, so the last turn's refusals must not be read again.
        if self._turn_done.is_set():
            self.undelivered_host_refusals = []
            self._host_refusals_dropped = 0
        yield AcpEvent(
            kind=EVENT_COMPACTION_STATUS,
            text="failed",
            title=(
                "this KAS build offers no compaction command; it still "
                "summarizes on its own as the context fills"
            ),
        )
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
        return
    # The servers this session's start left to its first turn: a prompt that
    # does not carry them waits briefly here, before any turn state is touched.
    await hold_untold_first_turn(self, message)
    # Kiro's per-user request limit: wait for the process's gate. A Stop that
    # lands while the prompt waits ends the turn here, with nothing sent.
    ticket = await request_limit_gate.admit(self, getattr(self._runtime, "acp_backend", ""))
    if ticket.aborted:
        yield unsent_completion()
        return
    try:
        if getattr(self._runtime, "acp_backend", "") in ACP_BACKENDS_APPROVE_FOR_ME:
            # A trust or YOLO grant, or a policy deny, made since the last turn takes
            # approve-for-me off before this prompt runs under it. After the wait
            # above, so that a change made during it counts too.
            await kas_approve_for_me.settle(self)
        turn = self._run_turn(
            _build,
            timeout,
            sign_in_ask=sign_in_ask,
            prompt_gate=prompt_gate,
            own_words=getattr(message, "own_words", ""),
        )
        try:
            async for event in turn:
                if event.kind in PROMPT_ANSWER_EVENTS:
                    # Forgotten once answered: a retry whose own prompt never went
                    # out (a control-plane timeout) must not rewind this turn.
                    self._kas_prompt_row = None
                if staged is not None and event.kind == EVENT_COMPLETE and self._last_stop_reason:
                    # Only the backend's own answer to this prompt sets the stop
                    # reason; a synthesized terminal (timeout, unacked cancel,
                    # stall) leaves it empty, and a prompt the conversation may
                    # not hold inlines its pictures again on the next try.
                    staged.commit()
                yield event
        finally:
            await turn.aclose()
    finally:
        ticket.release()


def command_is_native(self: AcpSessionHandle, command: str) -> bool:
    """Whether :meth:`stream_command` sends *command* over ``commands/execute``.

    Positive capability gate: only the kiro harness implements
    _kiro.dev/commands/execute, so native execution requires
    acp_backend == ACP_BACKEND_KIRO — every other harness (KAS today,
    any harness added later) fails CLOSED onto the prompt transport
    instead of inheriting a kiro-only RPC (harness parity H5/H6). A native
    command makes no model request; the prompt transport does.
    """
    cmd_name, _ = parse_slash_command(command)
    return (
        self._runtime.acp_backend == ACP_BACKEND_KIRO and cmd_name not in _PROMPT_TRANSPORT_COMMANDS
    )


async def stream_command(
    self: AcpSessionHandle, command: str, timeout: float | None = None
) -> AsyncIterator[AcpEvent]:
    """Execute a slash command natively and yield AcpEvents until it completes.

    Sends ``_kiro.dev/commands/execute`` with the TuiCommand OBJECT form
    (``{command, args}``) — kiro-cli 2.14.0 exits without a response on the
    STRING form (see :meth:`compact`), so the object form is load-bearing —
    and drains ``session/update`` events with the same turn discipline as
    :meth:`prompt`. The command's own output arrives in the RESPONSE result
    (message/data), not as update chunks, so the dispatch loop
    surfaces it as a text chunk (``extract_command_result=True``). Mirrors
    AcpClient.stream_command for the shared runtime.

    Two carve-outs keep the PROMPT transport (delegate to :meth:`prompt`):

    - ``_PROMPT_TRANSPORT_COMMANDS`` (/compact, /help) — kiro-cli 2.14.0
      returns no response for these over commands/execute, and the
      compaction flow (session.py, Slack !compact) depends on watching
      ``compaction/status`` on the prompt stream.
    - a non-kiro backend — ``_kiro.dev/commands/execute`` is
      kiro-cli-specific, so every other harness takes session/prompt instead
      of an unimplemented method. The dashboard chat path answers KAS harness
      commands, and ``/clear`` on every ``ACP_BACKENDS_LOCAL_CLEAR`` member,
      itself before reaching here (``_answer_slash_without_channel``).

    The native turn is bounded at ``_COMMAND_TURN_TIMEOUT_SECS`` (matching
    send_command's RPC wait) because neither turn watchdog arms on a
    command turn; an explicit ``timeout`` still wins.
    """
    cmd_name, cmd_args = parse_slash_command(command)
    if not command_is_native(self, command):
        async for event in self.prompt(command, timeout=timeout):
            yield event
        return

    async def _build() -> tuple[str, dict[str, Any]]:
        return METHOD_COMMANDS_EXECUTE, {
            "sessionId": self._session_id,
            "command": {"command": cmd_name, "args": cmd_args},
        }

    # A command carries no context block, so it is never told (see prompt()).
    await hold_untold_first_turn(self)
    # Same deterministic finalization as prompt(): see the comment there.
    turn = self._run_turn(
        _build,
        timeout if timeout is not None else _COMMAND_TURN_TIMEOUT_SECS,
        extract_command_result=True,
    )
    try:
        async for event in turn:
            yield event
    finally:
        await turn.aclose()


def _tell_sign_in_started(method: str, params: dict[str, Any], started: tuple[str, ...]) -> None:
    """Put the sign-in block first in a prompt whose turn started *started*'s sign-in.

    The turn's ``[MCP SERVERS]`` block was built before the start, so the model
    would otherwise read the server as waiting and say it cannot sign in, while
    the sign-in card shows in the same chat. A command or compaction request
    carries no prompt and is left as it is.
    """
    blocks = params.get("prompt")
    if not started or method != METHOD_PROMPT or not isinstance(blocks, list):
        return
    text = sign_in_started_block(started)
    if text:
        blocks.insert(0, {"type": "text", "text": text})


async def observe_turn(
    self: AcpSessionHandle,
    timeout: float | None = None,
    *,
    idle_window: float = OBSERVE_IDLE_WINDOW_SECS,
) -> AsyncGenerator[AcpEvent, None]:
    """Yield a turn the ENGINE started on this session, with no prompt sent.

    KAS starts a model turn on a workflow run's parent session by itself when
    the run ends (its auto-wake). No ``session/prompt`` was sent for it, so no
    response will ever close it: its frames reach this session's queue with
    nobody reading them, and its permission requests wait for an answer that,
    without a reader, never comes.

    This is that reader. It runs the turn lifecycle :meth:`prompt` runs --
    the concurrent-turn guard, the per-turn resets, ``mark_turn_active`` so a
    child's permission request routes here, and the same dispatch loop, so
    approvals, text and tools reach the consumer exactly as a prompted turn's
    would -- with two differences. Nothing is sent, and the pre-turn drain is
    skipped, because the frames already queued ARE this turn. And the turn
    ends on the engine's own ``session_info_update`` ``turn_end`` (its
    ``stopReason`` is the turn's), read only after its ``turn_start``: a
    ``turn_end`` that trails an earlier prompted turn's response is that
    turn's, not this one's. When neither a ``turn_start`` nor a permission
    request arrives within *idle_window* seconds, the turn ends with a
    synthetic ``end_turn``.
    """

    async def _build() -> tuple[str, dict[str, Any]]:
        return "", {}

    turn = self._run_turn(_build, timeout, observe_idle=max(0.0, float(idle_window)))
    try:
        async for event in turn:
            yield event
    finally:
        await turn.aclose()


async def _run_turn(
    self: AcpSessionHandle,
    build_request: Callable[[], Awaitable[tuple[str, dict[str, Any]]]],
    timeout: float | None,
    *,
    extract_command_result: bool = False,
    sign_in_ask: str = "",
    prompt_gate: Callable[[], None] | None = None,
    own_words: str = "",
    agent_started: bool = False,
    observe_idle: float | None = None,
) -> AsyncGenerator[AcpEvent, None]:
    """Shared turn lifecycle for :meth:`prompt` and :meth:`stream_command`.

    Owns the concurrent-turn guard, the per-turn state resets, the pre-turn
    stale-frame drain, the request send, event dispatch, and turn-done
    bookkeeping. ``build_request`` returns the JSON-RPC ``(method, params)``
    to send; it runs BEFORE the turn is marked active (see the comment at
    the send site below).

    ``own_words``: the prompt's words the person surely typed, for the engine's check
    of approve-for-me (``kas_approve_for_me.show_own_words``).

    ``agent_started`` (``session_handle_agent_turns.stream_unsolicited``): the
    turn the agent began on its own, read from its first frame on; nothing is
    built or sent, and the turn ends on the frame that closes the agent's cycle.
    ``observe_idle`` set makes this an OBSERVED turn (:meth:`observe_turn`):
    no drain, no send, and the dispatch loop ends on the engine's own turn
    boundary or after that many idle seconds.

    ``timeout=None`` (every dashboard turn) resolves from
    ``agent.chat_turn_timeout_secs`` so the transport wait follows a raised
    turn ceiling instead of cutting the turn at the 2h default underneath it.
    """
    # Discard stale handle text; this attempt's ask arrives only as an argument.
    self._mcp_sign_in_ask = ""
    timeout = await _effective_prompt_timeout_async(timeout)
    if agent_started and self._agent_turn_start is None:
        # The consumer reads the record after every stream, so this one, which
        # runs no turn, must not hand over the last turn's refusals again. Only
        # with no turn in flight: a turn that is running owns the record.
        if self._turn_done.is_set():
            self.undelivered_host_refusals = []
            self._host_refusals_dropped = 0
        return
    if not self._turn_done.is_set() and self._agent_turn_reading:
        # A prompt waits for the turn the agent started, as on the per-chat
        # client (``client_transport._install_idle_reader``'s gate).
        await self._turn_done.wait()
    # Guard against concurrent prompts on the same handle: a second call
    # would clear _turn_done and race on the shared _queue, corrupting
    # turn state and losing events. Each caller should use its own handle.
    if not self._turn_done.is_set():
        raise AcpRuntimeError("A turn is already active on this session handle")
    # An abandoned answer leaves ``_abandoned_steering`` in its own
    # done-callback, before the cancel it scheduled is written, so a scheduled
    # cancel alone must still hold the prompt back until it has gone out.
    if getattr(self, "_abandoned_steering", None) or getattr(self, "_steering_cancel_tasks", None):
        await self._settle_abandoned_steering()
    if self._abandoned_prompt_id is not None:
        await self._close_abandoned_turn()
    if getattr(self, "_mode_model_unjudged", False):
        # Before the turn is marked active: a set_model the judgement sends
        # awaits its own answer on this queue.
        await self._served_default_after_set_mode()
    # An elicitation the last turn left unanswered holds its tool call open on
    # the engine; it is answered ``cancel`` rather than merely forgotten. Before
    # the turn is marked active: the answer is a write that can be cancelled,
    # and a cancellation after ``_turn_done.clear()`` would leave the handle
    # turn-active with nothing left to set it again.
    await self.cancel_pending_elicitations()

    self._cancelled = False
    self._cancel_ts = 0.0
    self._turn_done.clear()
    self._agent_turn_reading = agent_started
    self._prompt_starts += 1
    # Reset the stored stop_reason: only a real `complete` response sets it,
    # and the synthetic-terminal paths (cancel-unacked / stale / tool-stall /
    # timeout) call _turn_done.set() WITHOUT updating it. Without this reset,
    # wait_turn_done() would return the PREVIOUS turn's reason (e.g. a stale
    # "end_turn" making a timed-out cancel look acked, or "" → a spurious
    # hard kill of the shared runtime). Mirrors AcpClient.
    self._last_stop_reason = ""
    self._cancel_unacked = False
    # Set by prompt()'s builder when this turn is a KAS compaction request;
    # the terminal flag records that the engine already reported its outcome.
    self._kas_compact_turn = False
    self._compaction_terminal_seen = False
    # The model-wait watchdog judges a prompt from its send: no tool is in
    # flight yet, so a prompt that never gets a frame is bounded by the
    # stale window, not the turn ceiling. A turn the agent started arms from
    # its first activity frame instead (``_dispatch_events``), and a native
    # command turn not at all (bounded by ``_COMMAND_TURN_TIMEOUT_SECS``).
    self._stale_eligible = not agent_started and not extract_command_result
    # Set when a genuine stale turn is probed via session/cancel; read by the
    # unresponsive-cancel branch to distinguish a confirmed wedge (signal
    # auto-recovery) from an ordinary unacked cancel (unblock caller).
    self._stale_probe = False
    # A new turn starts with no infrastructure verdict carried over.
    self.last_infra_error = None
    self.undelivered_host_refusals = []
    self._host_refusals_dropped = 0
    self._tool_dispatched = False
    self._report_evicted_attributions()
    self._tool_tracker.clear()
    turn_opens(self)
    self._reset_tool_silence()
    # A new turn starts a new batch window (``acp.batch_guard``).
    batch_window = getattr(self, "_batch_window", None)
    if batch_window is not None:
        batch_window.reset()
    self._tool_output_seen.clear()
    self._status_rejected.clear()
    self._input_wait_emitted = False
    if not self._claude_children_declared():
        # Claude children are bounded for the session's life, as on the per-chat
        # client: their ids gate rows that outlive the turn, and what the bound
        # refused is said and cleared by ``_reset_claude_child_turn``.
        self._native_child_sids.clear()
        self._native_child_overflow = 0
    # Park state is per-turn: carrying it across would charge the previous
    # turn's consumer time to this one, and a permission left unanswered when
    # the last turn died would mask this turn's stalls forever.
    self._parked_total = 0.0
    self._parked_since = None
    self._awaiting_permission = False
    self._turn_steering_denied = False
    self._steers_proven = []
    self._steers_accepted = []
    claude_steer_runs(self).start_turn(raw_sdk_tasks.track_turn(self))
    self._held_steers_unanswered = set()
    # A goose steer still unechoed was discarded with its run; its caller already
    # queued the text on the turn's teardown (``steer_needs_loss_recovery``).
    self._goose_steers = []
    self._goose_active_run_id = None
    self._prompt_written = False
    self._retire_liveness_state()
    self._working_logged_ts = _WORKING_NEVER_LOGGED
    self._working_seen_ts = _WORKING_NEVER_LOGGED
    self._tool_call_inputs.clear()
    self._tool_call_input_redacted.clear()
    self._tool_call_is_shell.clear()
    self._tool_call_raw_params.clear()
    self._approved_shell_calls.clear()
    self._skill_reads.clear()
    self._tool_call_diff_path.clear()
    self._tool_call_kind.clear()
    self._tool_call_cache_overflow.clear()
    self._tool_call_mcp_server.clear()
    self._tool_call_tool_name.clear()
    self._tool_call_harness_tool_name.clear()
    self._tool_call_identity_unreadable.clear()
    self._native_child_tool_call_ids.clear()
    self._native_child_finished.clear()
    self._native_child_titles.clear()
    self._native_child_subjects.clear()
    self._permission_options.clear()
    self._permission_gate_events.clear()
    # Per-turn reset (parity with kiro-cli's authoritative full subagent_list
    # each turn): otherwise a completed sub-agent from a prior turn stays in
    # the roster and is re-emitted in the next turn's EVENT_SUBAGENT_LIST,
    # which the fresh per-turn _native_tracker resurrects as a duplicate
    # spawn/done card — and the roster would grow unbounded for the session.
    self._kas_subagent_roster.clear()
    # Same reset for codex's announced children. A child continued in a later
    # turn is announced again (codex-acp gives it a new generation id), so it
    # gets a fresh card instead of a resurrected one.
    self._announced_subagent_roster.clear()
    # Each child's redactor goes with its row. A tail still held here belongs
    # to a card the last turn already closed, so it is dropped, never shown. A
    # claude child still working outlives the turn, and keeps its own.
    _keep_working_claude_redactors(self)
    self._legacy_subagent_tool_ids.clear()

    # Drain frames left over from a prior abandoned turn. The cancel-unacked
    # / stale / tool-stall / timeout paths synthesize a terminal
    # EVENT_COMPLETE and return while the real kiro-cli turn keeps emitting
    # frames into this (unbounded) queue. Without draining, those leftover
    # tool_call/text_chunk/subagent frames bleed into THIS turn's stream and
    # the queue grows without bound. The abandoned turn's prompt response is
    # already skipped via is_response_for; its notifications are not, so drop
    # them here before the new turn begins.
    #
    # EXCEPTION — permission REQUESTS are answered, never dropped: a
    # server→client request discarded here strands the backend's response
    # oneshot and wedges the requesting (sub)agent's whole tool batch until
    # process teardown — a two-hour crew stall. A request stranded
    # from an abandoned turn (or routed here for a backend child between
    # turns) gets the fail-closed reject; the live turn's requests are
    # handled by the dispatch loop as before.
    # A DROPPED frame is invisible to every layer above: the abandoned turn's
    # output vanishes here with nothing to show it existed, and a turn that
    # loses its terminal this way reaches the dashboard as an empty response
    # with no attributable cause. Count them and say how many, ONCE. Never
    # what they were: a frame carries model text, tool arguments and tool
    # results, and none of that belongs in a log — nor its size, which leaks
    # response length. The one exception is a discarded terminal's
    # stopReason, logged only as a closed protocol value (see
    # _DRAIN_CLOSED_STOP_REASONS). The count is bounded by the queue, and
    # each log line below is one per turn regardless of how many frames drained.
    #
    # ONE class of leftover frame is NOT the abandoned turn's to destroy.
    # The abandoned turn's own frames are owed to nobody: this method
    # refuses to start while _turn_done is clear and sets it in its own
    # finally, so that turn's generator has already exited by the time the
    # drain runs — dropping them loses nothing a consumer was still waiting
    # for. A command/config call is different. send_command / compact /
    # set_config_option never touch _turn_done, so their _wait_for_response
    # can be IN FLIGHT when the next turn starts, and for a oneshot the
    # response IS the terminal. Destroying it strands that caller until its
    # own timeout (60s for send_command, which then reports "" for a call
    # the backend answered). _awaited_responses names exactly the req_ids
    # still being waited on, which is the discriminator the dispatch loop
    # already routes responses on; retain those and let everything else
    # drain. Re-injected AFTER the loop, never inside it: putting a frame
    # back into the queue being drained would loop forever (the same reason
    # _wait_for_response re-injects from its finally).
    _stale_dropped = 0
    # Discarded notifications that only report session state
    # (``_is_between_turn_state``). Counted apart: a backend sends them after
    # every ``session/new`` and every answer, so they are expected, not lost.
    _stale_state = 0
    _stale_owned_dropped = False
    # Whether this drain started the turn's claude roster (a child's update read).
    _claude_roster_reset = False
    _stale_terminals = 0
    _stale_reasons: list[str] = []
    _stale_owed: list[JsonRpcMessage] = []
    _cloud_kept: set[str | int | None] = set()
    # The frames of a turn the agent started that no turn has read yet: this
    # turn reads them as its own (``_take_agent_turn_frames``).
    _agent_frames: list[JsonRpcMessage | None] = []
    # On a KAS jobs queue, each frame this drain discards is reported: a job's wake
    # whose end is among them reaches no turn (``kas_background_jobs.note_drained``).
    _jobs_queue = isinstance(self._queue, KasJobsFrameQueue)
    _sign_in_holds = getattr(self._runtime, "mcp_sign_in_holds", None)
    # An observed turn drains nothing: the frames already queued are the
    # engine's turn this call exists to read (see observe_turn).
    while observe_idle is None:
        try:
            stale = self._queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        # Only a watched queue marks a start (``AgentTurnQueue``: claude, and a KAS
        # chat with background jobs on), so every other session takes nothing.
        _agent_frames = (
            self._take_agent_turn_frames(stale) if self._agent_turn_start is not None else []
        )
        if _agent_frames:
            break
        if stale is not None:
            # A between-turns MCP status snapshot still tells this session
            # which servers need a sign-in: a server that connected while
            # no turn was reading leaves the set here, so the turn-start
            # offer below never resets a connected server (a reset with
            # startOAuth invalidates its credentials). Read only, no offer:
            # the offer is made once, after the drain.
            self._note_mcp_sign_in_status(stale, offer=False)
        if (
            stale is not None
            and stale.method is None
            and stale.id is not None
            and stale.id in self._awaited_responses
        ):
            # A live waiter is inside _wait_for_response for this id. Hand
            # it back instead of counting it: it is not a lost frame.
            _stale_owed.append(stale)
            continue
        if (
            stale is not None
            and stale.method is not None
            and stale.is_method(METHOD_MCP_OAUTH_REQUEST)
            and self._owns_mcp_frame(stale)
            and _sign_in_holds is not None
            and _sign_in_holds(self._session_id, stale.params.get("serverName", ""))
        ):
            # The consent URL of a sign-in this session started, delivered
            # while no turn was reading. It is the one link the user can
            # complete (the runtime's sign-in slot stays held for it), so
            # it is kept for the dispatch loop to yield as this turn's
            # EVENT_MCP_OAUTH_REQUEST rather than destroyed with the
            # abandoned turn's frames.
            _stale_owed.append(stale)
            continue
        if (
            stale is not None
            and stale.id is not None
            and stale.method is not None
            and stale.is_method(METHOD_REQUEST_PERMISSION)
        ):
            # Only the cloud harness fills this set, so on every other host the
            # test is false and the frame takes the reject below.
            if stale.id in self._cloud_replayed_permissions:
                # Kept in the set until the loop ends: a reject below hands this
                # frame back to the queue, and this loop reads it again.
                _cloud_kept.add(stale.id)
                _stale_owed.append(stale)
                continue
            # Answer with the request's OWN advertised reject option: the
            # per-turn _permission_options map was just cleared, so a bare
            # reject_tool would always take its `cancelled` fallback —
            # which claude-agent-acp renders as "Tool use aborted" (reads
            # as a failure) instead of a clean policy denial. Repopulate
            # the map from the stranded frame's own options first.
            _stale_params = stale.params if isinstance(stale.params, dict) else {}
            _reject_id = reject_option_id(_stale_params)
            if _reject_id is not None:
                self._permission_options[stale.id] = {"reject": _reject_id}
            _stale_sid = str(_stale_params.get("sessionId") or "")
            _stale_tc = _stale_params.get("toolCall")
            _stale_title = (
                _stale_tc.get("title") if isinstance(_stale_tc, dict) else ""
            ) or "<unknown tool>"
            # Hand back everything retained so far BEFORE the await below,
            # which is the ONE await in this loop. reject_tool writes to the
            # child's stdin and that write is not bounded short: a backend
            # that already delivered a command response but has stopped
            # reading its own stdin applies backpressure that blocks it, and
            # an owed waiter carries a 60s deadline it would burn while its
            # frame sat in this list. The await is also the yield point at
            # which that waiter gets scheduled, so handing the frame back
            # here is what actually pays it. Cleared so the re-injection
            # after the loop cannot put the same frame back twice; anything
            # the waiter did not take is re-read by this loop and retained
            # again, which terminates because the queue only shrinks.
            #
            # This is also why the re-injection after the loop needs no
            # try/finally: _stale_owed is empty at the only interruption
            # point, so the CancelledError below cannot strand a retained
            # frame.
            for _owed in _stale_owed:
                self._queue.put_nowait(_owed)
            _stale_owed.clear()
            # Audit FIRST (off-loop, so it never delays the answer): the
            # reject below is a bounded wire write that can fail, and a
            # permission decision must leave its SEL record either way.
            self._audit_handle_reject(
                stale.id,
                str(_stale_title),
                "stranded_request_pre_turn_drain",
                sub_session_id=(_stale_sid if _stale_sid != self._session_id else ""),
            )
            # The model reads the answer in the session's record: say it was no person's.
            _stale_reject: dict[str, str] = {}
            if self._runtime.acp_backend == ACP_BACKEND_KAS and rejects_once(
                _stale_params, _reject_id
            ):
                _stale_reject["reason"] = host_reject_reason(
                    "no turn of this session was reading its requests", cause=DENY_CAUSE_UNROUTABLE
                )
            try:
                await self.reject_tool(stale.id, **_stale_reject)
                # A stale request belongs to no turn of ours, so its reject
                # says nothing about the steers of the turn starting now.
                self._turn_steering_denied = False
            except asyncio.CancelledError:
                # The prompt was cancelled mid-drain: put the request back
                # for the NEXT drain instead of dropping it un-answered
                # (a dropped server→client request strands the backend's
                # oneshot — the exact hang this drain exists to prevent).
                self._queue.put_nowait(stale)
                # _turn_done was already cleared for THIS turn, and the
                # BaseException guard that would restore it wraps only
                # the send_request below — re-raising from here without
                # setting it would leave the handle permanently
                # turn-active and every later prompt() rejected.
                self._turn_done.set()
                raise
            except Exception:
                # A reject that failed to SEND left the child waiting on
                # a stranded oneshot with no proof any answer reached the
                # backend. The pipe cannot be trusted — escalate to the
                # runtime's dead-marking so the child's wait dies with
                # the process instead of hanging invisibly.
                logger.exception("failed to answer stranded permission request")
                self._runtime._mark_dead("pre-turn drain reject failed")
                continue
            logger.warning(
                "rejected permission request id=%s stranded in the "
                "pre-turn drain (abandoned turn or between-turns child "
                "frame) — answering so the backend cannot hang",
                _loggable_request_id(stale.id),
            )
            # Crew-card notice ONLY for a child-origin strand: the card
            # keys on sub_session_id, so the parent's own session id (an
            # abandoned parent-turn request) can never match a card —
            # emitting it would name the wrong actor. The parent case is
            # covered by the WARNING + SEL record.
            if _stale_sid and _stale_sid != self._session_id:
                self._pending_reject_notices.append((_stale_sid, str(_stale_title)))
        elif stale is not None and is_elicitation_request(stale):
            # An MCP server's elicitation that arrived while no turn was
            # reading (an abandoned turn's tool still running). Like a stranded
            # permission it is a server->client REQUEST the engine waits on, so
            # it is answered -- `cancel`, the answer nobody-was-asked takes --
            # rather than dropped with the frames around it.
            for _owed in _stale_owed:
                self._queue.put_nowait(_owed)
            _stale_owed.clear()
            self._audit_elicitation_decision(
                stale.id, ELICITATION_CANCEL, "stranded_request_pre_turn_drain"
            )
            try:
                await self._runtime.send_response(
                    stale.id, elicitation_reply(stale.method, ELICITATION_CANCEL, person=False)
                )
            except asyncio.CancelledError:
                self._queue.put_nowait(stale)
                self._turn_done.set()
                raise
            except Exception:
                logger.exception("failed to answer stranded elicitation request")
                self._runtime._mark_dead("pre-turn drain elicitation cancel failed")
                continue
            logger.warning(
                "cancelled elicitation request id=%s stranded in the pre-turn drain",
                _loggable_request_id(stale.id),
            )
        else:
            # A frame no turn read can still be the one that moved this session's
            # permission state; the refusal runs inside the turn guard below.
            if host_checks_sessions(self._runtime):
                self._note_permission_state(stale)
            # A compaction terminal can land between turns. It still pays an
            # unresolved idle-compaction debt before this drain discards it.
            consume_stale_compaction_status(self, stale)
            # A claude child's lifecycle update between turns (it finished) still
            # settles its row, as the per-chat client reads it in a later turn:
            # its card shows it ended, a Stop does not name it, and its
            # redactor goes. What that reading yields (the text the redactor
            # held, the roster) is shown at the head of this turn's dispatch.
            if stale is not None and _is_claude_subagent_update(self, stale):
                if not _claude_roster_reset:
                    # This turn's roster starts here, so the roster this update
                    # yields names only children seen in this turn, not the
                    # cards the last turn already closed.
                    self._reset_claude_child_turn()
                    _claude_roster_reset = True
                _read = self._claude_child_events(stale)
                if _read is not None:
                    self._drained_child_events.extend(_read[0])
            # Everything that is not a permission request is DISCARDED, which
            # is correct (it belongs to a turn nobody is reading any more) but
            # was silent. Count it — and CLASSIFY it: a response (``method``
            # is None, ``id`` set — a request can never have ``method`` None,
            # so a terminal cannot reach the branch above) whose result
            # carries a non-empty string ``stopReason`` is by construction
            # the abandoned turn's terminal, read exactly as the live turn
            # reads its own; an ERROR response is terminal-shaped too
            # (_run_turn ends the turn on one), with no stopReason to name —
            # but it is NOT attributed to the abandoned turn, because a late
            # error answer to a concurrently timed-out command call
            # (send_command / compact / set_config_option, re-injected by
            # _wait_for_response's finally) is indistinguishable here. The
            # warning below states the shape, never the owner. The isinstance
            # guard on the leaf mirrors _dispatch.py's wire-stopReason
            # reader: a truthy non-str here would raise on the set membership
            # below, and this arm runs OUTSIDE the _turn_done restoration
            # guard — an escape would wedge the handle permanently.
            if _jobs_queue and stale is not None:
                from kiro_crew.acp import kas_background_jobs

                kas_background_jobs.note_drained(self._session_id, [stale])
            if _is_between_turn_state(stale):
                # KAS re-advertises its commands after each prompt's answer, read here.
                self._note_kas_advertised_commands(stale)
                _stale_state += 1
                continue
            if stale is not None and not stale.fanout_no_owner:
                # Any other frame of this session's that no turn read may have
                # been the one that dropped its pictures (a late compaction or
                # clear), so the record cannot vouch for the conversation across
                # it. A frame that only reports state, as KAS sends after every
                # answer, cannot have dropped them.
                _stale_owned_dropped = True
            _stale_dropped += 1
            if stale is not None and stale.method is None and stale.id is not None:
                _stale_result = stale.result or {}
                _stale_reason = ""
                if isinstance(_stale_result, dict):
                    _stale_reason = _stale_result.get("stopReason", "")
                if isinstance(_stale_reason, str) and _stale_reason.strip():
                    _stale_terminals += 1
                    _stale_cleaned = _stale_reason.strip()
                    if _stale_cleaned in _DRAIN_CLOSED_STOP_REASONS:
                        _stale_reasons.append(_stale_cleaned)
                    elif _stale_cleaned.upper() == STOP_REASON_CONTENT_FILTERED_WIRE:
                        # The one spelling _dispatch.py also normalizes
                        # case-insensitively; log the canonical constant.
                        _stale_reasons.append(STOP_REASON_CONTENT_FILTERED_WIRE)
                    else:
                        _stale_reasons.append("<non-standard>")
                elif stale.error is not None:
                    _stale_terminals += 1

    # After the drain: what it just answered was asked before this turn.
    open_cancel_doubt(self)
    # The held cloud replays now go to the dispatch loop, which answers them on
    # the normal approval path; the next drain must not keep them again.
    if _cloud_kept:
        self._cloud_replayed_permissions.difference_update(_cloud_kept)
    # A pending agent-started turn's frames go back first, in arrival order, for
    # this turn's dispatch loop. A start the drain did not find (a request's
    # reader took it) is forgotten: nothing is left to hand off.
    self._agent_turn_start = None
    for _agent_frame in _agent_frames:
        self._queue.put_nowait(_agent_frame)
    for _owed in _stale_owed:
        # Order-preserving: the frames go back in the order they were read,
        # and a waiter that has since given up is harmless — the dispatch
        # loop drops a response with no entry in _awaited_responses, and the
        # next drain would too.
        self._queue.put_nowait(_owed)

    if _stale_dropped:
        # One line per turn; count + terminal tally only. The stopReason
        # clause names closed protocol values exclusively (see
        # _DRAIN_CLOSED_STOP_REASONS), DISTINCT values once each (the queue
        # is unbounded, so the clause must not grow per frame — the tally
        # carries multiplicity), and is omitted when there were none — the
        # explicit "0 of them" is the reassuring reading an operator could
        # not get from the old hedge.
        _stale_reason_note = (
            " (stopReason: %s)" % ", ".join(sorted(set(_stale_reasons))) if _stale_reasons else ""
        )
        logger.warning(
            "pre-turn drain discarded %d leftover frame(s) on this "
            "session; %d of them were terminal-shaped responses%s — "
            "those frames reached no consumer",
            _stale_dropped,
            _stale_terminals,
            _stale_reason_note,
        )
    if _stale_state:
        # Expected on every fresh session and after every answer: DEBUG, the
        # count only, for the same reason the WARNING above carries no content.
        logger.debug(
            "pre-turn drain dropped %d between-turn state notification(s) on "
            "this session (no turn content, response or request among them)",
            _stale_state,
        )

    if _stale_owned_dropped:
        self._forget_sent_images()

    if agent_started and not _agent_frames:
        # A prompt or a request's reader took the agent's frames first.
        self._agent_turn_reading = False
        self._turn_done.set()
        return

    self.last_prompt_stats = self.last_prompt_stats.carry_over()
    self._counted_tool_call_ids.clear()
    self._engine_fallback.begin_prompt(self)
    # Credits reported between turns belong to no turn's window; this turn
    # bills them (see ``_track_metadata``).
    stats = self.last_prompt_stats
    stats.credits = add_credits(stats.credits, getattr(self, "_between_turn_credits", 0.0))
    self._between_turn_credits = 0.0

    # send_request must be inside the turn-state guard: _turn_done was just
    # cleared above, so if the request raises (e.g. AcpRuntimeDead on a
    # broken pipe) before the try/finally below is entered, _turn_done would
    # stay cleared forever — is_turn_active would report True permanently and
    # every future prompt() on this handle would be rejected. Re-set it on
    # failure so the handle stays reusable.
    #
    # The guard catches BaseException, not Exception: asyncio.CancelledError
    # derives from BaseException, and BOTH awaits below are cancellation
    # points. A turn cancelled or timed out while the prompt is still being
    # assembled would otherwise wedge the handle permanently — the exact
    # failure this guard exists to prevent, just arriving by a different
    # exception hierarchy. Re-raised unchanged, so cancellation still
    # propagates.
    try:
        # A session that left its required permission state between turns is
        # closed here, before its prompt goes out.
        if host_checks_sessions(self._runtime):
            await self._refuse_moved_permission_state()
        # Offer synchronously after the drain, before request building can yield
        # and queue a connected status that makes a reset unsafe. Only a server
        # a user message named is a candidate. The consent link is consumed by
        # this turn's dispatch loop. The ask is matched again first: a server
        # it names may be tracked only since the drain read its status.
        if sign_in_ask:
            self.want_mcp_sign_in_named(sign_in_ask)
        self._match_mcp_sign_in_ask()
        # An accepted start leaves the wanted set; the prompt built below is
        # told of it (see ``_tell_sign_in_started``).
        _wanted_before = self._mcp_sign_in_wanted & self._mcp_sign_in_needed
        _asked_before = set(self._mcp_sign_in_asked)
        self._offer_mcp_sign_in()
        # A server that failed for want of a credential, or lost its
        # connection, is connected again here, after the sign-in offer: the
        # offer takes the runtime's one consent-URL slot first, and a
        # re-attempt never needs it.
        self._reattempt_failed_mcp_servers()
        if runtime_fabric_on() and observe_idle is None and not agent_started:
            from kiro_crew.acp.mcp_front_hold_fabric import hold_front_reconnects

            await hold_front_reconnects(self)
        # Build the request FIRST (for prompts, the slow, cancellable
        # image-encoding part — see prompt()'s _build), then mark the turn
        # active immediately before the write: a child permission frame
        # read by the runtime between the write and the mark would
        # otherwise be auto-answered as "between turns" even though this
        # owner's turn had begun. Marking pre-build instead would claim an
        # active turn during a long image-encoding stint in which nothing
        # consumes the queue. The BaseException guard unmarks on any
        # failure so a dead write cannot leave the session permanently
        # routed-to.
        # Before the frame goes out: a write that raises may still have reached
        # the engine, and an agent-started turn is the engine's own.
        self.holds_engine_state = True
        if agent_started:
            # Nothing to send: the agent's own frames are already queued.
            _params: dict[str, Any] = {}
            _mark = getattr(self._runtime, "mark_turn_active", None)
            if _mark is not None:
                _mark(self._session_id, True)
            req_id = AGENT_STARTED_REQUEST_ID
        else:
            _method, _params = await build_request()
            # Read after the build: one put off for a re-attempt, or asked for by a
            # probe or a saved sign-in's try, may have started since the offer above.
            # No status is read meanwhile, so only a start leaves the wanted set.
            _wanted_before |= self._mcp_sign_in_asked - _asked_before
            _sign_in_started = tuple(sorted(_wanted_before - self._mcp_sign_in_wanted))
            _tell_sign_in_started(_method, _params, _sign_in_started)
            # After the last change to the prompt: its final size decides.
            kas_approve_for_me.show_own_words(self, _params, own_words)
            if observe_idle is None:
                await request_limit_gate.before_send()
            _mark = getattr(self._runtime, "mark_turn_active", None)
            if _mark is not None:
                _mark(self._session_id, True)
            if observe_idle is None:
                # Its gate is asked under the write lock, right before the frame goes out.
                start = PromptStart(self, prompt_gate)

                def _before_write() -> None:
                    start.under_lock()
                    request_limit_gate.going_out()

                req_id = await self._runtime.send_request(
                    _method, _params, on_reserved=start.reserved, before_write=_before_write
                )
                self._prompt_written = True
                self._first_event_due_since = platform_compat.awake_now()
                # getattr: a handle built with ``__new__`` has no count of its own yet.
                self.prompts_written = getattr(self, "prompts_written", 0) + 1
            else:
                # Nothing to send: the engine started this turn itself.
                req_id = _OBSERVE_NO_REQUEST
        _sent_at = time.monotonic()
    except BaseException:
        self._mcp_sign_in_ask = ""
        self._mcp_sign_in_asked.clear()
        self._agent_turn_reading = False
        self._turn_done.set()
        _mark = getattr(self._runtime, "mark_turn_active", None)
        if _mark is not None:
            _mark(self._session_id, False)
        raise

    # Did a terminal reach the consumer, and did this generator finish of its
    # own accord? Together these answer a question no layer above can: the
    # dashboard reads "no EVENT_COMPLETE" as an empty response and cannot tell
    # whether the backend never closed the turn or the consumer simply walked
    # away. Only a CLEAN exhaustion is reported, which is what makes the
    # warning spam-free: a consumer close (GeneratorExit), a cancellation, and
    # any raised error all leave `_exhausted_clean` False and are already
    # logged by whoever caused them.
    _yielded_terminal = False
    _exhausted_clean = False
    # Chat runtime sharing telemetry: the chat leases on this process when the
    # prompt went out, ``0`` unless this session holds one of them (a subagent
    # on its host's process, a background runtime), and whether this turn's
    # first event has been counted yet.
    _share_tenants = chat_leases_on(self._runtime, getattr(self, "_session_key", ""))
    _share_shared = on_shared_process(self._runtime)
    _share_backend = getattr(self._runtime, "acp_backend", None)
    _share_started = False
    # A provider failure that codex-acp wrote as text (see
    # ``ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR``). A candidate chunk is
    # HELD, together with a steer-consumed report behind it, until the turn
    # shows what it was: an ``end_turn`` right after it means the turn ended
    # on the adapter's error, and the turn raises that error instead of
    # completing; any other event of this turn releases everything held, in
    # order and unchanged. A slash-command prompt is
    # never held, because its output is unattributed text by design.
    _hold_unattributed = getattr(
        self._runtime, "acp_backend", ""
    ) in ACP_BACKENDS_UNATTRIBUTED_TERMINAL_ERROR and not prompt_is_adapter_command(_params)
    _held: list[AcpEvent] = []
    self._codex_bare_failure = None
    _turn_events = (
        self._dispatch_events(req_id, timeout, extract_command_result=extract_command_result)
        if observe_idle is None
        else self._dispatch_events(req_id, timeout, observe_idle=observe_idle)
    )
    if getattr(self._runtime, "acp_backend", "") in ACP_BACKENDS_FAILURE_TEXT_BEFORE_ERROR:
        # A failed request's text must not mark a steer read.
        _turn_events = hold_read_receipts(_turn_events, self)
    _dispatch = drop_end_token(_turn_events)
    workflow_steer.start_turn(self, prompted=not agent_started)
    try:
        if self._cancelled and self._prompt_written:
            # A Stop that landed while this prompt was being built wrote its
            # session/cancel before the engine held the prompt, so that cancel
            # ended nothing. Say it again now that the prompt is out. Here, not
            # before the write's guard: a consumer cancelled during this write
            # leaves the prompt recorded as abandoned. A Stop that lands inside
            # the write itself can send a second cancel, which the engine
            # ignores once the prompt is cancelled.
            # shortcut: the grace still runs from the first cancel, so a build
            # that outlasts it after the Stop ends unacked; restart the clock
            # here if slow builds show up as Stop hard resets.
            try:
                await self._runtime.send_notification(
                    METHOD_CANCEL, {"sessionId": self._session_id}
                )
            except AcpRuntimeDead:
                # A process that died after the prompt went out is the dispatch
                # loop's to report, with the prompt's delivery as it stands.
                logger.debug("re-sent session/cancel for %s failed", self._session_id)
        # Surface any drain-time rejections (see the pre-turn drain above)
        # as crew-card activity before the turn's own events — the user
        # sees WHY a child's tool failed instead of an unexplained error.
        # INSIDE the try/finally: these are yields, i.e. abandonment
        # points. A consumer that closes the stream at a notice yield
        # would otherwise skip mark_turn_active(False)/_turn_done and
        # wedge the handle as permanently turn-active.
        # Snapshot-and-clear BEFORE yielding: the rejects were already
        # sent, so a consumer that abandons the stream mid-notice must
        # not see the same notices replayed at the next turn's start.
        _notices = list(self._pending_reject_notices)
        self._pending_reject_notices.clear()
        for _n_sid, _n_title in _notices:
            _n_shown = redact_text(str(_n_title)[:4096])[:120]
            yield AcpEvent(
                kind=EVENT_SUBAGENT_ACTIVITY,
                sub_session_id=_n_sid,
                text=f"Blocked: permission auto-rejected (stranded between turns): {_n_shown}",
                title=_n_shown,
                auto_reject_reason=AUTO_REJECT_STRANDED_BETWEEN_TURNS,
            )
        async for _incoming in _dispatch:
            if (
                not _share_started
                and not _incoming.runtime_global
                and not _incoming.synthetic_completion
            ):
                # Prompt written -> this turn's first own event back. A
                # co-tenant's fanned frame is not this turn starting, and a
                # terminal the watchdog made up is not the backend answering.
                _share_started = True
                self._first_event_due_since = None
                record_turn_started(
                    tenants=_share_tenants,
                    delay_secs=time.monotonic() - _sent_at,
                    backend=_share_backend,
                    shared=_share_shared,
                )
            _out: list[AcpEvent] = [_incoming]
            _failure: dict[str, Any] | None = None
            if _hold_unattributed:
                if is_unattributed_error_candidate(_incoming) or (
                    _held and _incoming.kind == EVENT_STEER_CONSUMED
                ):
                    # Held, not dropped. A steer the turn reports consumed is
                    # held with it: if the turn failed, that steer was not
                    # consumed, and leaving the report out is what lets the
                    # caller queue it again.
                    _held.append(_incoming)
                    continue
                if _held and (_incoming.runtime_global or _incoming.kind == EVENT_TOOL_CALL_FACTS):
                    # Another tenant's fanned-out frame on a shared process
                    # says nothing about how THIS turn ended: pass it through
                    # and keep holding.
                    pass
                elif _held:
                    if (
                        _incoming.kind == EVENT_COMPLETE
                        and _incoming.stop_reason == STOP_REASON_END_TURN
                        and not _incoming.synthetic_completion
                    ):
                        _failure = unattributed_terminal_error(
                            [e.text for e in _held if is_unattributed_error_candidate(e)]
                        )
                    if _failure is not None:
                        # The adapter's error is the turn's failure: none of
                        # the held text is delivered as an answer, and the
                        # turn's ``end_turn`` is not delivered as a success.
                        _out = [
                            e
                            for e in _held
                            if not is_unattributed_error_candidate(e)
                            and e.kind != EVENT_STEER_CONSUMED
                        ]
                        _codex_settle = self._settle_codex_compaction(_incoming.stop_reason)
                        if _codex_settle is not None:
                            _out.append(_codex_settle)
                    else:
                        # Anything else after the held text -- more content,
                        # a permission request, another terminal -- means it
                        # was not the turn's failure. Delivered as it was.
                        _out = [*_held, _incoming]
                    _held = []
            for event in _out:
                # Park accounting. The consumer holds this event from here until
                # it comes back for the next one, and that interval is CONSUMER
                # time, not backend silence: the dispatch loop is suspended at
                # its own yield throughout, so its idle clocks would otherwise
                # charge a consumer-side await to the runtime. Measured at this
                # single choke point because `_dispatch_events` yields from 15
                # places and every one of them funnels through this `async for`.
                self._parked_since = platform_compat.awake_now()
                if event.kind == EVENT_COMPLETE:
                    if not _yielded_terminal:
                        record_turn_ended(
                            tenants=_share_tenants,
                            stop_reason=event.stop_reason,
                            backend=_share_backend,
                        )
                    # A codex compaction that errors sends no terminal of its own,
                    # so close it out HERE -- before the turn's terminal, so a
                    # consumer that reads a compaction terminal to leave its
                    # compacting state sees it inside the turn it belongs to.
                    #
                    # This site rather than the dispatch loop's own terminals:
                    # ``_dispatch_events`` yields EVENT_COMPLETE from eight places
                    # (including its timeout arm) and every one funnels through
                    # this ``async for``, which is the same reason the park
                    # accounting above is measured here. Settling at each producer
                    # would be eight edits and one of them would be missed.
                    _codex_settle = self._settle_codex_compaction(event.stop_reason)
                    if _codex_settle is not None:
                        yield _codex_settle
                    # Every terminal closes this turn's native cards, and the
                    # next turn resets the roster, so the text an announced
                    # child's redactor still holds goes onto its card now,
                    # whatever ended the turn (an end_turn, a timeout, a stale
                    # recovery). Same choke point, same reason as above. A claude
                    # child still running keeps its redactor: it outlives this turn.
                    for _held_text in self.flush_native_child_text(
                        keep_working_claude=event.stop_reason != STOP_REASON_CANCELLED
                    ):
                        yield _held_text
                    # Set BEFORE the yield: a consumer that closes the stream ON
                    # the terminal still received it, and marking it after would
                    # report a lost terminal that was in fact delivered.
                    _yielded_terminal = True
                try:
                    yield event
                finally:
                    # `finally`, not a trailing statement: an abandoned generator
                    # unwinds with GeneratorExit and would otherwise leave
                    # `_parked_since` set forever, which reads from outside as a
                    # turn parked since the abandonment.  Guard against None:
                    # a turn boundary (line ~517) may reset _parked_since before
                    # a lingering generator's finally fires on GC.
                    if self._parked_since is not None:
                        self._parked_total += platform_compat.awake_now() - self._parked_since
                        self._parked_since = None
            if _failure is not None:
                await _dispatch.aclose()
                # The same state the backend's own error response leaves:
                # no stop reason, because the turn did not complete.
                self._last_stop_reason = ""
                # Under KAS machine mode a refused credential is the host token's.
                # Under Crew's sign-in one is checked before it reads as signed out.
                await raise_prompt_error(
                    self._runtime,
                    _failure,
                    self._advertised_model_ids(),
                    backend=getattr(self._runtime, "acp_backend", ""),
                )
        for event in _held:
            # The dispatch loop returned with no terminal behind the held
            # text, so nothing showed it was a failure: deliver it as text.
            yield event
        _held = []
        # Reached only when the dispatch loop returned on its own — not on a
        # close, a cancel, or an exception.
        _exhausted_clean = True
    except AcpError:
        # codex-acp from 2.16.1 answers a failed turn with a bare ``Codex turn failed.``
        # Read the preceding error text as the turn's failure, as in the ``end_turn`` case.
        _bare, self._codex_bare_failure = self._codex_bare_failure, None
        if _bare is None:
            raise
        _codex_settle = self._settle_codex_compaction("")
        if _codex_settle is not None:
            yield _codex_settle
        _written = unattributed_terminal_error(
            [e.text for e in _held if is_unattributed_error_candidate(e)]
        )
        if _written is None:
            raise
        _held = []
        from kiro_crew.agent_sdk.kas_machine import raise_turn_error

        raise_turn_error(
            self._runtime,
            with_codex_status(_written, _bare),
            self._advertised_model_ids(),
            backend=getattr(self._runtime, "acp_backend", ""),
        )
    except (asyncio.CancelledError, GeneratorExit):
        if not _yielded_terminal and not agent_started and observe_idle is None:
            # The consumer left before the turn ended (a caller's timeout, a
            # cancelled task, a closed stream). The backend has not been told,
            # so its late frames would reach the next turn on this session.
            # An observed turn sent no request, so there is no response to
            # wait out: its late frames meet the next turn's drain.
            self._abandoned_prompt_id = req_id
            # The engine may still answer it unseen, so its row is not one to rewind.
            self._kas_prompt_row = None
            # What the cut turn was waiting on, named by id, tool name and age
            # only: a later "prompt already in progress" on this session is
            # otherwise unattributable, and the next prompt clears the map.
            # The last frame's age tells a backend still streaming at the cut
            # from one silent for most of the turn.
            _now = time.monotonic()
            _open_calls = ", ".join(
                f"{_loggable_request_id(call_id)} "
                f"({_loggable_request_id(state.tool_name or 'unnamed')}, "
                f"open {_now - state.dispatch_ts:.0f}s)"
                for call_id, (state, _aux) in self._tool_tracker.active_calls.items()
            )
            _frame_at = self.session_activity_at
            logger.warning(
                "prompt req %s cut before its terminal after %.0fs [session=%s sid=%s]; "
                "open tool calls: %s; %s",
                req_id,
                _now - _sent_at,
                self._session_key,
                self._session_id,
                _open_calls or "none",
                "no frame" if _frame_at is None else f"last frame {_now - _frame_at:.0f}s ago",
            )
        raise
    finally:
        # An ended turn's late call may reach the gateway while the next turn runs:
        # it vouches for nothing (``agent_sdk.open_calls``) until the next clear.
        self._tool_tracker.spend_all()
        # A consumer that stopped reading leaves the dispatch chain paused; close it
        # now, as a clean end would have, so what it holds is settled before the
        # turn's end is noted (``hold_read_receipts``).
        await _dispatch.aclose()
        # The ask ends with its turn: a later cron or sub-agent turn never
        # matches an old message.
        self._mcp_sign_in_ask = ""
        self._mcp_sign_in_asked.clear()
        if _mark is not None:
            _mark(self._session_id, False)
        self._agent_turn_reading = False
        self._first_event_due_since = None
        workflow_steer.end_turn(self)
        if not self._turn_done.is_set():
            self._turn_done.set()
        if self._live_wire is not None and self._abandoned_prompt_id is None:
            self._live_wire.reader_left(prompt=req_id)
        # A cycle the agent began while this turn read is handed off now: a second
        # Claude cycle, or a second KAS job's wake queued behind the first. A no-op
        # on a queue that reads no agent-started turn (``_rearm_agent_turn``).
        self._rearm_agent_turn()
        if _exhausted_clean and not _yielded_terminal:
            # The dispatch loop synthesizes a terminal on every path it knows
            # about (timeout, stale, tool stall, cancel-unacked), so reaching
            # here means one of its exits has none — and the consumer is left
            # deciding what an unclosed turn means. Content-free by
            # construction: this line carries no count, no text and no ids,
            # because the only fact it has to report is that it happened.
            logger.warning(
                "prompt stream for this session ended without a terminal "
                "completion event; the caller will see the turn as producing "
                "nothing"
            )


# ── Internal dispatch ──


async def _close_abandoned_turn(self: AcpSessionHandle, *, bill: bool = False) -> None:
    """Cancel the turn a consumer abandoned and wait for its answer.

    ``session/update`` frames carry no request id, so the only boundary
    between the abandoned turn's frames and the next turn's is the abandoned
    prompt's own answer. This sends ``session/cancel`` and waits up to
    ``_CANCEL_GRACE_SECS`` for that answer; :meth:`_wait_for_response`
    re-queues every frame it read on the way, and the pre-turn drain that
    follows discards them. A backend that does not answer within the grace
    costs that one wait, logged, and the turn goes ahead.

    ``bill`` also adds what those frames and the answer bill to the abandoned
    turn's own ``last_prompt_stats`` (see :meth:`close_abandoned_turn`). The
    frames are re-queued and discarded all the same, and the drain bills
    nothing, so nothing is counted twice.

    The id is cleared only once the answer arrived or the grace ended. A turn
    cancelled while it waits here, or that fails to send the cancel, leaves
    the id in place, so the next turn closes the abandoned turn again.
    """
    req_id = self._abandoned_prompt_id
    if req_id is None:
        return

    def _bill_frame(msg: JsonRpcMessage) -> None:
        # Not ``_track_metadata``: with ``_turn_done`` set it holds credits for the
        # NEXT turn's bill. Only a frame this session owns: a co-tenant's fanned-out
        # copy is not its bill.
        if msg.fanout_no_owner:
            return
        params = msg.params if isinstance(msg.params, dict) else {}
        action = self._classify(msg)
        if action == "metadata":
            stats = self.last_prompt_stats
            stats.credits = add_credits(stats.credits, parse_metadata(params)[1])
        elif action == "update" and self._runtime.acp_backend == ACP_BACKEND_KAS:
            update = params.get("update")
            if not isinstance(update, dict) or update.get("sessionUpdate") != UPDATE_SESSION_INFO:
                return
            kiro = kas_wire.kiro_meta(update)
            if kiro is not None and kiro.get(kas_wire.FIELD_KIND) == kas_wire.KIND_TURN_COMPLETION:
                self._apply_kas_turn_completion(kiro)

    self._stray_cancel = True  # it can still reach the next turn
    await self._runtime.send_notification(METHOD_CANCEL, {"sessionId": self._session_id})
    try:
        answer = await self._wait_for_response(
            req_id, timeout=_CANCEL_GRACE_SECS, observe=_bill_frame if bill else None
        )
    except AcpError as exc:
        logger.info(
            "abandoned turn did not close cleanly before the next prompt (%s)",
            type(exc).__name__,
        )
    else:
        if bill:
            # shortcut: kiro-cli sends a cancelled prompt's last metadata frame
            # after its answer (``_dispatch_events``), so that frame is not billed
            # here; read on past the answer when kiro-cli helper turns need it.
            self._track_prompt_usage(answer.result or {})
    if self._abandoned_prompt_id == req_id:
        self._abandoned_prompt_id = None


async def close_abandoned_turn(self: AcpSessionHandle) -> None:
    """Close the turn its consumer abandoned now, and bill what the close reads.

    For a caller that holds the session for one turn and accounts for it before
    handing the session on (``llm_helpers.background_turn``): a turn its own
    timeout cut has not been billed yet, because the backend bills a prompt as
    it ends. The close is the one the next prompt would run, with the same
    cancel and grace, so that prompt has nothing left to close. Does nothing
    when no turn was abandoned.
    """
    await self._close_abandoned_turn(bill=True)
