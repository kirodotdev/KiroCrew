"""Turn an ``AcpClient`` session's tool-call frames into events, and audit them.

Text chunk, tool_call, update and refinement extraction with the per-call provenance
caches the permission path reads, the ACP-layer SEL audit record, the Pre/PostToolUse
hook fires, and the tool results read back from kiro-cli's session JSONL.

Each function here whose first parameter is ``self`` is an ``AcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_jsonl_pos``, ``_observed_tool_inputs``, ``_stale_eligible``,
``_tool_call_diff_path``, ``_tool_call_identity_unreadable``, ``_tool_call_input_redacted``,
``_tool_call_inputs``, ``_tool_call_is_shell``, ``_tool_call_mcp_server``,
``_tool_call_params``, ``_tool_call_tool_name``, ``_tool_dispatched``.

Instance fields read: ``_active_tool_calls``, ``_agent``, ``_audit_source``, ``_batch_window``,
``_claude_confirmed_mode``, ``_claude_reported_mode``, ``_copilot_ambiguous_mcp_calls``,
``_copilot_unmatched_titles``, ``_observed_tool_calls``, ``_permission_mode``,
``_sel_settled_tool_calls``, ``_session_id``, ``_session_key``,
``_tool_call_harness_tool_name``, ``_tool_call_unclassified``, ``last_prompt_stats``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import batch_guard, tool_output_facts
from kiro_crew.acp._dispatch import (
    _dumps_degraded,
    _without_image_data,
    classify_tool_call,
    claude_mcp_stamp,
    derive_edit_diff,
    extract_tool_purpose,
    is_rendered_edit_diff,
    log_unrenderable_content,
    make_unified_diff,
    redact_text,
)
from kiro_crew.acp._dispatch import select_tool_title as _select_tool_title
from kiro_crew.acp._dispatch import (
    settles_on_arrival,
    stated_harness_tool_name,
    tool_call_content_text,
)
from kiro_crew.acp.client_timeouts import _SEL_AUDIT_TIMEOUT_SECONDS
from kiro_crew.acp.harness.copilot import (
    COPILOT_IDENTITY_OVERFLOW,
    COPILOT_IDENTITY_RECORDS_MAX,
    COPILOT_TITLE_MAX_CHARS,
    TOOL_CALL_CACHE_MAX_KEY_CHARS,
    note_copilot_identity_record,
)
from kiro_crew.acp.harness_tool_names import start_event_tool_id
from kiro_crew.acp.native_child_stamp import parent_tool_use
from kiro_crew.acp.read_path_arg import read_path_arg
from kiro_crew.acp.tool_call_facts import read_tool_call_facts
from kiro_crew.acp.types import (
    CC_PERMISSION_MODE_AUTO,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    EVENT_TOOL_RESULT,
    TERMINAL_TOOL_STATUSES,
    UPDATE_AGENT_MESSAGE_CHUNK,
    UPDATE_AGENT_THOUGHT_CHUNK,
    UPDATE_TOOL_CALL,
    UPDATE_TOOL_CALL_UPDATE,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_AGY,
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL,
)
from kiro_crew.config.paths import kiro_sessions_dir
from kiro_crew.executors import subprocess_executor
from kiro_crew.hook_output import SPEC_HOOK_OUTPUT_CHAR_CAP
from kiro_crew.hooks import (
    HOOK_EVENT_POST_TOOL_USE,
    fire_tool_hooks,
    get_global_hook_store,
    hook_tool_input,
)
from kiro_crew.json_line import parse_json_object_line
from kiro_crew.jsonl_util import bounded_raw_records_with_offsets
from kiro_crew.mcp_gateway.tool_surface import mcp_identity_name
from kiro_crew.metrics.tool_calls import note_tool_call_started, record_tool_call_finished
from kiro_crew.security.credential_sources import tool_output_fingerprints
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")


# Cap the structured-tool-params cache so a stream of ToolCall notifications with
# no matching request_permission can't grow it without bound (the entries are
# popped on the permission event and wholesale-cleared per prompt; this is just a
# backstop for the pathological no-permission case).
_MAX_CACHED_TOOL_PARAMS = 256


# Canonical ACP tool-kind value for shell/exec tools. kiro-cli and
# claude-agent-acp both report shell commands with kind="execute", and so does
# codex-acp -- for its MCP tool calls too. _is_shell_kind() is therefore only
# the kind-half of the rule; the tool_call paths classify the WHOLE frame with
# _dispatch.classify_tool_call, which consults the adapter-authored MCP markers
# before the kind.
_ACP_SHELL_KIND = "execute"


def _is_shell_kind(kind: str | None) -> bool:
    """True when an ACP tool_kind denotes a shell/exec command (kind-only view)."""
    return kind == _ACP_SHELL_KIND


def _make_unified_diff(old: str, new: str, path: str, max_len: int = 65536) -> str:
    """Generate a unified diff string from old/new text, handling empty inputs.

    Thin delegate to :func:`kiro_crew.acp._dispatch.make_unified_diff`, kept as
    a module-level name for this file's call sites and tests; the truncation
    semantics (line-boundary cut + ``DIFF_TRUNCATION_MARK``) live in one place.
    """
    return make_unified_diff(old, new, path, max_len=max_len)


def _extract_text_chunk(self: AcpClient, msg: JsonRpcMessage) -> tuple[str | None, bool]:
    """Extract text from an agent_message_chunk or agent_thought_chunk update.

    Returns (text, is_thinking). is_thinking is True when the chunk is an
    ``agent_thought_chunk`` (claude-agent-acp emits reasoning under this
    dedicated update type) or when an ``agent_message_chunk``'s inner
    content block type indicates reasoning (kiro-cli style).
    """
    params = msg.params or {}
    update = params.get("update", {})
    # The update comes straight from the agent process; a non-dict value
    # (null/list/string) would raise AttributeError here, inside the
    # prompt-turn dispatch path — same boundary rule as _track_usage_update.
    if not isinstance(update, dict):
        return None, False
    kind = update.get("sessionUpdate")
    if kind == UPDATE_AGENT_MESSAGE_CHUNK:
        content = update.get("content", {})
        if not isinstance(content, dict):
            return None, False
        text = content.get("text")
        content_type = content.get("type", "text")
        is_thinking = content_type in ("thinking", "reasoning")
        # Every reader of model text comes through here, so the batch guard's
        # seen-token set is fed here once (``acp.batch_guard``).
        batch_guard.note_text(getattr(self, "_batch_window", None), text)
        return text, is_thinking
    if kind == UPDATE_AGENT_THOUGHT_CHUNK:
        content = update.get("content", {})
        if not isinstance(content, dict):
            return None, True
        text = content.get("text")
        batch_guard.note_text(getattr(self, "_batch_window", None), text)
        return text, True
    return None, False


async def _maybe_audit_tool_call(self: AcpClient, tool_event: "AcpEvent") -> None:
    """Emit a per-tool-call SEL audit for clients with no external audit loop.

    Worker-pool clients (the knowledge llm_pool) run tools
    through this AcpClient without going through chat_runner or SubagentManager,
    so their tool calls would otherwise never reach the security audit log.
    Gated on ``audit_source`` (None for chat / subagent clients, so they never
    double-log). Best-effort: a SEL failure must never break tool dispatch, but
    is logged at WARNING so audit-pipeline breakage surfaces to on-call.

    The ``sel().log_tool_invocation`` call is offloaded onto
    ``subprocess_executor()`` (the same dedicated pool the child-record
    offloads in this file use, e.g. ``_capture_child_records``) so that any
    SEL-backend I/O (file write, network, DNS) can never block the event loop
    and freeze the gateway heartbeat. The dedicated pool — rather than the
    default executor — isolates a call that can wedge on a stuck kernel
    resource, so a hung SEL backend cannot starve default-pool users. The
    offload is additionally bounded by ``asyncio.wait_for``: if the SEL call
    hangs, the ``await`` cannot stall this turn's tool dispatch indefinitely
    (a pending executor future never raises on its own) — the timeout raises
    ``TimeoutError`` (an ``Exception`` subclass), which the handler below
    swallows so dispatch always proceeds. Per the fault-isolation guideline a
    leaked worker thread is survivable; a stalled dispatch is not.
    ``tool_name``/``tool_kind`` use the same ``or`` fallbacks as the
    observed-tool-call bookkeeping above, so an audit record is always emitted
    with meaningful values rather than lost.
    """
    if not self._audit_source:
        return
    # Bind the guard-narrowed (non-None) audit_source into a local: mypy does
    # not carry the ``if not self._audit_source`` narrowing into the nested
    # lambda closure below, so referencing the attribute directly there would
    # be seen as ``str | None``.
    audit_source = self._audit_source
    try:
        await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(
                subprocess_executor(),
                lambda: sel().log_tool_invocation(
                    session_key=self._session_key or "",
                    agent=self._agent,
                    source=audit_source,
                    tool_name=tool_event.title or "unknown",
                    tool_kind=tool_event.tool_kind or "",
                    outcome="invoked",
                ),
            ),
            timeout=_SEL_AUDIT_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.warning("ACP-layer SEL audit failed", exc_info=True)


def _unasked_tool_call_row(
    client: AcpClient,
    *,
    call_id: str,
    title: str,
    kind: str,
    outcome: str,
    tool_status: str,
) -> dict[str, Any]:
    """The SEL row for one unasked call, built from the client's state now.

    Built without an await, so a caller that ends the process before writing the row
    still records the session, agent and attribution the call ran under.
    """
    return {
        "session_key": client._session_key or "",
        "agent": client._agent,
        "source": "acp",
        "tool_name": redact_text(title or "unknown"),
        "tool_kind": kind or "",
        "outcome": outcome,
        "request_id": call_id,
        "metadata": {**client._unasked_call_attribution(kind), "tool_status": tool_status},
    }


def _log_unasked_tool_call_row(row: dict[str, Any]) -> None:
    """Send one already-built unasked-call row to SEL."""
    sel().log_tool_invocation(**row)


async def _write_unasked_tool_call_row(row: dict[str, Any]) -> None:
    """Write one unasked call's row: bounded and best-effort."""
    try:
        await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), _log_unasked_tool_call_row, row
            ),
            timeout=_SEL_AUDIT_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.warning("ACP-layer SEL audit of an unasked claude call failed", exc_info=True)


