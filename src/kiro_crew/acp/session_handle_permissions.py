"""Permission requests and in-band refusals.

The permission event, approve and reject, the zero-tool deny and its session-start
notice, the spec-disabled deny and tripwire, the reused call id refusal, the
unidentifiable, unreadable and unretained MCP identity refusals, a host's own per-session refusals (a permission
request its identity channel cannot vouch for, a session that left its required
permission state), the reject audit, and session permission routing.

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_audit_tasks``, ``_cancel_doubt``, ``_host_refusals_dropped``,
``_permission_gate_events``, ``_permission_options``, ``_permission_state_issue``.

Instance fields read: ``_bound_cwd``, ``_config_options``, ``_runtime``,
``_session_id``, ``_session_key``,
``_tool_call_cache_overflow``, ``_tool_call_diff_path``,
``_tool_call_harness_tool_name``, ``_tool_call_input_redacted``, ``_tool_call_inputs``,
``_tool_call_is_shell``, ``_tool_call_mcp_server``, ``_tool_call_raw_params``,
``_tool_call_tool_name``, ``kas_spec_denies``, ``mirror_used``, ``spec_denied_tools``,
``spec_zero_tools``, ``undelivered_host_refusals``, ``kas_bundle_engine_version``.

The session agent's limits and grants a KAS request carries are read off the handle
by the stamping functions (``stamp_session_agent_rules`` and the helpers it shares
with ``_build_permission_event``), so a call another session asked is stamped by the
same code.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew import acp_tool_gate, mediated_request_capability, permission_floor
from kiro_crew import sel as sel_module
from kiro_crew.acp import batch_guard, kas_folder_round
from kiro_crew.acp._dispatch import (
    REFUSAL_REUSED_CALL_ID,
    TOOL_CALL_CACHE_MAX_ENTRIES,
    TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS,
    asks_allow_always,
    build_permission_event,
    identified_mcp_call,
    is_mcp_tool_approval,
    log_reused_call_id,
    offered_allow_id,
    redact_text,
    scope_overflowed,
    scoped_tool_cache_key,
)
from kiro_crew.acp.client import AcpError, AcpToolGateUnroutable, _loggable_request_id
from kiro_crew.acp.client_permissions import (
    _is_child_permission_frame,
    answered_once,
    bridged_among,
    once_for_always,
)
from kiro_crew.acp.codex_child_reads import rebuild_as_unknown_command
from kiro_crew.acp.kas_engine_features import engine_shell_loads_no_profile
from kiro_crew.acp.kas_spec_denies import with_kas_verdict
from kiro_crew.acp.session_handle_native_children import kas_asking_subagent
from kiro_crew.acp.session_handle_runtime_contract import host_checks_sessions
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    OPTION_ALLOW_ALWAYS,
    OPTION_ALLOW_ONCE,
    OUTCOME_CANCELLED,
    OUTCOME_SELECTED,
    AcpEvent,
    JsonRpcMessage,
    rejection_reason_meta,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
    ACP_BACKENDS_SHARED_RUNTIME_CHILD_CALLS_MARKED,
    permission_value_for,
)
from kiro_crew.constants import (
    DENY_CAUSE_POLICY,
    DENY_CAUSE_PROVENANCE_UNRETAINED,
    DENY_CAUSE_REUSED_CALL_ID,
    DENY_CAUSE_SURFACE_POLICY,
    DENY_CAUSE_UNREADABLE_IDENTITY,
)
from kiro_crew.deny_notice import (
    DENY_CAUSE_NO_ALLOW_OFFERED,
    host_reject_kwargs,
    unreadable_identity_clause,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.metrics.events import CHILD_PERMISSION_DENIED, emit_counter
from kiro_crew.platform.guest_paths import runs_in_session_shell
from kiro_crew.platform.spec_denied_grant import SpecDeniedGrant, as_spec_denied_grant
from kiro_crew.security.deny_waiver import child_calls_marked
from kiro_crew.session_environment import WORKSPACE_SERVER_NAME
from kiro_crew.trust_patterns import GrantDeadline, GrantEnded, grant_deadline_guard

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.session_handle")


# ── Tool Approval ──


async def approve_tool(
    self: AcpSessionHandle,
    request_id: str | int,
    option_id: str | None = None,
    *,
    deadline: GrantDeadline | None = None,
    withdraw_if: Callable[[], bool] | None = None,
    deny_waivers: frozenset[str] = frozenset(),
) -> bool:
    """Approve a pending permission request.

    ``option_id`` overrides the auto-resolved id when provided. Otherwise the
    optionIds the agent advertised (recorded by build_permission_event) are
    consulted — picking the "always" variant when the caller asked for the
    "allow_always" id, else the "once" variant. Falls back to the kiro
    literals when nothing was recorded. This keeps kiro-cli
    ("allow_once"/"allow_always") and claude-agent-acp ("allow"/"allow_always")
    working without the caller knowing the backend.

    Every approval first passes the security floor
    (:mod:`kiro_crew.permission_floor`): a request the deny floor or the
    sensitive-path checks refuse is REJECTED here, whichever consumer asked
    to approve it and whether or not that consumer consulted the gate.

    ``deadline`` is set only by an approval a timed grant backs. It is
    checked under the write lock, right before the answer is written: if it
    has passed, nothing is written, the request stays pending as it was, and
    :class:`~kiro_crew.trust_patterns.GrantEnded` tells the caller to ask
    the person instead. Without it the approval is sent as before.

    *withdraw_if* is read after the floor's thread hop and under the write
    lock right before the answer is written; once it holds, nothing is
    written, the request's records are put back, and
    :class:`~kiro_crew.permission_floor.ApprovalWithdrawn` is raised. Under
    the lock it is read ahead of the runtime's liveness check, which
    ``deadline`` follows.

    ``deny_waivers`` reach the floor's gate unchanged, as on
    ``AcpClient.approve_tool``.
    """
    gate_event = self._permission_gate_events.pop(request_id, None)
    # Answered: the call's silence timer runs again from here (a withdrawn or
    # ended grant puts the request back, and it is pending again).
    self.note_ask_answered(getattr(gate_event, "tool_call_id", "") or "")
    # Taken first, before any await: it records the session's cancellation
    # generation, so a turn Stop at any point after this leaves no grant behind.
    capability = mediated_request_capability.ApprovalMint(self._session_key or "", gate_event, self)
    # No recorded event means no request this transport built, so there is
    # nothing the floor could judge: refuse rather than approve unjudged.
    if gate_event is None:
        reason: str | None = permission_floor.REASON_NO_EVENT
    else:
        if deny_waivers:
            reason = await asyncio.to_thread(
                permission_floor.refusal_for, gate_event, deny_waivers=deny_waivers
            )
        else:
            reason = await asyncio.to_thread(permission_floor.refusal_for, gate_event)
        if reason is None:
            # The opt-in batch write guard, as in ``AcpClient.approve_tool``.
            guard_reason = await batch_guard.screen_approval(self, gate_event)
            if guard_reason is not None:
                return await batch_guard.reject(
                    self, gate_event, request_id, guard_reason, session_key=self._session_key or ""
                )
    if reason is not None:
        # Same as ``AcpClient.approve_tool``: drop any earlier grant for this call
        # id now, since ``reject_tool`` below finds the gate event already popped.
        mediated_request_capability.invalidate_for_gate_event(self._session_key or "", gate_event)
        logger.warning(
            "approve_tool: security floor rejected req=%s: %s",
            _loggable_request_id(request_id),
            permission_floor.loggable_reason(reason),
        )
        await asyncio.to_thread(
            permission_floor.audit_refusal,
            gate_event,
            reason,
            request_id=request_id,
            session_key=self._session_key or "",
        )
        # Redacted and clipped: the reason can quote the agent's own path or command,
        # and a consumer that never takes it leaves it held for the transport's life.
        batch_guard.keep_refusal(
            self,
            request_id,
            permission_floor.loggable_reason(reason),
            store=batch_guard.FLOOR_REFUSALS,
        )
        if gate_event is None:
            await self.reject_tool(request_id)
        else:
            cause = getattr(reason, "cause", DENY_CAUSE_POLICY)
            await self._reject_with_host_notice(gate_event, reason, cause=cause)
        return False
    if withdraw_if is not None and withdraw_if():
        # The floor's thread hop is an await: read again before anything else
        # is taken from the request's records.
        self._restore_withdrawn(request_id, gate_event, None)
        raise permission_floor.ApprovalWithdrawn
    resolved_id = option_id
    recorded = self._permission_options.pop(request_id, None)
    if deadline is None:
        # Answered, so the turn is not waiting on a human. Also closes the
        # human-wait segment of the park so an observer does not attribute the
        # person's thinking time to the consumer (see _end_human_wait).
        self._end_human_wait()
    # By the kind the frame offered an explicit id as, before its spelling.
    wants_always = asks_allow_always(option_id, gate_event, always=False)
    if recorded:
        if resolved_id is None:
            resolved_id = recorded.get("once") or recorded.get("always")
        elif resolved_id in (OPTION_ALLOW_ALWAYS, OPTION_ALLOW_ONCE):
            once = recorded.get("once")
            resolved_id = (
                (recorded.get("always") or once) if wants_always else once
            ) or resolved_id
    if resolved_id is None:
        resolved_id = OPTION_ALLOW_ONCE
    # An allow-always would stop the harness asking about this Connection tool, and
    # the gateway proxy refuses every call no approval was minted for; a harness
    # ``answered_once`` names would stop asking about every call it covers. Crew
    # keeps its own approval memory; the harness is answered once.
    once_only = capability.once_only or answered_once(self._runtime.acp_backend)
    if once_only:
        resolved_id = once_for_always(resolved_id, recorded or {})
    # A canonical literal no recorded id replaced is answered with the offered id of its kind.
    offered_id = offered_allow_id(resolved_id, gate_event, always=wants_always and not once_only)
    if offered_id is None:
        logger.warning(
            "approve_tool: req=%s offers no allow of the kind asked for; refusing",
            _loggable_request_id(request_id),
        )
        batch_guard.keep_refusal(
            self,
            request_id,
            permission_floor.REASON_NO_ALLOW_OFFERED,
            store=batch_guard.FLOOR_REFUSALS,
        )
        # Put back what was taken, so the reject answers with the offered reject id.
        self._restore_withdrawn(request_id, gate_event, recorded)
        await self.reject_tool(
            request_id, **host_reject_kwargs(gate_event, "", cause=DENY_CAUSE_NO_ALLOW_OFFERED)
        )
        return False
    resolved_id = offered_id
    # The wait for the write lock is the last await before the answer goes
    # out, so the runtime reads the withdrawal again under that lock, ahead
    # of its own liveness check, and the grant's deadline after it: a runtime
    # that died during the wait reports the death, not an ended grant.
    recheck: dict[str, Callable[[], None]] = {}
    if withdraw_if is not None:
        recheck["withdrawal_check"] = lambda: permission_floor.raise_if_withdrawn(withdraw_if)
    # Same mediated-secret capability mint as ``AcpClient.approve_tool``: minted
    # last under the write lock (after the withdrawal, the runtime's liveness
    # check and the grant deadline), revoked unless the answer actually went out.
    grant_check = grant_deadline_guard(deadline, request_id) if deadline is not None else None

    def before_write() -> None:
        if grant_check is not None:
            grant_check()
        capability.mint()

    # An approval with nothing to check under the lock is sent as before.
    if grant_check is not None or capability.applies:
        recheck["before_write"] = before_write
    sent = False
    # Before the write: KAS asks a shell call's folder round only once it reads this.
    kas_folder_round.note_approved_shell_call(self, gate_event)
    try:
        await self._runtime.send_response(
            request_id,
            {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": resolved_id}},
            **recheck,
        )
        sent = True
        if host_checks_sessions(self._runtime) and gate_event is not None:
            # A host that holds a call to completing only with Crew's yes records
            # the yes once it is written; every other answer leaves the call unapproved.
            self._runtime._harness.note_permission_approved(
                self._runtime._session_harness_states.get(self._session_id),
                gate_event.tool_call_id or "",
            )
    except GrantEnded:
        # Nothing was written: put the request back exactly as it was.
        if gate_event is not None:
            self._permission_gate_events[request_id] = gate_event
        if recorded is not None:
            self._permission_options[request_id] = recorded
        raise
    except permission_floor.ApprovalWithdrawn:
        self._restore_withdrawn(request_id, gate_event, recorded)
        raise
    finally:
        capability.settle(sent=sent)
        if not sent:
            kas_folder_round.forget_approved_shell_call(self, gate_event)
    if deadline is not None:
        # Answered only now: until the write the request was still pending.
        self._end_human_wait()
    return True


def _restore_withdrawn(
    self: AcpSessionHandle,
    request_id: str | int,
    gate_event: AcpEvent | None,
    recorded: dict[str, str] | None,
) -> None:
    """Put back what a withdrawn approval took, so the request is pending as before."""
    if gate_event is not None:
        self._permission_gate_events[request_id] = gate_event
    if recorded is not None:
        self._permission_options[request_id] = recorded


async def reject_tool(self: AcpSessionHandle, request_id: str | int, reason: str = "") -> None:
    """Reject a pending permission request.

    *reason* is what the person typed with the rejection. On KAS it rides the
    one-time Deny as ``_meta.kiro.rejectionReason``, which KAS hands the model;
    every other backend, and an answer with no deny option, sends none.

    Prefers a clean ``selected`` reject using the reject optionId the agent
    advertised (claude-agent-acp offers ``reject`` → behavior:"deny",
    surfacing a clear "permission denied" rather than the cryptic "Tool use
    aborted" the adapter throws on a ``cancelled`` outcome). Falls back to
    ``cancelled`` when no deny-shaped option was advertised — NOT a per-tool
    signal: kiro-cli maps it to cancelling the TURN, auto-denying every
    later tool call in it without prompting.
    """
    recorded = self._permission_options.pop(request_id, None)
    gate_event = self._permission_gate_events.pop(request_id, None)
    # Answered, so the call's silence timer runs again from here.
    self.note_ask_answered(getattr(gate_event, "tool_call_id", "") or "")
    # A deny (or cancel) invalidates any mediated-secret grant minted for this
    # call id (see ``AcpClient.reject_tool``).
    mediated_request_capability.invalidate_for_gate_event(self._session_key or "", gate_event)
    # Answered (see approve_tool) — a rejection ends the human wait too.
    self._end_human_wait()
    self._note_steering_denial()
    self._cancel_doubt = True  # codex and kiro-cli can end the turn on a refusal
    reject_id = recorded.get("reject") if recorded else None
    if reject_id:
        response: dict[str, Any] = {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": reject_id}}
        reason_meta = (
            rejection_reason_meta(reason)
            if reason and self._runtime.acp_backend == ACP_BACKEND_KAS
            else None
        )
        if reason_meta is not None:
            response["_meta"] = reason_meta
        await self._runtime.send_response(request_id, response)
    else:
        # Same last-resort warning as AcpClient.reject_tool — this is the
        # second of the two ``cancelled`` fallback sites, and the cascade
        # it can trigger is otherwise silent.
        logger.warning(
            "reject_tool: no deny option advertised for req=%s; answering "
            "'cancelled', which the backend may treat as cancelling the "
            "remainder of the turn's tool calls",
            _loggable_request_id(request_id),
        )
        await self._runtime.send_response(
            request_id,
            {"outcome": {"outcome": OUTCOME_CANCELLED}},
        )


#: The session-start notice for a zero-tool spec, per backend whose ban this driver can
#: enforce only in part. codex-acp 2.3.0 asks ``session/request_permission`` before a
#: command, a file change or an MCP call that needs approval, and ``_deny_zero_tools``
#: refuses each one. It does not ask before a passive read, a hosted web search or a
#: command that its sandbox allows, so those calls run. codex also starts the MCP servers in the
#: operator's own ``config.toml`` whatever Crew mounts, and runs a tool of theirs that
#: it approves itself (``readOnlyHint``, ``default_tools_approval_mode``, a trusted
#: entry) without asking. That residual is why codex is not
#: in ``ACP_BACKENDS_HONOR_ZERO_TOOL_BAN``. A backend not named here gets the refusal
#: and no notice.
PARTIAL_ZERO_TOOL_BAN_NOTICES: dict[str, str] = {
    ACP_BACKEND_CODEX: (
        'ℹ️ This agent declares "tools": []. Crew cannot remove the built-in tools of '
        "Codex, so Crew refuses every tool call that Codex asks permission for. Codex "
        "can still read files, search the web, run commands that its sandbox allows, and "
        "call MCP tools from your Codex config.toml that it approves itself, without "
        "asking."
    ),
}


def zero_tool_ban_notice(self: AcpSessionHandle) -> str:
    """The session-start notice that this session's ``"tools": []`` ban is partial, else ``""``.

    Read once by the dashboard on a new session (``_notice_steer_upgrade``). Empty
    for a spec that declares tools and for a backend not in
    :data:`PARTIAL_ZERO_TOOL_BAN_NOTICES`.
    """
    if not self.spec_zero_tools:
        return ""
    return PARTIAL_ZERO_TOOL_BAN_NOTICES.get(self._runtime.acp_backend, "")


async def _deny_zero_tools(self: AcpSessionHandle, event: AcpEvent) -> bool:
    """Refuse EVERY permission request when the agent spec declares ``"tools": []``.

    The counterpart of ``AcpClient._deny_zero_tools`` on this driver. A mirrored host
    here (codex) turns ``tools`` into an MCP allowlist only, and has no wire channel
    that removes its own shell and file tools. So the ban is honoured at the
    permission request. A command, a file change, an MCP call and a native child's
    request routed to this handle are all answered with the adapter's reject option,
    in the dispatch loop before the event is yielded. No hook, trust grant or
    auto-approve sees the request, so none of them can approve it.

    Runs before :meth:`_deny_spec_disabled_tool`: a zero-tool spec allows nothing,
    so it has no per-tool deny set for that check to read.

    The ban is partial, because a call that the adapter runs without asking never
    reaches this (see :data:`PARTIAL_ZERO_TOOL_BAN_NOTICES`). Returns True when the
    request was refused (audited, then rejected on the wire), False when the spec
    declares tools and the caller decides.
    """
    if not self.spec_zero_tools:
        return False
    # An MCP approval names no tool of its own; its trusted identity does.
    identity = identified_mcp_call(event)
    name = (
        f"mcp__{identity[0]}__{identity[1]}"
        if identity is not None
        else event.wire_title or event.title or "unknown"
    )
    logger.warning(
        'session permission: refusing %r -- the agent spec declares "tools": [] and '
        "this backend has no channel that removes its own tools, so the ban is "
        "enforced at the permission request [session=%s]",
        redact_text(str(name)[:4096])[:120],
        self._session_id,
    )
    self._audit_handle_reject(
        event.request_id,
        name,
        "spec_zero_tools",
        sub_session_id=event.sub_session_id or "",
    )
    await self._reject_with_host_notice(
        event,
        'the agent spec declares "tools": [], so no tool can run in this session',
        cause=DENY_CAUSE_SURFACE_POLICY,
    )
    return True


async def _deny_spec_disabled_tool(self: AcpSessionHandle, event: AcpEvent) -> bool:
    """Refuse a call the agent spec switched off. True when it was refused.

    The mirrored counterpart of ``AcpClient._deny_spec_disabled_tool``, and the
    identity read is the SAME function on both drivers
    (:func:`~kiro_crew.acp._dispatch.identified_mcp_call`) rather than a second
    copy of it -- a driver that read identity its own way would be a restriction
    that holds on one transport and not the other.

    Both drivers refuse on the same grounds: the pair is in this session's deny
    set, proved from a channel the model cannot reach (the preceding
    ``tool_call`` frame's own ``server``/``tool``, or the ``_meta`` identity the
    harness published). A False means "not refused BY THIS", nothing more -- an
    unidentifiable call is left to the consumer's own gate, exactly as it is on
    the client's event-yielding path.

    Refused HERE rather than after the yield, because a switched-off tool is not
    a decision to offer anyone: a consumer that auto-approves on hooks or trust
    would answer it without a human, and a human offered the choice is being
    asked to re-decide something the spec already settled.

    The audit is recorded first and runs off the loop, so it can neither delay
    the refusal nor be lost when the (bounded) reject write fails.
    """
    if not self.spec_denied_tools:
        return False
    identity = identified_mcp_call(event)
    if identity is None or identity not in self.spec_denied_tools:
        return False
    server, tool = identity
    logger.warning(
        "session MCP: refusing %r on %r -- the agent spec switches it off and this "
        "transport has no wire channel for that restriction, so it is honoured at "
        "the permission request [session=%s]",
        tool,
        server,
        self._session_id,
    )
    self._audit_handle_reject(
        event.request_id,
        f"mcp__{server}__{tool}",
        "spec_disabled_tool",
        sub_session_id=event.sub_session_id or "",
    )
    await self._reject_with_host_notice(
        event,
        "the agent spec switches this tool off in this session",
        cause=DENY_CAUSE_SURFACE_POLICY,
    )
    return True


def _tripwire_spec_disabled_tool(
    self: AcpSessionHandle, result: AcpEvent, msg: JsonRpcMessage
) -> None:
    """Make a switched-off tool that RAN loud, whatever let it run.

    The two refusals above fire on a permission REQUEST, and whether codex sends
    one for a given call is the adapter's behaviour -- read from its source, not
    measured here. This is the in-band check that does not depend on it: the
    result frame for a completed call carries the same ``toolCallId`` the
    ``tool_call`` frame cached its ``rawInput = {server, tool}`` under, so a
    completed call whose pair is in the deny set is detectable from Crew's own
    side of the wire -- read under the SAME origin-scoped key the ``tool_call``
    frame wrote it under, because a bare id would miss on every session and read as
    "this call carries no identity", which is the silent direction.

    A TRIPWIRE, not enforcement -- the call has already run -- so it logs at
    WARNING and audits as a security-relevant observation. That turns an adapter
    release which stopped prompting from a silent drift into a red line in the
    log and the SEL. Cheap (two dict lookups) and a no-op with an empty deny set,
    which is every host that needs no projection.

    The same authoring as ``AcpClient._tripwire_spec_disabled_tool``, because the
    deny set has three readers on that driver and a transport carrying only two
    of them is a restriction whose failure is invisible on one side.
    """
    if not self.spec_denied_tools or not result.tool_final:
        return
    scope = str((msg.params or {}).get("sessionId") or self._session_id)
    params = self._tool_call_raw_params.get(scoped_tool_cache_key(scope, result.tool_call_id or ""))
    if not isinstance(params, dict):
        return
    server, tool = params.get("server"), params.get("tool")
    if not (isinstance(server, str) and isinstance(tool, str)):
        return
    if (server, tool) not in self.spec_denied_tools:
        return
    logger.warning(
        "session MCP: a call to %r on %r COMPLETED although the agent spec switches it "
        "off; the backend ran it without asking permission, so the per-call refusal "
        "never saw it -- check the adapter's approval behaviour [session=%s]",
        tool,
        server,
        self._session_id,
    )
    self._audit_handle_reject(
        None,
        f"mcp__{server}__{tool}",
        "spec_disabled_tool_completed",
        outcome="ran_despite_spec_disable",
    )


async def _refuse_unidentifiable_mcp_approval(
    self: AcpSessionHandle, msg: JsonRpcMessage, event: AcpEvent
) -> bool:
    """Refuse an MCP approval this session cannot check against its deny set.

    ``AcpClient`` carries this refusal on ``_handle_permission`` alone, because
    that is its site with no human. This handle has no second site: the event it
    yields is what a consumer reads, and a consumer auto-approves by hook glob,
    by ``auto_approve_tools`` pattern and in trust mode. So "unidentified" cannot
    fall toward asking here either -- on a session whose spec switched tools off,
    an MCP tool approval whose call cannot be identified is REFUSED.

    Reachable rather than theoretical: codex marks its STANDALONE approval with
    ``_meta.is_mcp_tool_approval`` too, and a standalone one has no preceding
    ``tool_call`` frame, so nothing cached its ``(server, tool)``. Left to the
    consumer, that is a switched-off tool running on an auto-approve.

    Narrow by construction. It fires only on a session that HAS a deny set, which
    is a mirrored host whose agent spec switched something off; every other
    session reads one falsy attribute and returns. The tool name is the one thing
    this record cannot say, so it is audited as ``mcp__unidentified``.
    """
    if not self.spec_denied_tools:
        return False
    if not is_mcp_tool_approval(msg, event) or identified_mcp_call(event) is not None:
        return False
    logger.warning(
        "session MCP: refusing an MCP tool approval this session cannot identify -- "
        "the agent spec switches tools off here and an unidentified call cannot be "
        "checked against that, while a consumer may auto-approve it [session=%s]",
        self._session_id,
    )
    self._audit_handle_reject(
        event.request_id,
        "mcp__unidentified",
        "spec_disabled_tool_unidentified_call",
        sub_session_id=event.sub_session_id or "",
    )
    await self._reject_with_host_notice(
        event,
        "the agent spec switches tools off here, and this MCP call cannot be identified "
        "to check it against them",
        cause=DENY_CAUSE_UNREADABLE_IDENTITY,
    )
    return True


async def _refuse_unreadable_mcp_identity(self: AcpSessionHandle, event: AcpEvent) -> bool:
    """Refuse a permission request whose MCP identity was PRESENT but unreadable.

    The frames named a server or tool Crew cannot read: a name the MCP-name
    bound refused (longer than Crew's own tool surface admits, or not a
    string), a permission identity naming a server its tool_call did not, or
    one of the other checks ``AcpEvent.mcp_identity_unreadable_reason`` names.
    That is not a call that names no tool: it is a call whose exact per-tool
    deny cannot be checked, and left to a consumer it is judged under an EMPTY
    identity, where a ``@server/tool`` rule does not bind and the title-keyed
    grant loop may approve it. So it is refused here, before any consumer sees
    it, on every harness alike (a fact about the frame, not about a backend).
    A frame that names nothing is untouched.

    The warning and the audit (``mcp_identity_unreadable:<reason>``) name the
    check that fired. No consumer sees this request, so the host notice is
    steered here, before the reject: the reject alone reaches the model as the
    backend's generic user denial.
    """
    if not event.mcp_identity_unreadable:
        return False
    reason = event.mcp_identity_unreadable_reason
    clause = unreadable_identity_clause(reason)
    logger.warning(
        "session MCP: refusing a permission request whose MCP identity is unreadable -- "
        "%s, so the per-tool rules it is under cannot be checked and a consumer would "
        "judge it under no identity [session=%s]",
        clause,
        self._session_id,
    )
    self._audit_handle_reject(
        event.request_id,
        "mcp__unreadable",
        f"mcp_identity_unreadable:{reason}" if reason else "mcp_identity_unreadable",
        sub_session_id=event.sub_session_id or "",
    )
    await self._reject_with_host_notice(event, clause, cause=DENY_CAUSE_UNREADABLE_IDENTITY)
    return True


async def _reject_with_host_notice(
    self: AcpSessionHandle, event: AcpEvent, reason: str, *, cause: str
) -> None:
    """Steer the host notice for a refusal this handle makes itself, then reject.

    No consumer sees such a request, so no surface steers for it, and the
    reject alone reaches the model as the backend's generic user denial. The
    notice goes first, while the request is still unanswered, through the
    headless funnel's ``_steer_host_deny``, which also answers the request if
    the steer is cancelled.
    """
    # circular import: llm_helpers_parts.tool_approval imports kiro_crew.acp as it loads.
    from kiro_crew.llm_helpers_parts.tool_approval import _steer_host_deny

    reject_kwargs = host_reject_kwargs(event, reason, cause=cause)
    delivered = await _steer_host_deny(
        self, event, reason, cause=cause, reason_sent=bool(reject_kwargs)
    )
    if not delivered and not event.sub_session_id:
        # No steer reached the turn (codex has none), and the reject reads to the
        # model as a user's. The consumer, which never saw the request, reads this
        # at the turn's end and owes the reason to the model and the person. Held
        # to the floor store's bounds: the kept-refusal count, a redacted and
        # clipped reason.
        # The last slot is the overflow count, said once however many are dropped.
        refusals = self.undelivered_host_refusals
        cap = batch_guard.MAX_KEPT_REFUSALS
        if len(refusals) < cap - 1:
            refusals.append(
                (str(event.title or "")[:4096], permission_floor.loggable_reason(reason), cause)
            )
        else:
            self._host_refusals_dropped += 1
            summary = (
                "further tool calls",
                f"{self._host_refusals_dropped} more refused calls in this turn are not listed",
                cause,
            )
            if len(refusals) < cap:
                refusals.append(summary)
            else:
                refusals[-1] = summary
    await self.reject_tool(event.request_id, **reject_kwargs)


async def _refuse_reused_call_id(self: AcpSessionHandle, event: AcpEvent) -> bool:
    """Refuse a request whose arguments contradict the cached ones for its id.

    The mirrored counterpart of ``AcpClient._refuse_reused_call_id``: the id is the
    model's, so neither the cached call nor the request's own arguments can be shown
    to be what the harness will run (``AcpEvent.tool_call_id_reused``). Run before
    every other refusal, so no consumer, card or rule sees the request; the
    ``reused_call_id`` host notice is steered before the reject.
    """
    if not event.tool_call_id_reused:
        return False
    log_reused_call_id(logger, event, self._session_id)
    self._audit_handle_reject(
        event.request_id,
        event.title or "",
        REFUSAL_REUSED_CALL_ID,
        sub_session_id=event.sub_session_id or "",
    )
    await self._reject_with_host_notice(
        event,
        "the call id was already used by an earlier call with different arguments",
        cause=DENY_CAUSE_REUSED_CALL_ID,
    )
    return True


async def _refuse_unretained_provenance(
    self: AcpSessionHandle, msg: JsonRpcMessage, event: AcpEvent
) -> bool:
    """Refuse a permission request for a tool call whose provenance the
    per-turn caches never retained.

    ``_dispatch.admit_tool_call_cache_entry`` refuses a tool_call frame past
    the shared count bound or over the payload bound and records the emitting
    scope in ``_tool_call_cache_overflow``. The permission request for that
    call then misses every cache: no trusted params, no shell classification,
    no identity, no kind. Left to a consumer, that request is judged by its
    title alone -- and under AUTO_APPROVE the title tier and the permission
    floor are the only tiers left, so a mounted KAS ``delete_file`` of a
    write-protected config flooded past the cap would stop being refused by
    the write-plane target gate. So a request that carries NO retained
    provenance from a scope that overflowed this turn is REFUSED here, before
    any consumer sees it; the bound narrows what is provable, never what is
    permitted. A request whose id WAS retained (any cache hit) is untouched,
    as is every request from a scope the bound never refused. The refusal
    steers the ``provenance_unretained`` host notice before its reject.
    """
    _params = msg.params if isinstance(msg.params, dict) else {}
    scope = str(_params.get("sessionId") or self._session_id)
    if not scope_overflowed(self._tool_call_cache_overflow, scope):
        return False
    if event.raw_params_trusted or event.shell_classified or event.mcp_identity_trusted:
        return False
    # The bounds are named here as well as at the admission site, so the
    # operator reading the refusal alone knows which limit a call can meet:
    # more than the count of distinct calls in flight, or one call whose
    # rendered input exceeds the payload bound (a write that large is
    # refused for its size, not its target).
    logger.warning(
        "refusing a permission request whose tool call the per-turn provenance caches did "
        "not retain (cache bound reached this turn: more than %d distinct calls in flight, "
        "or a call whose input exceeds %d chars): kind, identity and target are unknown, "
        "so it cannot be judged [session=%s]",
        TOOL_CALL_CACHE_MAX_ENTRIES,
        TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS,
        self._session_id,
    )
    self._audit_handle_reject(
        event.request_id,
        event.title or "",
        "provenance_cache_overflow",
        sub_session_id=event.sub_session_id or "",
    )
    await self._reject_with_host_notice(
        event,
        f"the gateway tracks at most {TOOL_CALL_CACHE_MAX_ENTRIES} calls in flight and "
        f"inputs of at most {TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS} characters",
        cause=DENY_CAUSE_PROVENANCE_UNRETAINED,
    )
    return True


def _audit_handle_reject(
    self: AcpSessionHandle,
    request_id: str | int | None,
    title: str,
    error: str,
    sub_session_id: str = "",
    outcome: str = "denied",
) -> None:
    """SEL-audit a permission decision this handle made ITSELF.

    ``outcome`` is a parameter because one caller is not a rejection:
    :meth:`_tripwire_spec_disabled_tool` records that a switched-off call RAN, and
    writing that down as ``denied`` would put a false record in the SEL -- the one
    place an operator goes to find out what happened. Every other caller takes the
    default.

    The fail-close fidelity gate and the pre-turn drain answer requests
    that never reach a consumer, so no consumer-side audit fires — every
    permission decision must still leave a SEL record (repo convention;
    the runtime's unregistered-session auto-reject does the same).
    Off-loop (``asyncio.to_thread``) and BEFORE the reject goes on the
    wire: sel() may do blocking filesystem work on first use, so the audit
    never delays the answer, and the reject is a bounded write that can
    fail -- the decision must leave its SEL record whether or not the wire
    accepted it (the same audit-first ordering chat_runner's deny paths
    keep). Title is backend/LLM-authored: bounded then redacted before it
    is stored.
    """
    safe_title = redact_text(str(title)[:4096])[:120] if title else "<unknown>"
    rid = request_id if isinstance(request_id, (str, int, float)) else ""
    # Hang-resilience series: handle-owned denials (fail-close fidelity
    # gate, pre-turn drain). CHILD-origin only — the pre-turn drain also
    # answers abandoned PARENT-turn requests (sub_session_id empty), and
    # counting those would corrupt the child-denial series.
    if sub_session_id:
        emit_counter(
            CHILD_PERMISSION_DENIED,
            {"surface": "session_handle", "reason": error},
        )

    def _audit() -> None:
        try:
            from kiro_crew.sel import sel

            sel().log_tool_invocation(
                # Child rejections carry the CHILD's id in the key —
                # attributing them only to the parent would erase the
                # traceability the audit exists to provide.
                session_key=(
                    f"acp:{self._session_id}:{sub_session_id}"
                    if sub_session_id
                    else f"acp:{self._session_id}"
                ),
                agent="kirocrew",
                source="acp_session_handle",
                tool_name=safe_title,
                outcome=outcome,
                request_id=rid,
                error=error,
            )
        except Exception:
            logger.exception("SEL audit for handle-rejected permission failed")

    audit_task = asyncio.ensure_future(asyncio.to_thread(_audit))
    self._audit_tasks.add(audit_task)
    audit_task.add_done_callback(self._audit_tasks.discard)


async def apply_session_permission_routing(self: AcpSessionHandle) -> None:
    """Make a ``SESSION_CONFIG`` harness actually ask, or refuse to run it.

    Self-gating on the harness's routing mechanism, so it is inert for every
    harness whose privileged tools are made to ask some other way: kiro-cli
    and the KAS relay both route through the agent spec
    (``Routing.AGENT_SPEC``), so the body below never runs for them and
    neither backend sends an extra write.

    Two outcomes, and each is a different verdict on purpose:

    * the option was not advertised -> ``INDETERMINATE``, because Crew cannot
      tell what the adapter will do, and "cannot tell" must not read as armed;
    * the write was rejected -> ``BYPASSED``, an observed failure rather than
      missing evidence.

    Only the enforced mechanisms refuse, and ``enforce_runtime_routing`` owns
    that decision, so the scope is not re-derived here.
    """
    backend = self._runtime.acp_backend
    if acp_tool_gate.routing_for(backend) is not acp_tool_gate.Routing.SESSION_CONFIG:
        return
    if self.mirror_used and self._runtime._member_projection_needs_confirmation(self.mirror_used):
        await self._runtime._confirm_member_projection(self)
    option_id, _required = acp_tool_gate.permission_config_for(backend)
    value = permission_value_for(backend, self._config_options)
    issue = acp_tool_gate.session_config_issue(backend, self._config_options)
    if issue:
        # Not advertised: INDETERMINATE, never BYPASSED. The adapter may well
        # ask anyway; Crew simply has no evidence, and the enforcement treats
        # the two identically while the message stays honest.
        try:
            acp_tool_gate.enforce_runtime_routing(
                backend,
                issue,
                verdict=acp_tool_gate.Verdict.INDETERMINATE,
                remedy=acp_tool_gate.remediation_for(backend),
            )
        except acp_tool_gate.ToolGateUnroutable as exc:
            raise AcpToolGateUnroutable(str(exc)) from None
        return

    try:
        await self.set_config_option(option_id, value)
    except AcpError as exc:
        # The option was advertised and the write still failed, so this is an
        # observed bypass rather than missing evidence.
        try:
            acp_tool_gate.enforce_runtime_routing(
                backend,
                "the adapter rejected its required session permission configuration",
                verdict=acp_tool_gate.Verdict.BYPASSED,
                remedy=acp_tool_gate.remediation_for(backend),
            )
        except acp_tool_gate.ToolGateUnroutable as gate_exc:
            raise AcpToolGateUnroutable(str(gate_exc)) from exc
        return

    logger.info(
        "ACP permission route armed: %s=%s (%s)",
        option_id,
        value,
        acp_tool_gate.label_for(backend),
    )


def _remote_workdir(remote_workspace: object) -> str:
    """The guest workdir of an attached remote workspace; empty when unreadable, which
    leaves its tools unmapped rather than anchored somewhere else."""
    workdir = remote_workspace.get("workdir") if isinstance(remote_workspace, dict) else None
    return workdir if isinstance(workdir, str) else ""


def _is_native_child_call(handle: AcpSessionHandle, event: AcpEvent, params: object = None) -> bool:
    """Whether *event* is a native KAS sub-agent's tool call on this session.

    Such a call carries this session's own id; the KAS update handler records its
    scoped tool-call id when the ``agentSubtaskId`` frame arrives. An event naming
    no tool call cannot be told apart, so it counts as a child (no grant). So does
    a request the engine itself names a sub-agent on, *params*
    (``kas_wire.requesting_subagent``): a sub-agent starting another raises one
    whose own ``tool_call`` frame reads as its parent's (``kind: agent-subtask``),
    so the recorded ids miss it.
    """
    from kiro_crew.acp.kas_wire import requesting_subagent

    tool_call_id = getattr(event, "tool_call_id", "") or ""
    if not tool_call_id or requesting_subagent(params) is not None:
        return True
    child_ids = getattr(handle, "_native_child_tool_call_ids", None)
    if child_ids is None:
        return False
    return scoped_tool_cache_key(handle._session_id, tool_call_id) in child_ids


def _placed_and_bridged(handle: AcpSessionHandle) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """This session's MCP servers by name, and those of them that are Crew-owned Connections.

    Its host answers (``HarnessAdapter.placed_mcp_servers``). Empty on a host with no
    per-session state, which costs it one flag read.
    """
    runtime = handle._runtime
    if not host_checks_sessions(runtime):
        return (), ()
    placed = runtime._harness.placed_mcp_servers(
        runtime._session_harness_states.get(handle._session_id)
    )
    return placed, bridged_among(handle._session_key or "", placed)


def _denies_only(value: Any) -> SpecDeniedGrant | None:
    """The deny record *value* with its grants emptied, so the gate's ``spec-denies``
    row still refuses by it and its grant row grants nothing by it."""
    record = as_spec_denied_grant(value)
    if record is None:
        return None
    return dataclasses.replace(record, builtins=frozenset(), commands=(), web_fetch_trusted=())


def _stamp_session_limits(handle: Any, event: AcpEvent) -> None:
    """Stamp the limits of *handle*'s session agent that only Crew's gate applies.

    The agent file's shell and write allowlists, the read-only flag beside the
    shell one, the denied commands nobody can judge, and the denies of every
    session above a held sub-agent run: Kiro Agent has no rule for any of them, so
    the gate refuses by them on every approval policy.
    """
    event.spec_shell_allowlist = getattr(handle, "kas_spec_shell_allowlist", None)
    event.spec_shell_readonly = bool(getattr(handle, "kas_spec_shell_readonly", False))
    event.spec_write_allowlist = getattr(handle, "kas_spec_write_allowlist", None)
    event.spec_write_cwd = str(getattr(handle, "_bound_cwd", "") or "")
    event.spec_unjudged_denies = tuple(getattr(handle, "kas_spec_unjudged_denies", ()))
    event.spec_parent_limits = tuple(getattr(handle, "kas_parent_limits", ()))


def stamp_session_agent_rules(handle: Any, event: AcpEvent, params: object) -> None:
    """Stamp on *event* what *handle*'s KAS session stamps on its own agent's request.

    The agent's limits, its grants and its deny record, with Kiro Agent's own
    verdict on the request whose params are *params*: exactly the fields
    ``_build_permission_event`` stamps on a request of the session's own agent.
    For a call the gate judges as this session's agent's although another session
    asked it: a Kiro Workflows step of this chat's run
    (``agent_sdk.kas_step_identity.with_chat_session_rules``).
    """
    _stamp_session_limits(handle, event)
    _stamp_parent_grants(handle, event)
    event.spec_denied_grant = with_kas_verdict(event.spec_denied_grant, params)
    event.session_cwd = str(getattr(handle, "_bound_cwd", "") or "")


def _stamp_parent_grants(handle: AcpSessionHandle, event: AcpEvent) -> None:
    """Stamp the session agent's GRANTS on a request the gate judges as that agent's.

    The session's own request, and a sub-agent's the gate judges by the rule text
    it judges its parent's by, read from the same handle. On a sub-agent's request
    it runs after the KAS branch of ``_build_permission_event`` stamped the limits
    and the deny record's denies (:func:`_denies_only`), whose record this replaces
    with the whole one.
    """
    event.spec_granted_builtins = frozenset(getattr(handle, "kas_crew_answered", ()))
    event.spec_hook_held = frozenset(getattr(handle, "kas_hook_held", ()))
    event.spec_granted_commands = tuple(getattr(handle, "kas_crew_answered_commands", ()))
    event.spec_denied_grant = getattr(handle, "kas_spec_denies", None)
    event.spec_granted_paths = tuple(getattr(handle, "kas_crew_answered_paths", ()))
    event.spec_granted_read_paths = tuple(getattr(handle, "kas_crew_answered_read_paths", ()))


def _shipped_helper_mounted(handle: AcpSessionHandle) -> bool:
    """Whether Kiro Crew built and appended its own helper for the agent this session runs.

    The host memory the registration wrote (``kas_shipped_helper_parent``, by
    ``KasHarness.record_session_projection``, from what
    ``with_engine_subagents`` mounted) names the agent the
    session runs now. A name, a batch id or a rule value alone is not proof: a
    person's own agent named like the helper, a registration that mounted none and
    a session moved to another agent all answer no.
    """
    agent = str(getattr(handle, "kas_projected_agent", "") or "")
    return bool(agent) and getattr(handle, "kas_shipped_helper_parent", "") == agent


def _child_is_the_shipped_helper(handle: AcpSessionHandle, params: object) -> bool:
    """Whether the native child that raised this request is Kiro Crew's own helper.

    Only in a session whose agent the shipped helper was mounted for
    (:func:`_shipped_helper_mounted`). There, when the helper is the one sub-agent
    that agent can start (``helper_is_the_only_child``), any native child is
    the helper. When the mount also spares the person's own agents, the answer is
    the engine's word on this one request, *params*: the name and depth it reports
    for the asking sub-agent (``kas_wire.requesting_subagent``,
    ``engine_names_the_helper``). The helper's entry is built from its parent's, so
    its call is judged as its parent's is. Any other native child, and one the
    engine does not name, runs another agent's spec and gets the limits alone.
    """
    if not _shipped_helper_mounted(handle):
        return False
    from kiro_crew.acp.kas_engine_subagent_target import (
        engine_names_the_helper,
        helper_is_the_only_child,
    )
    from kiro_crew.acp.kas_wire import requesting_subagent

    registered = getattr(handle, "kas_registered_agents", None)
    agent = str(getattr(handle, "kas_projected_agent", "") or "")
    return helper_is_the_only_child(registered, agent) or engine_names_the_helper(
        requesting_subagent(params)
    )


def _stamp_own_agent_grants(
    handle: AcpSessionHandle, event: AcpEvent, params: object
) -> list[Any] | None:
    """Stamp the session agent's grants on the request of a person's own agent.

    Returns the entries of that agent and of the agents between it and the
    session's, or ``None`` when nothing was stamped.

    Only when the registration mounted the shipped helper for the agent the session
    runs (:func:`_shipped_helper_mounted`) and the engine names, on this one
    request, an agent that mount registered, started by the session's own agent
    or, deeper, by another sub-agent (``kas_engine_child_grants.named_own_agent``;
    there the helper counts too). Such an agent is governed as
    kiro-cli governs a sub-agent: its parent's grants answer its calls and its own
    answer nothing, less what ``kas_engine_child_grants.narrow`` takes off. An
    engine that names no one leaves it with the limits alone, so it is asked.
    Below the first level the agents between it and the session's agent are the
    ones the engine's frames of each start name (``started_by``); a start with no
    such word leaves every registered agent counted as between.
    """
    from kiro_crew.acp.kas_engine_child_grants import (
        named_own_agent,
        narrow,
        note_start_request,
        started_by,
    )
    from kiro_crew.acp.kas_wire import requesting_subagent

    if not _shipped_helper_mounted(handle):
        return None
    note_start_request(handle, params)
    named = named_own_agent(
        requesting_subagent(params),
        getattr(handle, "kas_registered_agents", None),
        str(getattr(handle, "kas_projected_agent", "") or ""),
        started_by(handle, params),
    )
    if named is None:
        return None
    _stamp_parent_grants(handle, event)
    narrow(event, *named)
    child, _agent_entry, starters = named
    return [child, *starters]


def _crew_shell_ask_only(handle: AcpSessionHandle, entries: list[Any]) -> bool:
    """Whether a native child's request given its parent's grants may read an
    ``explicit`` shell consent as Crew's own ask (``with_kas_verdict``'s
    *own_request*): Crew added the unscoped shell ``ask`` to the session agent's
    entry and to each of *entries* (the child, and the agents between it and the
    session's) rather than any of them writing it
    (``kas_gate_only_asks.crew_adds_shell_ask``). KAS judges the child under all of
    their rules, so one authored ask among them keeps the prompt."""
    from kiro_crew.acp.kas_agents_registered import _registered_entry
    from kiro_crew.acp.kas_gate_only_asks import crew_adds_shell_ask

    registered = getattr(handle, "kas_registered_agents", None)
    agent = str(getattr(handle, "kas_projected_agent", "") or "")
    session_entry = _registered_entry(registered, agent)
    return all(crew_adds_shell_ask(registered, e) for e in (session_entry, *entries))


def _build_permission_event(self: AcpSessionHandle, msg: JsonRpcMessage) -> AcpEvent | None:
    """Build an AcpEvent for a permission request via the shared parser.

    Delegates to _dispatch.build_permission_event so this transport reads the
    kiro/claude payload shape (toolCall-nested title/kind/toolCallId, option
    normalization, is_shell from the trusted tool_call cache) identically to
    AcpClient. Records the advertised optionIds so approve/reject echo them.
    """
    _perm_params = msg.params if isinstance(msg.params, dict) else {}
    _remote = getattr(self._runtime, "_remote_workspace", None)
    _placed, _bridged = _placed_and_bridged(self)
    _build_kwargs: dict[str, Any] = dict(
        tool_input_cache=self._tool_call_inputs,
        tool_input_redacted_cache=self._tool_call_input_redacted,
        shell_cache=self._tool_call_is_shell,
        raw_params_cache=self._tool_call_raw_params,
        diff_path_cache=self._tool_call_diff_path,
        tool_kind_cache=self._tool_kind_cache_for_wire(),
        mcp_server_name_cache=self._tool_call_mcp_server,
        tool_name_cache=self._tool_call_tool_name,
        harness_tool_name_cache=self._tool_call_harness_tool_name,
        identity_unreadable_cache=self._identity_unreadable_cache_for_wire(),
        # ORIGIN-BOUND provenance: cache entries are keyed by the
        # emitting frame's sessionId, so a child cannot replay a consumed
        # parent toolCallId to inherit trusted params for a different
        # operation, while same-origin repeat frames still resolve.
        cache_scope=str(_perm_params.get("sessionId") or self._session_id),
        kas_consent_meta=self._runtime.acp_backend == ACP_BACKEND_KAS,
        harness_backend=self._runtime.acp_backend,
        # Set only on a runtime that attached a remote workspace server, with the
        # guest workdir its relative path arguments resolve in.
        remote_workspace_server=(WORKSPACE_SERVER_NAME if _remote is not None else ""),
        remote_workspace_root=_remote_workdir(_remote),
        # The servers this session's array placed, and those reached through a
        # Crew-owned Connection bridge, as the per-chat client hands them: a claude
        # call reads with its trusted (server, tool) name, and a dsh Connection
        # call with the one its approval is recorded under.
        harness_mcp_servers=_placed,
        bridged_mcp_servers=_bridged,
    )
    event, recorded = build_permission_event(msg, **_build_kwargs)
    _sid = str(_perm_params.get("sessionId") or "")
    if event is not None and event.codex_read_command and _sid and _sid != self._session_id:
        # A codex child's parsed read: built again exactly as the same child's
        # unknown command with this text and cwd (``acp.codex_child_reads``), so the
        # stores and stamps below apply to the event the rules will judge.
        _rebuilt = rebuild_as_unknown_command(msg, event, _build_kwargs)
        if _rebuilt is not None:
            event, recorded = _rebuilt
    if event is None:
        return None
    if recorded is not None and event.request_id != "":
        self._permission_options[event.request_id] = recorded
    if event.request_id != "":
        self._permission_gate_events[event.request_id] = event
    # A frame the runtime routed here for a backend-internal subagent
    # carries the CHILD's sessionId, not this handle's. Mark the origin so
    # the policy consumer can tell reduced-fidelity requests apart. Child
    # tool_call/refinement frames ARE routed into the caches above (same
    # parser as slot-owned frames), so a well-behaved child carries full
    # structured context; the low-fidelity downgrade applies only when the
    # provenance flags say the context never arrived (frame race, drop).
    frame_sid = str((msg.params or {}).get("sessionId") or "")
    # Whether the child marks below can be trusted for this backend: only a
    # backend this transport is proven to tell sub-agent calls apart for
    # (``security.deny_waiver``) lets "Trust all tools" answer a deny override card.
    event.child_calls_marked = child_calls_marked(
        getattr(self._runtime, "acp_backend", None), ACP_BACKENDS_SHARED_RUNTIME_CHILD_CALLS_MARKED
    )
    # The ``KIROCREW_SCRATCH`` the runtime's process was launched with (``launch.py``
    # exports exactly ``work_scratch_dir``), for the self-kill floor; ``""`` when none, and
    # for a call another process runs (an MCP server's, a remote workspace's).
    if runs_in_session_shell(event.is_shell, event.mcp_server_name, event.raw_tool_params):
        event.scratch_binding = str(getattr(self._runtime, "work_scratch_dir", None) or "")
        if runtime_fabric_on():
            # The chat's own folder inside that directory, where it has one.
            from kiro_crew.session_scratch_fabric import binding  # noqa: PLC0415

            event.scratch_binding = binding(self._session_key or "", event.scratch_binding)
    if self._runtime.acp_backend == ACP_BACKEND_KAS:
        # Display only: the card names the sub-agent that asked, when the engine says so.
        event.requesting_subagent = kas_asking_subagent(
            self, _perm_params, getattr(event, "tool_call_id", "") or ""
        )
        # The engine's own shell tool only: an MCP server's command runs elsewhere.
        event.shell_loads_no_profile = not event.mcp_server_name and engine_shell_loads_no_profile(
            getattr(self, "kas_bundle_engine_version", "")
        )
    if frame_sid and frame_sid != self._session_id:
        event.sub_session_id = frame_sid
        if self._runtime.acp_backend == ACP_BACKEND_CLAUDE:
            event.native_child_call = True
    elif self._runtime.acp_backend == ACP_BACKEND_CLAUDE and _is_child_permission_frame(
        msg, self._session_id
    ):
        # A claude child's call kept on the parent's session, stamped with the Agent
        # call it serves: marked as the per-chat client marks it, so the dashboard
        # keeps the parent's deny overrides away from it.
        event.native_child_call = True
    elif self._runtime.acp_backend == ACP_BACKEND_KAS:
        # KAS runs a native sub-agent inside this agent's permission rules (its
        # own and the child's, the stricter answer winning), so this agent's
        # limits bind a native sub-agent's call too, as they do a native claude
        # sub-agent's below.
        _stamp_session_limits(self, event)
        denies = getattr(self, "kas_spec_denies", None)
        if _is_native_child_call(self, event, _perm_params):
            # A native KAS sub-agent's call carries this session's id, so mark it:
            # the dashboard keeps the parent's deny overrides away from it. It
            # runs another agent's spec, so it gets the deny record's denies and
            # none of this agent's grants.
            event.native_child_call = True
            event.spec_denied_grant = _denies_only(denies)
            # Kiro Crew's own helper, whose entry is built from its parent's (the
            # only child the agent can start, or the one the engine names on this
            # request), is given this agent's grants too, and its deny record
            # whole; one of the person's own agents the mount registered, when the
            # engine names it, is given them less the grants on servers it does not
            # share. A request naming no tool call counts as a child's for want of
            # proof and keeps no grant.
            crew_ask_entries: list[Any] | None = None
            if event.tool_call_id and _child_is_the_shipped_helper(self, _perm_params):
                _stamp_parent_grants(self, event)
                crew_ask_entries = []
            elif event.tool_call_id:
                crew_ask_entries = _stamp_own_agent_grants(self, event, _perm_params)
            own_request = crew_ask_entries is not None and _crew_shell_ask_only(
                self, crew_ask_entries
            )
        else:
            # What this session's own agent granted and the KAS policy kept at
            # ask, so the gate can answer the request itself after its checks.
            # A request under a foreign sessionId never reaches this branch.
            _stamp_parent_grants(self, event)
            own_request = True
        # KAS's own verdict on this one request, which a scoped shell ask's grant
        # waits on (``kas_spec_denies.with_kas_verdict``).
        event.spec_denied_grant = with_kas_verdict(
            event.spec_denied_grant, _perm_params, own_request=own_request
        )
    if self._runtime.acp_backend in ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS:
        # A harness that never reads ``toolsSettings`` (claude): the shell and write
        # allowlists its own setup stamped on this handle
        # (``HarnessAdapter.bind_session_handle``), as the per-chat client stamps them.
        # A native sub-agent's request, under its own sessionId, carries them too:
        # the child runs inside the parent's spec.
        event.spec_shell_allowlist = self.spec_shell_allowlist
        event.spec_write_allowlist = self.spec_write_allowlist
        event.spec_write_cwd = self.spec_write_cwd
    # The folder this session was created or loaded in: a Windows read of a share at
    # or under it keeps the read-only auto-approval (``hooks.share_read_needs_card``).
    event.session_cwd = str(getattr(self, "_bound_cwd", "") or "")
    event.asking_session = str(getattr(self, "_session_key", "") or "")
    return event


# ── A host's own per-session refusals (``HarnessAdapter.per_session_state``) ──


def _tool_call_unclassified(self: AcpSessionHandle, event: AcpEvent) -> bool:
    """True when this session saw the call's ``tool_call`` frame and it classified nothing.

    Positive evidence only: the frame was cached (its MCP-server slot is written for
    every ``tool_call``) with no server and no ``kind``. A call whose frame this
    session never saw is not evidence, so it answers False.
    """
    if not event.tool_call_id:
        return False
    key = scoped_tool_cache_key(event.sub_session_id or self._session_id, event.tool_call_id)
    if key not in self._tool_call_mcp_server:
        return False
    return not self._tool_call_mcp_server.get(key) and key not in self._tool_call_is_shell


async def _refuse_by_harness(self: AcpSessionHandle, event: AcpEvent) -> bool:
    """Refuse a permission request this session's host refuses (``permission_refusal``).

    Every host without per-session state reads one flag and returns.
    """
    runtime = self._runtime
    if not host_checks_sessions(runtime):
        return False
    state = runtime._session_harness_states.get(self._session_id)
    refusal = runtime._harness.permission_refusal(
        state, event, unclassified=self._tool_call_unclassified(event)
    )
    if refusal is None:
        return False
    reason, tool_name = refusal
    logger.warning(
        "session MCP: refusing a tool approval the harness's identity channel cannot "
        "vouch for (%s) [session=%s]",
        reason,
        self._session_id,
    )
    self._audit_handle_reject(
        event.request_id, tool_name, reason, sub_session_id=event.sub_session_id or ""
    )
    await self._reject_with_host_notice(
        event,
        "the harness's identity channel cannot vouch for this tool call",
        cause=DENY_CAUSE_UNREADABLE_IDENTITY,
    )
    return True


def _note_permission_state(self: AcpSessionHandle, msg: JsonRpcMessage | None) -> None:
    """Record why this session must stop, when one of its updates moved its permission state.

    Synchronous and non-raising, so the pre-turn drain can read every frame through
    it; :meth:`_refuse_moved_permission_state` acts on what it recorded. The first
    issue is kept. Only this session's own frames count, never a child's.
    """
    if msg is None or self._permission_state_issue:
        return
    runtime = self._runtime
    if not host_checks_sessions(runtime):
        return
    params = msg.params if isinstance(msg.params, dict) else {}
    update = params.get("update")
    if not isinstance(update, dict) or str(params.get("sessionId") or "") != self._session_id:
        return
    issue = runtime._harness.session_update_issue(
        runtime._session_harness_states.get(self._session_id), update
    )
    if issue:
        self._permission_state_issue = issue


async def _refuse_moved_permission_state(self: AcpSessionHandle) -> None:
    """Close this session and fail its turn when it left its required permission state.

    In the state the host reports (goose: ``auto``) the harness asks about nothing,
    so no permission request reaches Crew to refuse. Only this session is closed;
    the process and every other session on it keep running.
    """
    issue = self._permission_state_issue
    if not issue:
        return
    backend = self._runtime.acp_backend
    logger.error(
        "%s routing: session reported leaving its required permission state; closing "
        "it before the harness approves on its own [session=%s]",
        backend,
        self._session_id,
    )
    try:
        audit = self._runtime._harness.permission_state_audit(
            self._runtime._session_harness_states.get(self._session_id)
        )
        tool_name, outcome, reason = audit or (
            "session/set_mode",
            "denied",
            "permission_state_tripwire",
        )
        sel_module.sel().log_tool_invocation(
            session_key=self._session_key or "",
            source="acp",
            tool_name=tool_name,
            tool_kind="other",
            outcome=outcome,
            metadata={"reason": reason, "backend": backend},
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("audit of the permission-state tripwire failed", exc_info=True)
    if getattr(self._runtime._harness, "permission_state_issue_ends_process", False):
        # The host's gate is the process's, so every session on it is ungoverned
        # now, as the per-session client reads the same frame (it stops its
        # process). The runtime is failed -- every other session's turn on it ends
        # with the runtime's death, its record kept by the harness, so the chat
        # restores it with ``session/resume`` on a new process -- and killed.
        # Marked dead before any await, so a cancel landing in the kill's wait
        # cannot leave a live runtime behind, and first, because the ownership
        # gate counts only a live runtime's leases: this tenant may then end a
        # process other chats lease. A tenant mid-flight still refuses the kill;
        # its own last release then reaps it. No ``session/close``: the process
        # is ending, and the harness keeps the record either way.
        self._runtime._mark_dead(f"{backend} gate tripwire: {issue}")
        await asyncio.shield(
            self._runtime.kill(reason=f"{backend} gate tripwire on session {self._session_id}")
        )
    else:
        await asyncio.shield(self._runtime.terminate_session(self._session_id))
    try:
        acp_tool_gate.enforce_runtime_routing(
            backend, issue, remedy=acp_tool_gate.remediation_for(backend)
        )
    except acp_tool_gate.ToolGateUnroutable as exc:
        raise AcpToolGateUnroutable(str(exc)) from None