def _unasked_call_audit_enabled(client: AcpClient) -> bool:
    """Whether a policy stop of this requested-``auto`` client records its unsettled calls."""
    return (
        getattr(client, "_permission_mode", None) == CC_PERMISSION_MODE_AUTO
        and not client._session_excludes_local_settings()
        and not getattr(client, "_audit_source", None)
        and getattr(client, "_sel_settled_tool_calls", None) is not None
    )


def _settle_unsettled_unasked_tool_calls(client: AcpClient) -> list[dict[str, Any]]:
    """Settle every current unasked call and return its ``interrupted_by_policy`` row.

    Awaits nothing, so a policy stop can end the process before any row is written
    (:func:`_write_unasked_tool_call_rows`). Once settled, a terminal update that races
    the stop writes no second row. Calls that asked already sit in the settled set and
    remain owned by the consumer that answered them. A permission request can still be
    unread when the stop lands, so every interrupted row is ``claude_unattributed``
    while retaining the confirmed ``permission_mode``.
    """
    if not _unasked_call_audit_enabled(client):
        return []
    settled = client._sel_settled_tool_calls
    rows = [
        _unasked_tool_call_row(
            client,
            call_id=call_id,
            title=title,
            kind=kind,
            outcome="interrupted_by_policy",
            tool_status="interrupted_by_policy",
        )
        for call_id, (title, kind) in client._observed_tool_calls.items()
        if call_id and call_id not in settled
    ]
    for row in rows:
        # A request_permission frame may still be unread when the stop lands, so an
        # interrupted call has no observed approver even in a confirmed auto session.
        row["metadata"].update(reason="claude_unasked_call", decided_by="claude_unattributed")
    settled.update(row["request_id"] for row in rows)
    return rows


async def _write_unasked_tool_call_rows(rows: list[dict[str, Any]]) -> None:
    """Write the rows :func:`_settle_unsettled_unasked_tool_calls` built, side by side."""
    await asyncio.gather(*(_write_unasked_tool_call_row(row) for row in rows))


async def _maybe_audit_unasked_tool_call(self: AcpClient, tool_result_event: "AcpEvent") -> None:
    """Write the SEL record for a claude call of an ``auto`` session that never asked.

    In ``auto`` mode Claude's own classifier approves a call, so the call sends no
    ``session/request_permission``: no consumer gate runs and no consumer writes a
    decision row for it. This writes that row once the call reaches a terminal
    status, so every unasked tool call of such a session has an SEL record. A call
    that did ask is skipped, because the consumer that answered it owns its record.

    Scope: a session that requested ``auto`` (seeded, then applied before the first
    prompt by ``_apply_claude_requested_mode``), or one that requested no mode while
    both Crew's confirmed mode for it (its start, until the Auto mode switch moves it)
    and its latest mode report (``_claude_reported_mode``) are ``auto``; never one on
    the exclusion path that is held to ``default``, and never an ``audit_source`` client
    (``_maybe_audit_tool_call`` already records each of its calls). The row names
    what approved the call (``_unasked_call_attribution``): Claude's classifier on
    ``AcpClient``, and on a claude session the mode it is
    confirmed in, which follows the mode reports of a session that requested ``auto``
    (``ClaudeAcpClient``, ``client_claude_mode``), with ``permission_mode`` naming that
    mode. A requested-``auto`` session confirmed in a mode that asks still gets a row,
    with ``decided_by`` ``claude_unattributed``.
    ``_sel_settled_tool_calls`` holds this turn's asked or recorded ids, so a call
    gets one row. Best-effort and bounded like ``_maybe_audit_tool_call``: an SEL
    failure or hang is logged and never breaks dispatch.
    """
    requested = getattr(self, "_permission_mode", None)
    if requested != CC_PERMISSION_MODE_AUTO and not (
        requested is None
        and getattr(self, "_claude_confirmed_mode", None) == CC_PERMISSION_MODE_AUTO
        and getattr(self, "_claude_reported_mode", None) == CC_PERMISSION_MODE_AUTO
    ):
        return
    if self._session_excludes_local_settings():
        return
    if getattr(self, "_audit_source", None):
        return
    settled = getattr(self, "_sel_settled_tool_calls", None)
    if settled is None:
        return
    status = tool_result_event.tool_status or ""
    call_id = tool_result_event.tool_call_id or ""
    if status not in TERMINAL_TOOL_STATUSES or not call_id:
        return
    if call_id in settled:
        return
    settled.add(call_id)
    title, kind = self._observed_tool_calls.get(call_id, ("unknown", ""))
    await _write_unasked_tool_call_row(
        _unasked_tool_call_row(
            self,
            call_id=call_id,
            title=title,
            kind=kind,
            outcome="auto_approved" if status == "completed" else status,
            tool_status=status,
        )
    )


def _note_asked_tool_call(self: AcpClient, msg: JsonRpcMessage) -> None:
    """Mark the tool call a ``session/request_permission`` names as asked.

    The consumer that answers the request writes that call's SEL record, so
    ``_maybe_audit_unasked_tool_call`` skips it.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    tool_call = params.get("toolCall")
    call_id = tool_call.get("toolCallId") if isinstance(tool_call, dict) else None
    settled = getattr(self, "_sel_settled_tool_calls", None)
    if settled is not None and isinstance(call_id, str) and call_id:
        settled.add(call_id)


async def _maybe_fire_pre_tool_hooks(self: AcpClient, tool_event: "AcpEvent") -> None:
    """Fire the PreToolUse HOOK ENGINE for a tool_call, for audit-source clients.

    Worker-pool clients (the knowledge llm_pool) run their
    tools through this AcpClient without going through chat_runner or
    SubagentManager, so — until this method existed — the script-hook engine
    never fired for them. That silently dropped skill-usage telemetry (a
    PostToolUse hook matching 'Reading *SKILL.md*') for /add_context and every
    other subagent skill load. This brings those clients to hook parity with
    the main agent and SubagentManager subagents.

    Gated on ``audit_source`` (None for chat / subagent clients) so the
    chat/main client is completely unaffected — it fires its own hooks via
    chat_runner and must never double-fire. No-ops if the global hook store is
    not initialized. Best-effort + NON-FATAL: any hook-engine error is caught
    and logged at WARNING (mirroring the SEL audit handler above) and NEVER
    breaks tool dispatch — the hook fire is awaited directly, exactly as
    ``subagent.py`` awaits ``fire_tool_hooks`` (the underlying
    ``run_script_hook`` bounds each script with its own timeout).

    ``fire_tool_hooks`` fires PreToolUse ONLY (see hooks.py) — PostToolUse is
    fired separately in ``_maybe_fire_post_tool_hooks`` once the tool RESULT
    (and its output) is available.
    """
    if not self._audit_source:
        return
    hook_store = get_global_hook_store()
    if hook_store is None:
        return
    try:
        # Redact tool_input before firing user hooks (parity with Post path); addresses security-controls review.
        _redacted_input = tool_event.tool_input
        if isinstance(_redacted_input, str):
            from kiro_crew.security import redact

            _redacted_input = redact(_redacted_input)
        elif _redacted_input is not None:
            # Non-str (dict/list) inputs must ALSO be redacted, not bypassed by
            # the isinstance(str) guard. Serialize to JSON, redact the string,
            # and pass the redacted JSON string (fire_tool_hooks json.loads it,
            # so it expects a str | None — do NOT deserialize back to an object).
            _serialized = json.dumps(_redacted_input)
            from kiro_crew.security import redact

            _serialized = redact(_serialized)
            _redacted_input = _serialized
        # The structured params, when the frame carried them, are what the
        # payload's tool_input is built from (redacted value by value in
        # hooks.hook_tool_input); the redacted string above is the fallback.
        # The call's PostToolUse gets the same input.
        if tool_event.tool_call_id:
            self._observed_tool_inputs[tool_event.tool_call_id] = hook_tool_input(
                getattr(tool_event, "raw_tool_params", None), _redacted_input
            )
        await fire_tool_hooks(
            hook_store,
            # Fall back to 'unknown' when the event carries no title, matching
            # the Post path's tool_name recovery so a hook matcher sees a
            # consistent name across Pre/Post.
            tool_event.title or "unknown",
            _redacted_input,
            agent_role=self._agent or None,
            # A bot- or folder-scoped hook names its caller from this key.
            session_key=self._session_key or None,
            raw_tool_params=getattr(tool_event, "raw_tool_params", None),
        )
    except Exception:
        logger.warning("ACP-layer PreToolUse hook failed", exc_info=True)


async def _maybe_fire_post_tool_hooks(self: AcpClient, tool_result_event: "AcpEvent") -> None:
    """Fire the PostToolUse HOOK ENGINE for a tool RESULT, for audit-source clients.

    Companion to ``_maybe_fire_pre_tool_hooks``. The Pre-vs-Post split is
    forced by the hook engine: ``fire_tool_hooks`` fires PreToolUse ONLY (at
    tool_call time the tool has not run and has no output), so PostToolUse must
    fire here, on the RESULT branch. The output MUST be carried on
    ``tool_response={'output': ...}`` — the IDENTICAL shape used by chat_runner
    (main agent) and subagent.py — because the skill-usage emit.sh reads the
    SKILL.md frontmatter out of ``tool_response.output`` (and matches the
    'Reading *SKILL.md*' tool_name). Without the output payload the telemetry
    hook fires blind and captures nothing.

    Gated on ``audit_source`` and no-ops if the global hook store is
    uninitialized. Best-effort + NON-FATAL: any error is caught + logged and
    never breaks dispatch. The tool RESULT event carries no title (see
    ``_build_tool_result_event``), so the tool_name is recovered from
    ``_observed_tool_calls`` (populated on the tool_call above) with the same
    'Running: ' strip ``fire_tool_hooks`` / subagent.py apply, so Pre and Post
    agree on the tool_name a hook matcher sees. ``tool_output`` is already
    redacted at the ACP boundary by ``_build_tool_result_event``.
    """
    if not self._audit_source:
        return
    hook_store = get_global_hook_store()
    if hook_store is None:
        return
    # Fall back to "unknown" to match the Pre path (Pre/Post tool_name consistency).
    tool_name = (
        self._observed_tool_calls.get(tool_result_event.tool_call_id or "", ("unknown", ""))[0]
        or "unknown"
    )
    if tool_name.startswith("Running: "):
        tool_name = tool_name[9:]
    try:
        # Redact before firing user hooks (parity with chat_runner PostToolUse); addresses security-controls review.
        from kiro_crew.hook_output import bounded_hook_output
        from kiro_crew.security import redact

        _redacted_output = redact(tool_result_event.tool_output or "")
        # Redact the FULL output, then cut it for the hook: cutting first can split a
        # credential into a fragment the redactor does not match.
        await hook_store.fire(
            HOOK_EVENT_POST_TOOL_USE,
            tool_name=tool_name,
            tool_input=self._observed_tool_inputs.get(tool_result_event.tool_call_id or ""),
            tool_response=bounded_hook_output(_redacted_output),
            agent_role=self._agent or None,
            # The same key its PreToolUse fire names (scoped hooks).
            session_key=self._session_key or None,
        )
    except Exception:
        logger.warning("ACP-layer PostToolUse hook failed", exc_info=True)


def _emit_tool_interrupted_sel(self: AcpClient, site: str) -> None:
    """Emit a SEL audit event when kiro-cli cancels tool uses via its security filter.

    This is a security-relevant permission decision (kiro-cli denied tool execution)
    that Kiro Crew observes but does not control.  Logged so the audit trail reflects
    that tools were blocked even though the decision was made outside Kiro Crew.
    Also emits a single WARNING log line (grep-friendly for on-call) with session
    correlation — covers all three call sites so none of them fire silently.
    """
    logger.warning("kiro-cli cancelled tool use(s) [site=%s session=%s]", site, self._session_id)
    self._owed_prompt = None  # kiro-cli ended this prompt and never answers it
    try:
        # Re-imported at call time on purpose: the module-level binding is
        # captured at import time, so only this rebind resolves the CURRENT
        # ``kiro_crew.sel.sel`` and lets a substituted emitter be observed.
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=self._session_key or "",
            source="acp",
            tool_name="kiro_cli_security_filter",
            tool_kind="client_built_in",
            outcome="denied",
            metadata={"site": site, "reason": "tool_interrupted_marker"},
        )
    except Exception:
        logger.warning("SEL audit failed for tool_interrupted at %s", site, exc_info=True)


def _track_tool_call(self: AcpClient, msg: JsonRpcMessage) -> None:
    """Track tool calls in stats (used by send_message/send_message_stream)."""
    params = msg.params or {}
    update = params.get("update", {})
    if not isinstance(update, dict):
        return
    if update.get("sessionUpdate") == UPDATE_TOOL_CALL:
        title = update.get("title", "unknown")
        kind = update.get("kind", "unknown")
        self.last_prompt_stats.tool_calls.append((kind, title))
        logger.debug("ACP tool_call: %s (%s)", title, kind)


def _is_native_child_frame(client: AcpClient, params: object, update: dict) -> bool:
    """Whether a frame belongs to a native sub-agent rather than this session's
    own turn: on another session, or stamped with the Agent call it serves
    (:func:`native_child_stamp.parent_tool_use`, the reader
    ``client_native_children`` uses). Only a session that declared ``subagents``
    is sent that form."""
    declared = getattr(client, "_native_children_declared", None)
    if declared is None or not declared():
        return False
    session_id = params.get("sessionId") if isinstance(params, dict) else None
    own = getattr(client, "_session_id", "") or ""
    if isinstance(session_id, str) and session_id and own and session_id != own:
        return True
    return bool(parent_tool_use(update))


def _extract_tool_event(self: AcpClient, msg: JsonRpcMessage) -> AcpEvent | None:
    params = msg.params or {}
    update = params.get("update", {})
    if not isinstance(update, dict):
        return None
    if update.get("sessionUpdate") == UPDATE_TOOL_CALL:
        title = update.get("title", "unknown")
        _wire_title = title if isinstance(title, str) and title != "unknown" else ""
        kind = update.get("kind", "unknown")
        # First PRESENT key, not first truthy one -- an explicit empty
        # rawInput is a real argument set for the directive digest. Mirrors
        # _dispatch._build_tool_call_event.
        raw_input = next(
            (update[k] for k in ("rawInput", "input", "params") if update.get(k) is not None),
            None,
        )
        purpose = extract_tool_purpose(raw_input)
        if logger.isEnabledFor(logging.DEBUG):
            # The frame carries the tool's raw arguments, which can hold a password
            # or a signed URL the log filter's narrow patterns do not know, so the
            # line goes through the same redactor as the displayed input.
            logger.debug(
                "ACP tool_call raw: %s",
                redact_text(
                    json.dumps(
                        {k: v for k, v in update.items() if k != "sessionUpdate"},
                        default=str,
                        ensure_ascii=False,
                    )
                ),
            )
        # Build initial tool input string from raw params
        tool_call_id = update.get("toolCallId", "")
        # Start the round-trip clock here rather than at the yield: this is
        # the first moment Kiro Crew sees the call, and the same id's terminal
        # status is stamped in _extract_tool_call_update below. Both of this
        # class's message loops reach this method, so instrumenting it covers
        # them without a second call site in each.
        # One classification for the caches, the event and the metric:
        # kind + adapter-authored MCP markers, never the kind alone (see
        # _dispatch.classify_tool_call).
        identity = classify_tool_call(update)
        # What the emitted event names. The classifier's verdict, unless Copilot's
        # title recovery (below) attributes the call to a server Crew placed.
        event_tool_name = identity.tool_name
        event_mcp_server = identity.mcp_server_name
        event_tool_trusted = identity.tool_identity_trusted
        event_mcp_trusted = identity.identity_trusted
        note_tool_call_started(
            tool_call_id,
            kind=kind,
            mcp_server_name=identity.mcp_server_name,
            # getattr: a real client always carries _session_id, but this
            # extractor is also driven directly with lightweight test
            # doubles (test_acp_tool_identity), and telemetry must not be
            # the reason such a double stops working.
            scope=getattr(self, "_session_id", "") or "",
            tool_name=identity.tool_name,
        )
        input_str = ""
        if tool_call_id and raw_input:
            input_str = (
                _dumps_degraded(raw_input, indent=2)
                if isinstance(raw_input, (dict, list))
                else str(raw_input)
            )
        # For edit tools with diff content blocks, generate unified diff
        found_diff = False
        _diff_path = ""
        content_blocks = update.get("content", [])
        if isinstance(content_blocks, list):
            for cb in content_blocks:
                if isinstance(cb, dict) and cb.get("type") == "diff":
                    old = cb.get("oldText") or ""
                    new = cb.get("newText") or ""
                    path = cb.get("path", "")
                    if tool_call_id and path:
                        self._tool_call_diff_path[tool_call_id] = path
                        _diff_path = path
                    diff_str = _make_unified_diff(old, new, path)
                    if diff_str:
                        input_str = diff_str
                        found_diff = True
                    break
        _derived_redacted = False
        # Fallback when no diff content block was found: derive from the
        # edit args (strReplace pair, create/insert content). Gated on
        # the EDIT kind — "content"-shaped args exist on non-edit tools.
        if not found_diff and (
            kind == "edit"
            or (isinstance(raw_input, dict) and raw_input.get("command") == "strReplace")
        ):
            diff_str = derive_edit_diff(raw_input)
            if diff_str:
                # derive_edit_diff redacts each side before diffing, so the comparison
                # below cannot see a cut it made; the params it came from can.
                _derived_redacted = redact_text(input_str) != input_str
                input_str = diff_str
        # Redact sensitive content before caching/displaying
        input_redacted = False
        if input_str:
            from kiro_crew.security import redact

            safe_input = redact(input_str)
            input_redacted = safe_input != input_str or _derived_redacted
            input_str = safe_input
        if tool_call_id and input_str:
            self._tool_call_inputs[tool_call_id] = input_str
            self._tool_call_input_redacted[tool_call_id] = input_redacted
        # Cache the STRUCTURED raw params (path/url/command) so the later
        # request_permission event can feed the governance gate's arg-derived
        # scopes (filesystem.write / network.egress). Bounded by the same
        # clear() as _tool_call_inputs; capped to avoid unbounded growth on a
        # stream that never sends a matching permission request.
        # Truthy-gated, like _dispatch's raw_params_cache: this cache is the
        # permission event's TRUSTED params source, and an empty ``{}`` here
        # (Claude's initial frame) would be found by ``.get`` and suppress the
        # inline-frame fallback, so the refinement's sensitive path never
        # reached governance. The event's own raw_tool_params keeps the ``{}``.
        if tool_call_id and isinstance(raw_input, dict) and raw_input:
            if len(self._tool_call_params) > _MAX_CACHED_TOOL_PARAMS:
                self._tool_call_params.clear()
            self._tool_call_params[tool_call_id] = raw_input
        # Redact LLM-influenced fields before dashboard display
        if purpose:
            from kiro_crew.security import redact

            purpose = redact(purpose)
        # Prefer rawInput.description over the SDK-provided title (e.g.
        # some backends' Bash tool emits "List Kiro Crew ACP module files"
        # alongside `ls <workspace>/...`). For claude-agent-acp this rarely
        # fires here because the initial tool_call has empty rawInput —
        # the refinement path in `_extract_tool_call_refinement` is what
        # the user actually sees. Same helper is used in both places.
        # Capture the canonical shell signal from the raw kind BEFORE
        # redaction so the later permission_request event (which carries no
        # kind) can inherit it via the toolCallId cache below.
        is_shell = identity.is_shell
        if tool_call_id:
            if identity.kind_resolved:
                self._tool_call_is_shell[tool_call_id] = is_shell
            # An MCP identity is a classification too -- it says "served by a
            # server", which is not a host command. Unclassified means neither
            # the kind, the harness's own shell channel nor an MCP marker said
            # anything (classify_tool_call folds all three; a malformed codex
            # marker resolves nothing and lands here as unclassified).
            #
            # Written through the same compatibility shape as the redaction map
            # below: an instance allocated with ``__new__`` (embedders do this) has
            # no such dict, and assigning into a missing one would raise inside the
            # event builder rather than record anything.
            _unclassified = getattr(self, "_tool_call_unclassified", None)
            if _unclassified is not None:
                _unclassified[tool_call_id] = not (
                    identity.kind_resolved or bool(identity.mcp_server_name)
                )
            # Same lifecycle as is_shell: cache the trusted MCP server
            # identity so the later permission event can inherit it.
            self._tool_call_mcp_server[tool_call_id] = identity.mcp_server_name
            # Cache the trusted tool name too, so the permission event can
            # rebuild mcp__<server>__<tool> for per-tool governance.
            self._tool_call_tool_name[tool_call_id] = identity.tool_name
            # The tool's own name, for the permission event's
            # harness_tool_id on a backend with no _meta.kiro.toolId.
            # getattr for the same reason as _tool_call_unclassified.
            _harness_names = getattr(self, "_tool_call_harness_tool_name", None)
            if _harness_names is not None:
                _harness_name = stated_harness_tool_name(self.backend, update)
                # dsh forwards the provider's tool-call id verbatim, and its
                # permission frame names only that id. Two calls under one id
                # in a turn leave the name unknown, so neither is read as the
                # read tool the other one is.
                if (
                    self._tool_call_ids_repeat_in_turn
                    and _harness_names.get(tool_call_id, _harness_name) != _harness_name
                ):
                    _harness_name = ""
                _harness_names[tool_call_id] = _harness_name
            # KAS only (H13): the mark and the refusal it earns are a KAS
            # refusal mode; a first-class harness's frame is never marked.
            if (
                identity.identity_unreadable
                and self.backend in ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL
            ):
                self._tool_call_identity_unreadable[tool_call_id] = True
            # Antigravity's bounded ``_meta.mcp`` channel: the mark describes the
            # frame the identity caches above were just written from, so a later
            # frame under the same id sets or clears it with them, as the
            # handle's store does. ``_build_permission_event`` refuses on it.
            elif self.backend == ACP_BACKEND_ANTIGRAVITY:
                if identity.identity_unreadable:
                    self._tool_call_identity_unreadable[tool_call_id] = True
                else:
                    self._tool_call_identity_unreadable.pop(tool_call_id, None)
            # The agy CLI only (H13): an MCP call is its own ``call_mcp_tool``.
            if (
                self.backend == ACP_BACKEND_AGY
                and not identity.mcp_server_name
                and _recover_antigravity_cli_mcp_identity(self, tool_call_id, update)
            ):
                is_shell = False
                event_mcp_server = self._tool_call_mcp_server.get(tool_call_id, "")
                event_tool_name = self._tool_call_tool_name.get(tool_call_id, "")
                event_tool_trusted = event_mcp_trusted = bool(event_mcp_server)
            # Copilot only (H13): it names an MCP call nowhere but its title.
            if self._is_copilot and not identity.mcp_server_name and not is_shell:
                self._recover_copilot_mcp_identity(tool_call_id, update)
                # The same attribution the permission event inherits, so the
                # turn loop resolves a directive (``kirocrew-core`` +
                # ``reset_conversation``) and records its input digest; the
                # hyphenated wire title alone resolves no directive.
                recovered_server = self._tool_call_mcp_server.get(tool_call_id, "")
                if recovered_server:
                    event_mcp_server = recovered_server
                    event_tool_name = self._tool_call_tool_name.get(tool_call_id, "")
                    event_tool_trusted = event_mcp_trusted = True
        # A harness that runs calls without a permission request (codex,
        # Antigravity's reads) names them on the event that starts the call, for
        # its PostToolUse spec hooks. The other backends are named by their
        # permission request alone.
        _stated_tool_name = stated_harness_tool_name(self.backend, update)
        _event_tool_id = start_event_tool_id(
            self.backend,
            _stated_tool_name,
            tool_kind=kind if isinstance(kind, str) else "",
            mcp_server=event_mcp_server,
            mcp_tool=event_tool_name,
        )
        title = _select_tool_title(title, raw_input, kind, is_shell=is_shell) or ""
        if title:
            from kiro_crew.security import redact

            title = redact(title)
        if kind:
            from kiro_crew.security import redact

            kind = redact(kind)
        self.last_prompt_stats.tool_calls.append((kind, title))
        # Trusted identity from adapter-authored markers (NOT the
        # LLM-authored title), shared with the dispatch builder so both
        # event paths carry the same classifier verdict.
        tool_event = AcpEvent(
            kind=EVENT_TOOL_CALL,
            title=title,
            # The backend's OWN title, before select_tool_title swaps in a
            # shell call's description: the directive claim's tool resolver
            # reads this and only this (see AcpEvent.wire_title).
            wire_title=_wire_title,
            tool_kind=kind,
            tool_purpose=purpose,
            tool_input=input_str,
            tool_input_redacted=input_redacted,
            tool_call_id=tool_call_id,
            raw_tool_params=raw_input if isinstance(raw_input, dict) else None,
            tool_facts=read_tool_call_facts(update),
            is_shell=is_shell,
            # Trusted identity from the adapter-authored markers (NOT the
            # LLM-authored title). Earned only when an identity pair was
            # actually extracted from such a source: a frame with no marker
            # populates nothing and asserts no provenance.
            tool_name=event_tool_name,
            mcp_server_name=event_mcp_server,
            tool_identity_trusted=event_tool_trusted,
            mcp_identity_trusted=event_mcp_trusted,
            diff_path=_diff_path,
            harness_tool_id=_event_tool_id,
            claude_mcp_tool_name=claude_mcp_stamp(update, backend=self.backend),
            # Off the RAW kind: the argument naming the file this call reads, for the
            # row's thumbnail strip (``acp.read_path_arg``).
            read_path_arg=read_path_arg(self.backend, update.get("kind")),
        )
        # getattr: a client built without ``__init__`` keeps no window. A native
        # sub-agent's call is not in this turn's parallel batch: the parent's open
        # Agent call would hold that batch for the child's whole run.
        if not _is_native_child_frame(self, params, update):
            batch_guard.note_dispatched(getattr(self, "_batch_window", None), tool_event)
        return tool_event
    return None


def _recover_copilot_mcp_identity(self: AcpClient, tool_call_id: str, update: dict) -> None:
    """Recover a Copilot CLI MCP call's server and tool from its ``tool_call`` title.

    Copilot CLI 1.0.100 carries no ``_meta`` identity: its ``tool_call`` frame titles a
    served tool ``<server>-<tool>`` (``probe-marker``, measured in
    ``mcp-stdio-mount-live.jsonl``) and its permission frame names the bare tool
    (``marker``). Without the server, the gate judged the call by its title and never
    asked the ``mcp`` scope, so a ceiling denying ``@probe/marker`` permitted it. The
    title is matched against the names Crew itself placed on this session's array --
    the whole server universe Copilot was handed, its built-in MCP servers being off
    (``--disable-builtin-mcps``) -- and a unique match is cached as the trusted identity
    the permission event inherits, exactly as a ``_meta`` channel would fill it. A
    title two placed names could both have produced (``a`` serving ``b-c`` and ``a-b``
    serving ``c``) is recorded as ambiguous, and its permission request is refused
    (:func:`~kiro_crew.acp.client_permissions._refuse_identity_drift`): judging it as
    either server could permit what the other's rule denies. A title matching no
    placed name is not an MCP call and keeps the shared reading.
    """
    title = update.get("title")
    if update.get("kind") != "other" or not isinstance(title, str) or not title:
        return
    ambiguous = getattr(self, "_copilot_ambiguous_mcp_calls", None)
    if ambiguous is None:
        return
    try:
        elements = self._session_mcp_servers()
    except Exception:  # noqa: BLE001 - a missing array means nothing to match
        elements = []
    placed: set[str] = set()
    for element in elements:
        name = element.get("name") if isinstance(element, dict) else None
        if isinstance(name, str) and name:
            placed.add(name)
    matches = sorted(
        name for name in placed if title.startswith(f"{name}-") and len(title) > len(name) + 1
    )
    if len(matches) > 1:
        note_copilot_identity_record(ambiguous, ambiguous, tool_call_id)
        return
    ambiguous.discard(tool_call_id)
    unmatched = getattr(self, "_copilot_unmatched_titles", None)
    if not matches:
        # Kept so the permission frame can show this was a served tool after all
        # (``<anything>-<its bare name>``) whose server no placed name matched.
        if unmatched is not None and "-" in title:
            if len(title) > COPILOT_TITLE_MAX_CHARS:
                # Too long to keep whole, and a cut title could not be matched
                # against the permission frame: refused rather than judged blind.
                note_copilot_identity_record(ambiguous, ambiguous, tool_call_id)
            elif len(tool_call_id) > TOOL_CALL_CACHE_MAX_KEY_CHARS or (
                len(unmatched) >= COPILOT_IDENTITY_RECORDS_MAX and tool_call_id not in unmatched
            ):
                ambiguous.add(COPILOT_IDENTITY_OVERFLOW)
            else:
                unmatched[tool_call_id] = title
        return
    if unmatched is not None:
        unmatched.pop(tool_call_id, None)
    server = matches[0]
    self._tool_call_mcp_server[tool_call_id] = server
    self._tool_call_tool_name[tool_call_id] = title[len(server) + 1 :]
    unclassified = getattr(self, "_tool_call_unclassified", None)
    if unclassified is not None:
        unclassified[tool_call_id] = False


def _result_output_parts(update: dict[str, Any]) -> list[str]:
    """The RAW output parts of a tool-result *update*, in the order they are joined.

    Pure: it reads *update* and changes nothing, so a caller may read the joined text
    ahead of :func:`_extract_tool_call_update` (``tool_output_facts``).
    """
    output_parts: list[str] = []

    # Path 1: `content` blocks (arrive during tool execution / mid-stream)
    content = update.get("content")
    if isinstance(content, list):
        for block in content:
            text = tool_call_content_text(block)
            if text:
                output_parts.append(text)

    # Path 2: `rawOutput` (arrives with status=completed) — fallback when
    # there were no content blocks (e.g. some tools only emit rawOutput).
    # kiro-cli tool results land here in two shapes:
    #   items[].Text  — fs_read contents, shell-style text, etc.
    #   items[].Json  — structured tool output (use .stdout when present)
    if not output_parts:
        raw_output = update.get("rawOutput")
        if isinstance(raw_output, dict):
            items = raw_output.get("items", [])
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if "Text" in item and item.get("Text"):
                        output_parts.append(str(item["Text"]))
                        continue
                    j = item.get("Json")
                    if isinstance(j, dict):
                        if "stdout" in j and j.get("stdout"):
                            output_parts.append(str(j["stdout"]))
                        else:
                            output_parts.append(
                                _dumps_degraded(_without_image_data(j), default=str)
                            )
            # Path 3: an object that is not that envelope at all. Mirrors
            # ``_dispatch._build_tool_result_event`` -- ``rawOutput`` is
            # unstructured passthrough, so ``items[]`` is one producer's
            # wrapper and an unrecognised object is not evidence the tool
            # produced nothing. Returning None here is costlier than in the
            # dispatch parser: both call sites use the result to disarm the
            # stall watchdog and to fire PostToolUse hooks, so a dropped
            # event leaves the watchdog armed and the hooks unfired. Gated on
            # the ABSENCE of ``items`` so no ``items[]`` envelope changes.
            # No per-part cut here or above: parts are collected RAW and
            # the single bound is applied AFTER redaction at the end of this
            # method, because a cut taken before redaction can split a
            # credential into fragments no pattern matches. This dump and the
            # ``Json`` one above leave an image's base64 out of the Output tab
            # and any other binary payload (``_without_image_data``), as the
            # dispatch parser's do.
            if raw_output and "items" not in raw_output:
                output_parts.append(_dumps_degraded(_without_image_data(raw_output), default=str))
    return output_parts


#: The agy CLI's tool that calls an MCP tool; its ``rawInput`` names the server and
#: the tool (``ServerName``, ``ToolName``) and carries the call's own ``Arguments``.
ANTIGRAVITY_CLI_MCP_TOOL = "call_mcp_tool"


def _recover_antigravity_cli_mcp_identity(
    client: AcpClient, tool_call_id: str, update: dict
) -> bool:
    """Name an agy CLI MCP call by the server and tool it runs; True when it is one.

    agy 1.5.28 carries no ``_meta`` identity: an MCP call is its own tool
    ``call_mcp_tool`` (the frame's top-level ``name``), titled ``MCP Tool <tool>``,
    kind ``execute``, with ``rawInput`` ``{ServerName, ToolName, Arguments}``
    (``test/fixtures/acp_frames/antigravity-cli/turn-live-1.5.28-mcp.jsonl``). Read as
    shell by its kind, such a call would carry no command and be refused. The pair is
    accepted only when the server is one Crew placed on this session's array (the
    CLI's own MCP config and plugins are refused at launch, so that array is the
    whole server universe it was handed) and both halves pass the MCP-name bound;
    it is then cached as the trusted identity the permission event inherits, as a
    ``_meta`` channel would fill it, and the call is not a shell call. Any other
    ``call_mcp_tool`` frame is marked unreadable, so its permission request is
    refused rather than judged with no identity.
    """
    if update.get("name") != ANTIGRAVITY_CLI_MCP_TOOL:
        return False
    raw = update.get("rawInput")
    raw = raw if isinstance(raw, dict) else {}
    server = mcp_identity_name(raw.get("ServerName"))
    tool = mcp_identity_name(raw.get("ToolName"))
    try:
        elements = client._session_mcp_servers()
    except Exception:  # noqa: BLE001 - a missing array means nothing to match
        elements = []
    placed = {
        element.get("name")
        for element in elements
        if isinstance(element, dict) and isinstance(element.get("name"), str)
    }
    client._tool_call_is_shell[tool_call_id] = False
    unclassified = getattr(client, "_tool_call_unclassified", None)
    if unclassified is not None:
        unclassified[tool_call_id] = False
    if not (server and tool and server in placed):
        client._tool_call_mcp_server[tool_call_id] = ""
        client._tool_call_tool_name[tool_call_id] = ""
        client._tool_call_identity_unreadable[tool_call_id] = True
        return True
    client._tool_call_mcp_server[tool_call_id] = server
    client._tool_call_tool_name[tool_call_id] = tool
    client._tool_call_identity_unreadable.pop(tool_call_id, None)
    return True


def _extract_tool_call_update(self: AcpClient, msg: JsonRpcMessage) -> AcpEvent | None:
    """Extract a real-time tool result from a `tool_call_update` or a settled `tool_call`.

    kiro-cli streams tool completion via ACP `session/update` notifications
    (not just the JSONL session file). Two updates fire per tool:
      1. A `content` array carrying the tool output as text blocks — arrives
         as soon as the tool finishes, often mid-stream during the agent's
         follow-up text.
      2. A `status: completed` update with `rawOutput.items[].Json.stdout`
         for shell-style tools.
    Both carry the same `toolCallId`; we yield an EVENT_TOOL_RESULT when an
    update provides output or a terminal status. A status-only event carries
    no output. Hooking these gives the inline pill its real output the moment
    the tool finishes, instead of waiting for the kiro-cli JSONL flush at the
    next tool_call boundary or message end.

    A ``tool_call`` that :func:`settles_on_arrival` is the call's result as well
    as its start, because no update follows it.
    """
    params = msg.params or {}
    update = params.get("update", {})
    if not isinstance(update, dict):
        return None
    status = update.get("status")
    tool_status = status if isinstance(status, str) else ""
    settled_on_arrival = settles_on_arrival(update, self.backend)
    if update.get("sessionUpdate") != UPDATE_TOOL_CALL_UPDATE and not settled_on_arrival:
        return None
    tool_use_id = update.get("toolCallId", "")
    if not tool_use_id:
        return None
    if self._is_copilot and tool_status in ("completed", "failed"):
        # A finished call asks nothing more, so its identity records are released;
        # this is what keeps them bounded by the calls still in flight.
        getattr(self, "_copilot_unmatched_titles", {}).pop(tool_use_id, None)
        getattr(self, "_copilot_ambiguous_mcp_calls", set()).discard(tool_use_id)
    # A terminal status is useful even when output parsing finds no text: it
    # closes the observed round-trip without claiming a result body. A
    # non-terminal status leaves the clock running for the real completion.
    record_tool_call_finished(
        tool_use_id,
        status=tool_status,
        scope=getattr(self, "_session_id", "") or "",
        duration_known=not settled_on_arrival,
    )
    # The result may come in an update before an outputless terminal one: it is
    # learned from every update, and only a terminal status ends the call.
    if _is_native_child_frame(self, params, update):
        # A call the adapter first sent here with no stamp is a native child's from
        # the frame that names it so (``client_native_children._late_child_mark``).
        batch_guard.note_child_call(getattr(self, "_batch_window", None), tool_use_id)
    elif tool_status in TERMINAL_TOOL_STATUSES:
        batch_guard.note_settled(
            getattr(self, "_batch_window", None), tool_use_id, batch_guard.update_text(update)
        )
    else:
        batch_guard.note_printed(
            getattr(self, "_batch_window", None), tool_use_id, batch_guard.update_text(update)
        )

    output_parts = _result_output_parts(update)
    content = update.get("content")

    if not output_parts:
        if tool_status not in TERMINAL_TOOL_STATUSES:
            log_unrenderable_content(logger, tool_use_id, content)
            return None
        return AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id=tool_use_id,
            tool_final=tool_status == "completed",
            tool_status=tool_status,
            tool_facts=read_tool_call_facts(update),
        )

    final_joined = "\n".join(output_parts)
    # Redact the WHOLE join, then bound -- never the reverse. Bounding first
    # can split a credential across the cut into fragments no pattern
    # matches: with a connection URI whose "@" lands on byte 8000, the head
    # slice keeps "://user:password" and drops the "@" the prefilter needs,
    # so the password reaches the dashboard in clear text. Same ordering as
    # `_dispatch._build_tool_result_event`.
    # The whole-output facts: precomputed off the loop for a large result
    # (``tool_output_facts``), computed here otherwise.
    facts = tool_output_facts.facts_for(final_joined, update)
    _redacted = facts.redacted
    final_output = _redacted[:8000]
    return AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id=tool_use_id,
        tool_output=final_output,
        tool_output_digest=facts.digest,
        tool_output_bytes=facts.digest_bytes,
        tool_facts=read_tool_call_facts(update).with_output(
            update, final_joined, _redacted, 8000, full_bytes=facts.output_bytes
        ),
        hook_tool_output=(
            _redacted[:SPEC_HOOK_OUTPUT_CHAR_CAP] if final_output != _redacted else ""
        ),
        hook_tool_output_cut=len(_redacted) > SPEC_HOOK_OUTPUT_CHAR_CAP,
        # Same contract as `_dispatch._build_tool_result_event`: only a
        # result the redactor changed can hold a credential to trace.
        tool_output_credentials=facts.credentials,
        tool_final=tool_status == "completed",
        tool_status=tool_status,
    )


def _extract_tool_call_refinement(self: AcpClient, msg: JsonRpcMessage) -> AcpEvent | None:
    """Extract a refined title/kind/input from a `tool_call_update`.

    claude-agent-acp emits two events per tool: an initial `tool_call`
    on streaming `content_block_start` (when `chunk.input` is still empty,
    so the title falls back to the generic tool name like "Terminal" or
    "grep"), then a follow-up `tool_call_update` once `chunk.input` is
    fully streamed — that update carries the populated `rawInput` and a
    refined `title`/`kind` from the upstream `toolInfoFromToolUse`
    (e.g. `"ls <workspace>/notes"`).

    We yield an EVENT_TOOL_CALL_UPDATE so the dashboard can patch the
    existing pill / persisted message in place — see the matching handler,
    `_on_tool_call_update` in `dashboard/chat_turn/tool_rows.py`. Returns None when the
    update only carries output (handled separately by `_extract_tool_call_update`).
    """
    params = msg.params or {}
    update = params.get("update", {})
    if not isinstance(update, dict) or update.get("sessionUpdate") != "tool_call_update":
        return None
    tool_use_id = update.get("toolCallId", "")
    if not tool_use_id:
        return None
    title = update.get("title")
    kind = update.get("kind")
    raw_input = update.get("rawInput")
    # Only emit when at least one refinement field is present. Pure-output
    # updates (content/rawOutput only) are handled by the result extractor.
    if title is None and kind is None and not raw_input:
        return None
    # The refinement carries the COMPLETE params (Claude streams an empty
    # rawInput on the initial tool_call). Refresh the permission event's
    # trusted-params cache from it, as _dispatch._build_tool_refinement_event
    # does, so governance's sensitive-path scope reads the real arguments.
    if tool_use_id and isinstance(raw_input, dict) and raw_input:
        if len(self._tool_call_params) > _MAX_CACHED_TOOL_PARAMS:
            self._tool_call_params.clear()
        self._tool_call_params[tool_use_id] = raw_input
    # Build the input string the same way `_extract_tool_event` does so
    # the merged toolLog entry / message meta lines up across both events.
    input_str = ""
    if isinstance(raw_input, (dict, list)) and raw_input:
        input_str = _dumps_degraded(raw_input, indent=2)
    elif isinstance(raw_input, str):
        input_str = raw_input
    # Edit-style diff content blocks: prefer the rendered unified diff over
    # the raw input dict (mirrors `_extract_tool_event`).
    _diff_path = ""
    found_diff = False
    content_blocks = update.get("content", [])
    if isinstance(content_blocks, list):
        for cb in content_blocks:
            if isinstance(cb, dict) and cb.get("type") == "diff":
                old = cb.get("oldText") or ""
                new = cb.get("newText") or ""
                path = cb.get("path", "")
                if path:
                    self._tool_call_diff_path[tool_use_id] = path
                    _diff_path = path
                diff_str = _make_unified_diff(old, new, path)
                if diff_str:
                    input_str = diff_str
                    found_diff = True
                break
    _derived_redacted = False
    # The edit-args fallback of `_extract_tool_event`; a kind-less update of a
    # call that already shows a diff is an edit (mirrors
    # _dispatch._build_tool_refinement_event).
    if not found_diff and (
        kind == "edit"
        or is_rendered_edit_diff(self._tool_call_inputs.get(tool_use_id))
        or (isinstance(raw_input, dict) and raw_input.get("command") == "strReplace")
    ):
        diff_str = derive_edit_diff(raw_input)
        if diff_str:
            # derive_edit_diff redacts each side before diffing, so the comparison
            # below cannot see a cut it made; the params it came from can.
            _derived_redacted = redact_text(input_str) != input_str
            input_str = diff_str
    input_redacted = False
    if input_str:
        from kiro_crew.security import redact

        safe_input = redact(input_str)
        input_redacted = safe_input != input_str or _derived_redacted
        input_str = safe_input
        self._tool_call_inputs[tool_use_id] = input_str
        self._tool_call_input_redacted[tool_use_id] = input_redacted
    # Refresh the cached shell signal only when this refinement carries a
    # kind. A refinement that omits kind must NOT clobber a True cached by
    # the initial tool_call notification (kind is optional on updates).
    # Cache off the RAW kind, not the redacted kind_str. Resolved BEFORE the
    # title so the label rule sees the real classification rather than a
    # missing kind.
    _identity = classify_tool_call(update)
    # An agy CLI MCP call repeats kind ``execute`` on every update; the identity its
    # first frame established (``_recover_antigravity_cli_mcp_identity``) decides it.
    _cli_mcp_call = (
        self.backend == ACP_BACKEND_AGY and update.get("name") == ANTIGRAVITY_CLI_MCP_TOOL
    )
    if _identity.kind_resolved and not _cli_mcp_call:
        self._tool_call_is_shell[tool_use_id] = _identity.is_shell
    is_shell = self._tool_call_is_shell.get(tool_use_id, False)
    # Prefer rawInput.description over the SDK-supplied title (e.g.
    # Bash's "List Kiro Crew ACP module files" rather than `ls <workspace>/...`).
    # Same helper as `_extract_tool_event` so the rule is consistent.
    # A refinement carrying a title but no rawInput still overwrites the
    # pill, so the command has to be recoverable from the params the initial
    # tool_call cached — otherwise a backend that sends a generic title on
    # both events lands that label on a pill the first event got right.
    _title_params: object = raw_input
    if not (isinstance(raw_input, dict) and raw_input):
        _title_params = self._tool_call_params.get(tool_use_id)
    title_source = _select_tool_title(title, _title_params, kind, is_shell=is_shell)
    title_str = ""
    if title_source:
        from kiro_crew.security import redact

        title_str = redact(title_source)
    kind_str = ""
    if isinstance(kind, str) and kind:
        from kiro_crew.security import redact

        kind_str = redact(kind)
    # The refinement's rawInput is the COMPLETE params object, so it carries
    # the reserved purpose argument too. Read it here or the purpose is lost
    # whenever the initial tool_call streamed an empty rawInput — and
    # consumers that treat an empty purpose as "fall back to the raw title"
    # (the session list's running-status line) would replace a good purpose
    # with a command. Mirrors `_dispatch._build_tool_refinement_event`.
    purpose = extract_tool_purpose(raw_input)
    if purpose:
        from kiro_crew.security import redact

        purpose = redact(purpose)
    refinement = AcpEvent(
        kind=EVENT_TOOL_CALL_UPDATE,
        title=title_str,
        wire_title=title if isinstance(title, str) else "",
        tool_kind=kind_str,
        tool_purpose=purpose,
        tool_input=input_str,
        tool_input_redacted=input_redacted,
        tool_call_id=tool_use_id,
        raw_tool_params=raw_input if isinstance(raw_input, dict) else None,
        tool_facts=read_tool_call_facts(update),
        is_shell=is_shell,
        diff_path=_diff_path,
        claude_mcp_tool_name=claude_mcp_stamp(update, backend=self.backend),
    )
    # The refined input may be the first to carry the shell command, so the
    # batch window classifies the call again (``acp.batch_guard``).
    if is_shell and not _is_native_child_frame(self, params, update):
        batch_guard.note_refined(getattr(self, "_batch_window", None), refinement)
    return refinement


async def _read_new_tool_results(self: AcpClient) -> list[AcpEvent]:
    # The session file is kiro-cli's own: the read offset is seeded for it alone
    # (``client_start``), so no other harness has a file here to read.
    results: list[AcpEvent] = []
    if self._is_kiro:
        results = await asyncio.to_thread(self._read_new_tool_results_sync)
    if results:
        for event in results:
            batch_guard.note_settled(
                getattr(self, "_batch_window", None), event.tool_call_id or "", event.tool_output
            )
        self._active_tool_calls.difference_update(event.tool_call_id or "" for event in results)
        self._tool_dispatched = self._active_tool_calls.possibly_open
        self._stale_eligible = not self._active_tool_calls.possibly_open
    return results


def _read_new_tool_results_sync(self: AcpClient) -> list[AcpEvent]:
    """Read new ToolResults entries from the kiro-cli session JSONL file."""
    if not self._session_id:
        return []
    jsonl_path = kiro_sessions_dir() / f"{self._session_id}.jsonl"
    if not jsonl_path.exists():
        return []
    results: list[AcpEvent] = []
    try:
        # Read as bytes and decode each record on its own with
        # ``errors="replace"``: kiro-cli writes UTF-8, but a strict text
        # read raises on one bad byte BEFORE the offset below is saved, so
        # every later scan would fail at the same place for the rest of
        # the session. The capped reader bounds one record's memory, and
        # its offsets are byte offsets to resume from.
        with open(jsonl_path, "rb") as f:
            f.seek(self._jsonl_pos)
            for _start, end, record in bounded_raw_records_with_offsets(
                f, jsonl_path, label="JSONL tool results"
            ):
                if record is not None and not record.endswith((b"\n", b"\r")):
                    break  # partial line — retry next call
                # Saved before the line is parsed, so a line this scan
                # cannot use (an over-cap one included) costs that line
                # only, and the lines after it are still read.
                self._jsonl_pos = end
                if record is None:
                    continue
                try:
                    results.extend(self._jsonl_tool_results(record))
                except Exception:  # noqa: BLE001 - one line, not the scan
                    logger.debug("JSONL: skipped a tool-result line", exc_info=True)
    except Exception:
        logger.debug("Failed to read JSONL for tool results", exc_info=True)
    if results:
        logger.debug("JSONL: read %d tool result(s) from %s", len(results), jsonl_path.name)
    return results


def _jsonl_tool_results(line: bytes) -> list[AcpEvent]:
    """The tool results one session JSONL line carries; ``[]`` for any other line.

    Anything that is not the expected shape is skipped at its own level --
    a line that is not a JSON object, a ``data`` or ``content`` that is not
    an object or list, an item that is not an object, a result without a
    non-empty string ``toolUseId``, a ``stdout`` that is not a string.
    """
    entry = parse_json_object_line(line, errors="replace")
    if entry is None or entry.get("kind") != "ToolResults":
        return []
    data = entry.get("data")
    if not isinstance(data, dict):
        return []
    content = data.get("content")
    if not isinstance(content, list):
        return []
    results: list[AcpEvent] = []
    for c in content:
        if not isinstance(c, dict) or c.get("kind") != "toolResult":
            continue
        tr = c.get("data")
        if not isinstance(tr, dict):
            continue
        tool_use_id = tr.get("toolUseId")
        if not isinstance(tool_use_id, str) or not tool_use_id:
            continue
        tr_content = tr.get("content")
        if not isinstance(tr_content, list):
            continue
        output_parts: list[str] = []
        for rc in tr_content:
            if not isinstance(rc, dict):
                continue
            if rc.get("kind") == "json":
                d = rc.get("data", {})
                if isinstance(d, dict) and "stdout" in d:
                    out = d.get("stdout", "")
                    if isinstance(out, str) and out:
                        output_parts.append(out[:4000])
                else:
                    output_parts.append(_dumps_degraded(_without_image_data(d), indent=2)[:4000])
            elif rc.get("kind") == "text":
                output_parts.append(str(rc.get("data", ""))[:4000])
        if output_parts:
            joined = "\n".join(output_parts)
            results.append(
                AcpEvent(
                    kind=EVENT_TOOL_RESULT,
                    tool_call_id=tool_use_id,
                    tool_output=joined[:8000],
                    # A kiro-cli result read back from its session
                    # file traces credentials like a streamed one.
                    tool_output_credentials=tool_output_fingerprints(joined),
                )
            )
    return results
