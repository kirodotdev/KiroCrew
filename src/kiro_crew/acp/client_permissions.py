"""Answer an ``AcpClient`` session's permission requests and enforce its tool restrictions.

The permission event and its answer (approve, reject, the auto-approve identity gate),
the zero-tools and spec-disabled refusals, identity-drift refusals, the pi and DeepSeek
tripwires and the dispatch to a client class's own mode tripwire, and the routing
read-back of a session-config harness, each with its SEL record.

Each function here whose first parameter is ``self`` is an ``AcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_drain_mode_reports``, ``_mcp_notifications``,
``_mcp_report_frame_floor``, ``_mimocode_governed_stop``, ``_permission_gate_events``,
``_permission_options``, ``_pi_gate_asked_ids``, ``_pi_gate_denied_ids``,
``_pi_gate_flushed_ids``, ``_pi_gate_request_tool``, ``_routing_answer_floor``,
``_turn_permission_denied``.

Instance fields read: ``_acp_config_options``, ``_agent``,
``_copilot_ambiguous_mcp_calls``, ``_deepseek_gate_nonce``,
``_deepseek_read_only_issue``, ``_pi_gate_nonce``, ``_session_id``, ``_session_key``,
``_side_read_only``, ``_spec_denied_tools``, ``_spec_shell_allowlist``,
``_spec_write_allowlist``, ``_spec_write_cwd``, ``_tool_call_diff_path``,
``_tool_call_harness_tool_name``, ``_tool_call_identity_unreadable``,
``_tool_call_input_redacted``, ``_tool_call_inputs``, ``_tool_call_is_shell``,
``_tool_call_mcp_server``, ``_tool_call_params``, ``_tool_call_tool_name``,
``_tool_call_unclassified``, ``_unasked_shell_tripwire``, ``_work_dir``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable, Iterable

from kiro_crew import acp_tool_gate, mediated_request_capability, permission_floor
from kiro_crew import sel as sel_module
from kiro_crew.acp import antigravity_new_file_ask, batch_guard
from kiro_crew.acp._dispatch import (
    ACP_BACKENDS_META_IDENTITY,
    REFUSAL_FOREIGN_SERVER,
    REFUSAL_REUSED_CALL_ID,
    REFUSAL_UNCLASSIFIED_CALL,
    _loggable_request_id,
    asks_allow_always,
    build_permission_event,
    foreign_server_refused,
    gate_envelope,
)
from kiro_crew.acp._dispatch import identified_mcp_call as _identified_mcp_call
from kiro_crew.acp._dispatch import is_mcp_tool_approval as _is_mcp_tool_approval
from kiro_crew.acp._dispatch import (
    log_reused_call_id,
    offered_allow_id,
    unclassified_call_refused,
)
from kiro_crew.acp.harness import pi as pi_mod
from kiro_crew.acp.harness.copilot import COPILOT_IDENTITY_OVERFLOW
from kiro_crew.acp.harness_tool_names import HARNESS_UNASKED_TOOL_IDS, mimocode_actor_asks_nothing
from kiro_crew.acp.transport_errors import AcpError, AcpToolGateUnroutable
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
    JSONRPC_METHOD_NOT_FOUND,
    OPTION_ALLOW_ALWAYS,
    OPTION_ALLOW_ONCE,
    OUTCOME_CANCELLED,
    OUTCOME_SELECTED,
    RECORDED_ALWAYS_ONLY,
    AcpEvent,
    JsonRpcMessage,
    rejection_reason_meta,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_FORBIDDEN_MODES,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
    ACP_BACKENDS_DIRECT_CLIENT_CHILD_CALLS_MARKED,
    ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL,
    permission_value_for,
    session_config_drift_issue,
)
from kiro_crew.constants import (
    DENY_CAUSE_POLICY,
    DENY_CAUSE_REUSED_CALL_ID,
    DENY_CAUSE_SURFACE_POLICY,
    DENY_CAUSE_UNREADABLE_IDENTITY,
)
from kiro_crew.deny_notice import DENY_CAUSE_NO_ALLOW_OFFERED, host_reject_kwargs
from kiro_crew.platform.guest_paths import runs_in_session_shell
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.security.deny_waiver import child_calls_marked
from kiro_crew.trust_patterns import GrantDeadline, GrantEnded, grant_deadline_guard

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")


# No CODEX_PATH constant here: the codex harness owns it
# (``acp.harness.codex.CODEX_PATH_ENV``) and fills it on the runtime spawn with the
# host's ``codex`` when that is at least the version of the Codex the adapter
# bundles, as the claude host fills CLAUDE_CODE_EXECUTABLE.


# The adapter release the gate contract was OBSERVED on: the frame corpus
# (``test/fixtures/acp_frames/pi``) records pi-acp forwarding the extension's
# confirm dialog as ``session/request_permission`` and honouring
# ``PI_ACP_PI_COMMAND`` at exactly this version. Neither link is pinned by the
# read-back, so a session on another release logs the drift by name at
# ``initialize`` -- the tripwire still catches a call that ran unasked, this
# names the likely reason before it does. A warning, not a refusal: a newer
# adapter is the common case and the tripwire is the control.
PI_ACP_VERIFIED_VERSION = "0.0.36"
# Versions already named this process, so a gateway on a newer adapter says so
# once, not on every session.
_pi_adapter_versions_noted: set[str] = set()


def _scrub_observed(value: object) -> object:
    """Scrub a string that came out of the operator's own harness config.

    It travels into a refusal that reaches the dashboard and the chat card, so it
    goes through the same two scrubs every other backend-sourced string in this
    module does. A rule map or an agent name can spell anything -- a URL, a
    secret-shaped literal -- and a refusal is not a reason to publish it.
    Non-strings pass through unchanged.
    """
    if not isinstance(value, str):
        return value
    value, _ = redact_exfiltration_urls(value)
    value, _ = redact_credentials(value)
    return value


# ── Dynamic Config from ACP ──


async def _apply_session_permission_routing(self: AcpClient) -> None:
    """Make a SESSION_CONFIG harness actually ask, or refuse to run it.

    Called ONLY for a ``SESSION_CONFIG`` harness -- the caller tests that, so
    the Kiro path never reaches this method (harness-parity H13).

    Two outcomes, and each is a different verdict on purpose:

    * the option was not advertised -> INDETERMINATE, because Kiro Crew cannot
      tell what the adapter will do, and "cannot tell" must not read as armed;
    * the write was rejected -> BYPASSED, an observed failure rather than an
      unknown.

    Only the enforced mechanisms refuse; ``enforce_runtime_routing`` owns that
    decision, so the scope lives in one place instead of being re-derived here.
    """
    backend = self.backend
    if backend == ACP_BACKEND_ANTIGRAVITY:
        # The pin exists for the mode checks below, so it is enforced here, before
        # the mode write and before any prompt; Kiro never reaches this method.
        self._refuse_unverified_antigravity_version()
    option_id, _required = acp_tool_gate.permission_config_for(backend)
    value = permission_value_for(backend, self._acp_config_options)
    issue = acp_tool_gate.session_config_issue(backend, self._acp_config_options)
    if issue:
        # Not advertised: INDETERMINATE, never BYPASSED. The adapter may well
        # ask anyway; Kiro Crew simply has no evidence, and the enforcement
        # treats the two identically while the message stays honest.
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

    if backend in ACP_BACKEND_FORBIDDEN_MODES:
        # Read the write back rather than trusting "no error": the response carries
        # the session's configOptions, and a harness whose higher-ranked permission
        # source wins could accept the write and still report the option on.
        drift = session_config_drift_issue(
            backend,
            {"sessionUpdate": "config_option_update", "configOptions": self._acp_config_options},
        )
        if drift:
            try:
                acp_tool_gate.enforce_runtime_routing(
                    backend,
                    f"after Kiro Crew's write, {drift}",
                    verdict=acp_tool_gate.Verdict.BYPASSED,
                    remedy=acp_tool_gate.remediation_for(backend),
                )
            except acp_tool_gate.ToolGateUnroutable as gate_exc:
                raise AcpToolGateUnroutable(str(gate_exc)) from None
            return
        # Frames buffered while the write was in flight can still name the value the
        # session was restored in (measured -- a restored ``allow_all on`` is reported
        # once more just before the write's own answer). The answer supersedes them;
        # everything read after it is live and is checked.
        self._routing_answer_floor = len(self._mcp_notifications)

    logger.info(
        "ACP permission route armed: %s=%s (%s)",
        option_id,
        value,
        acp_tool_gate.label_for(backend),
    )


async def approve_tool(
    self: AcpClient,
    request_id: str | int,
    option_id: str | None = None,
    *,
    always: bool = False,
    deadline: GrantDeadline | None = None,
    withdraw_if: Callable[[], bool] | None = None,
    deny_waivers: frozenset[str] = frozenset(),
) -> bool:
    """Approve a pending session/request_permission.

    ``option_id`` overrides the auto-resolved id when provided. Otherwise
    the recorded options for ``request_id`` are consulted — picking the
    "always" variant if ``always=True``, else the "once" variant. This
    keeps kiro-cli ("allow_once"/"allow_always") and claude-agent-acp
    ("allow"/"allow_always") working without caller knowledge.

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
    the lock it is read before ``deadline``.

    ``deny_waivers`` reach the floor's gate unchanged: the deny-rule keys a
    person overrode on the dashboard card for this call
    (:func:`~kiro_crew.permission_floor.refusal_for`).
    """
    # An instance allocated without ``__init__`` may keep no event map until
    # the builder creates it; read it as empty, so it is judged like any
    # other client: an unrecorded id is refused.
    gate_events = getattr(self, "_permission_gate_events", None)
    gate_event = gate_events.pop(request_id, None) if gate_events is not None else None
    # Taken first, before any await: it records the session's cancellation
    # generation, so a turn Stop at any point after this leaves no grant behind.
    capability = mediated_request_capability.ApprovalMint(
        getattr(self, "_session_key", "") or "", gate_event, self
    )
    if self.backend == ACP_BACKEND_MIMOCODE and gate_event is not None:
        from kiro_crew.acp.harness.mimocode import _mimocode_governed_mcp_issue

        governed = await asyncio.to_thread(_mimocode_governed_mcp_issue, self, live=True)
        if governed[0]:
            # An ``mcp`` control installed since the request was read: the grant is
            # refused here, and the prompt loop stops the harness at its next frame
            # (``_tripwire_mimocode_governed_mcp``), where the turn can carry the remedy.
            self._mimocode_governed_stop = governed
            mediated_request_capability.invalidate_for_gate_event(
                getattr(self, "_session_key", "") or "", gate_event
            )
            logger.warning(
                "approve_tool: mimocode mcp control refused req=%s",
                _loggable_request_id(request_id),
            )
            self._audit_spec_restriction(
                tool_name=gate_event.title or "unknown",
                outcome="denied",
                reason="mimocode_governed_mcp",
            )
            await self.reject_tool(request_id)
            return False
    # No recorded event means no request this transport built, so there
    # is nothing the floor could judge: refuse rather than approve unjudged.
    if gate_event is None:
        reason: str | None = permission_floor.REASON_NO_EVENT
    else:
        # The keyword travels only when a person overrode a rule, so every other
        # approval asks the floor exactly as before.
        if deny_waivers:
            reason = await asyncio.to_thread(
                permission_floor.refusal_for, gate_event, deny_waivers=deny_waivers
            )
        else:
            reason = await asyncio.to_thread(permission_floor.refusal_for, gate_event)
        if reason is None:
            # The opt-in batch write guard, after the floor. A refusal here has
            # already steered its reason into the turn, and is logged and
            # audited as the guard's, never as a floor refusal.
            guard_reason = await batch_guard.screen_approval(self, gate_event)
            if guard_reason is not None:
                return await batch_guard.reject(
                    self,
                    gate_event,
                    request_id,
                    guard_reason,
                    session_key=getattr(self, "_session_key", "") or "",
                )
    if reason is not None:
        # A refusal drops any mediated-secret grant an earlier approval minted for
        # this call id, now: ``reject_tool`` below pops the gate event again, finds
        # it already gone, and could not invalidate anything itself.
        mediated_request_capability.invalidate_for_gate_event(
            getattr(self, "_session_key", "") or "", gate_event
        )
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
            session_key=getattr(self, "_session_key", "") or "",
        )
        # Redacted and clipped: the reason can quote the agent's own path or command,
        # and a consumer that never takes it leaves it held for the transport's life.
        batch_guard.keep_refusal(
            self,
            request_id,
            permission_floor.loggable_reason(reason),
            store=batch_guard.FLOOR_REFUSALS,
        )
        cause = getattr(reason, "cause", DENY_CAUSE_POLICY)
        reject_kwargs = host_reject_kwargs(gate_event, reason, cause=cause)
        if gate_event is not None:
            # A call the floor refused reaches the model as the backend's generic
            # user denial unless the host notice goes first, while the request is
            # still unanswered. No recorded event means no title to name.
            # circular import: llm_helpers_parts.tool_approval imports kiro_crew.acp as it loads.
            from kiro_crew.llm_helpers_parts.tool_approval import _steer_host_deny

            await _steer_host_deny(
                self,
                gate_event,
                reason,
                cause=cause,
                reason_sent=bool(reject_kwargs),
            )
        await self.reject_tool(request_id, **reject_kwargs)
        return False
    if withdraw_if is not None and withdraw_if():
        # The floor's thread hop is an await: read again before anything else
        # is taken from the request's records.
        _restore_withdrawn(self, request_id, gate_event, None, None)
        raise permission_floor.ApprovalWithdrawn
    # An approved call may complete; forget the envelope mapping so the map
    # stays bounded by the calls still awaiting an answer.
    pi_gate_tool = getattr(self, "_pi_gate_request_tool", {}).pop(str(request_id), None)
    resolved_id = option_id
    recorded: dict[str, str] | None = None
    # Read before the pop below: the allow-always downgrade needs the offered ids.
    once_only = (
        self._is_copilot
        or capability.once_only
        # A session the unasked-shell tripwire watches: the harness would otherwise
        # stop asking about every later call matching the approved pattern, and
        # the tripwire cannot tell such a call from one the harness's own skip-all
        # switch let through, so the session would be killed for the operator's
        # own choice. Crew's side of the grant is unaffected.
        or bool(getattr(self, "_unasked_shell_tripwire", False))
        or answered_once(getattr(self, "backend", None))
    )
    offered = (self._permission_options.get(request_id) or {}) if once_only else {}
    if resolved_id is None:
        recorded = self._permission_options.pop(request_id, None)
        # A recorded entry may carry only a "reject" id (a request that
        # advertised a reject option but no allow option), so use .get and
        # fall back to the canonical allow id rather than KeyError-ing.
        resolved_id = (recorded or {}).get("always" if always else "once")
        if resolved_id is None:
            resolved_id = OPTION_ALLOW_ALWAYS if always else OPTION_ALLOW_ONCE
    if once_only:
        # Copilot CLI's allow-always stops it asking about that tool for the rest
        # of the session, so every later call -- each later file of a patch
        # included -- would run with no permission frame for Crew's gates to
        # judge. Any harness does the same for a Crew-owned Connection's tool,
        # whose later calls the gateway proxy then refuses for want of an
        # approval. Crew keeps its own approval memory; the harness is answered once.
        resolved_id = once_for_always(resolved_id, offered)
    # A canonical literal no recorded id replaced is answered with the offered id of its kind.
    wants_always = not once_only and asks_allow_always(option_id, gate_event, always=always)
    offered_id = offered_allow_id(resolved_id, gate_event, always=wants_always)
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
        _restore_withdrawn(self, request_id, gate_event, recorded, pi_gate_tool)
        await self.reject_tool(
            request_id, **host_reject_kwargs(gate_event, "", cause=DENY_CAUSE_NO_ALLOW_OFFERED)
        )
        return False
    resolved_id = offered_id
    # The wait for the write lock is the last await before the answer goes
    # out, so the withdrawal is read again under that lock.
    # The approval mints the single-use mediated-secret capability for this call
    # (a no-op for every tool but the trusted kirocrew-secrets one). It is minted
    # LAST under the write lock, after the withdrawal and the grant deadline, so no
    # caller can claim it while the approval still waits for the lock, and before
    # the frame, so the harness can never run the call ahead of the grant. It is
    # revoked, pending or already claimed, unless the answer actually went out. A
    # turn cancel since the approval started leaves no grant (``ApprovalMint``).
    grant_check = grant_deadline_guard(deadline, request_id) if deadline is not None else None

    def before_write() -> None:
        # The withdrawal first (no-op without one), then the grant, then the mint.
        if withdraw_if is not None:
            permission_floor.raise_if_withdrawn(withdraw_if)
        if grant_check is not None:
            grant_check()
        capability.mint()

    # An approval with nothing to check under the lock is sent as before.
    recheck: dict[str, Callable[[], None]] = {}
    if withdraw_if is not None or grant_check is not None or capability.applies:
        recheck["before_write"] = before_write
    sent = False
    try:
        await self._send_response(
            request_id,
            {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": resolved_id}},
            **recheck,
        )
        sent = True
    except GrantEnded:
        # Nothing was written: put the request back exactly as it was.
        if gate_events is not None and gate_event is not None:
            gate_events[request_id] = gate_event
        if recorded is not None:
            self._permission_options[request_id] = recorded
        if pi_gate_tool is not None:
            self._pi_gate_request_tool[str(request_id)] = pi_gate_tool
        raise
    except permission_floor.ApprovalWithdrawn:
        _restore_withdrawn(self, request_id, gate_event, recorded, pi_gate_tool)
        raise
    finally:
        capability.settle(sent=sent)
    return True


def bridged_among(session_key: str, placed: Iterable[str]) -> tuple[str, ...]:
    """Those of *placed* that *session_key* reaches through a Crew-owned Connection bridge."""
    if not session_key:
        return ()
    from kiro_crew.connections import crew_oauth_proxy

    return tuple(n for n in placed if crew_oauth_proxy.is_connection_server(session_key, n))


def answered_once(backend: str | None) -> bool:
    """Whether Crew answers *backend* allow-once even when allow-always was chosen.

    Crew keeps its own approval memory. opencode's allow-always stops it asking about
    every later call the approved pattern covers, and goose's stops it asking about that
    tool for the rest of the process; Crew's spec allowlist rows judge only a call that
    asks. codex's writes an exec-policy ``allow`` rule to ``$CODEX_HOME/rules``
    (``accept_execpolicy_amendment``), or an ``approve`` mode for an MCP tool to its
    ``config.toml``, so a later call that rule covers runs in every session with no
    request, past the floors and the denied commands.
    """
    return backend in (ACP_BACKEND_OPENCODE, ACP_BACKEND_GOOSE, ACP_BACKEND_CODEX)


def once_for_always(resolved_id: str, offered: dict[str, str]) -> str:
    """*resolved_id*, or the once id when it would answer allow-always.

    The answer is always an id the frame offered, when it offered a one-call
    allow: a harness reads an id it never offered as a refusal, and KAS words
    that refusal as "The user rejected this tool call." A frame with a single
    allow option records it in both slots (KAS offers no allow-always on an
    explicit ``ask`` rule, which is how every Crew-owned Connection call is
    asked), and a one-call allow there is the answer. A frame that offered
    allow-always alone, or recorded nothing, is answered with the canonical once
    id, never with its allow-always.
    """
    if resolved_id not in (OPTION_ALLOW_ALWAYS, offered.get("always")):
        return resolved_id
    once = offered.get("once")
    return OPTION_ALLOW_ONCE if not once or offered.get(RECORDED_ALWAYS_ONLY) else once


def _restore_withdrawn(
    client: AcpClient,
    request_id: str | int,
    gate_event: AcpEvent | None,
    recorded: dict[str, str] | None,
    pi_tool: str | None,
) -> None:
    """Put back what a withdrawn approval took, so the request is pending as before."""
    if gate_event is not None:
        client._permission_gate_events[request_id] = gate_event
    if recorded is not None:
        client._permission_options[request_id] = recorded
    if pi_tool is not None:
        client._pi_gate_request_tool[str(request_id)] = pi_tool


def _note_pi_gate_denied(self: AcpClient, request_id: str | int) -> None:
    """Remember that the host DENIED the gate-extension dialog for this request.

    pi honours the extension's ``{block: true}`` by not running the call; that
    link is the adapter's and the harness's, not Kiro Crew's, so it is guarded
    in band like the other two: a denied call that later reports ``completed``
    trips :meth:`_tripwire_pi_gate`. No-op for a request :meth:`_note_pi_gate_asked`
    did not record (no envelope named it, or the session arms no tripwire).
    """
    tool_call_id = getattr(self, "_pi_gate_request_tool", {}).pop(str(request_id), None)
    if tool_call_id:
        self._pi_gate_denied_ids.add(tool_call_id)


async def reject_tool(self: AcpClient, request_id: str | int, reason: str = "") -> None:
    """Reject a pending session/request_permission.

    *reason* is what the person typed with the rejection; on KAS it rides the
    one-time Deny as ``_meta.kiro.rejectionReason`` (see
    ``AcpSessionHandle.reject_tool``). Every other backend sends none.

    Prefers a clean ``selected`` reject using the reject optionId the agent
    advertised (claude-agent-acp offers ``reject`` → behavior:"deny",
    surfacing a clear "permission denied" rather than the cryptic
    "Tool use aborted" the adapter throws on a ``cancelled`` outcome).
    Falls back to ``cancelled`` when no reject option was advertised
    (kiro-cli), which kiro handles as an ordinary rejection.
    """
    recorded = self._permission_options.pop(request_id, None)
    gate_event = getattr(self, "_permission_gate_events", {}).pop(request_id, None)
    # A deny (or cancel) invalidates any mediated-secret grant minted for this
    # call id, so an approve-then-reject on the same id leaves nothing a reused id
    # could claim. By call id, not token: the deny path holds no mint token.
    mediated_request_capability.invalidate_for_gate_event(
        getattr(self, "_session_key", "") or "", gate_event
    )
    self._note_pi_gate_denied(request_id)
    # Read by the concurrent-prompt steer settle: this denial may end the turn
    # before a steer sent into it is read.
    self._turn_permission_denied = True
    reject_id = recorded.get("reject") if recorded else None
    if reject_id:
        response: dict[str, Any] = {"outcome": {"outcome": OUTCOME_SELECTED, "optionId": reject_id}}
        reason_meta = (
            rejection_reason_meta(reason) if reason and self.backend == ACP_BACKEND_KAS else None
        )
        if reason_meta is not None:
            response["_meta"] = reason_meta
        await self._send_response(request_id, response)
    else:
        # Last resort, and not a per-tool signal: kiro-cli maps a
        # `cancelled` outcome to cancelling the TURN, so every later tool
        # call in it resolves as denied without prompting. Say so
        # where an operator will find it, so the cascade is not silent.
        logger.warning(
            "reject_tool: no deny option advertised for req=%s; answering "
            "'cancelled', which the backend may treat as cancelling the "
            "remainder of the turn's tool calls",
            _loggable_request_id(request_id),
        )
        await self._send_response(request_id, {"outcome": {"outcome": OUTCOME_CANCELLED}})


async def _handle_permission(self: AcpClient, msg: JsonRpcMessage) -> None:
    """Auto-approve tool permissions.

    When this session judges its requests (:attr:`_judges_permission_requests`),
    the refusals run first, because this site answers the request with no
    consumer's gate in between and a restriction must hold on every path that
    answers: the zero-tool refusal (every request, when the spec declares
    ``"tools": []``), then a switched-off tool, then a harness identity that is
    absent or names a server this session never mounted. And because there is no human here,
    "unidentified" cannot fall toward asking: on a session with a deny set, an MCP
    tool approval (the adapter marks one with ``_meta.is_mcp_tool_approval``)
    whose call this client cannot identify is REFUSED rather than approved blind.
    On a session that judges nothing, nothing is checked here and the answer is
    the plain approve it always was: the event is still built, so approve_tool's
    security floor can judge the request. Its advertised allow option ids stay
    unrecorded, while its reject id is kept so a floor refusal answers with the
    advertised reject option.
    """
    event = self._build_permission_event(msg)
    if event is None:
        if msg.id is not None:
            await self._send_error(msg.id, -32600, "invalid request id")
        return
    if await self._refuse_reused_call_id(event):
        return
    if not self._judges_permission_requests:
        options = getattr(self, "_permission_options", {})
        recorded = options.pop(event.request_id, None)
        reject_id = (recorded or {}).get("reject")
        if reject_id:
            options[event.request_id] = {"reject": reject_id}
    if self._judges_permission_requests:
        if await self._deny_zero_tools(event):
            return
        if await self._deny_spec_disabled_tool(event):
            return
        if await self._refuse_identity_drift(event):
            return
        if (
            self._spec_denied_tools
            and _is_mcp_tool_approval(msg, event)
            and not _identified_mcp_call(event)
        ):
            logger.warning(
                "session MCP: refusing an MCP tool approval this client cannot identify "
                "on an auto-approve path -- the spec switches tools off on this session "
                "and an unidentified call cannot be checked against it [session=%s]",
                self._session_id,
            )
            # A permission decision, so it reaches the SEL like the identified
            # refusal does; the tool name is the one thing this record cannot say.
            self._audit_spec_restriction(
                tool_name="mcp__unidentified",
                outcome="denied",
                reason="spec_disabled_tool_unidentified_call",
            )
            reject_kwargs = host_reject_kwargs(
                event,
                "the agent spec switches tools off here, and this MCP call cannot be "
                "identified to check it against them",
                cause=DENY_CAUSE_UNREADABLE_IDENTITY,
            )
            await self.reject_tool(event.request_id, **reject_kwargs)
            return
    request_id = msg.id if msg.id is not None else ""
    reason = await asyncio.to_thread(
        permission_floor.refusal_for,
        event,
        session_key=self._session_key or "",
        agent=self._agent,
        security_only=False,
    )
    if reason is not None:
        logger.warning(
            "auto-approve identity gate rejected req=%s: %s",
            _loggable_request_id(request_id),
            permission_floor.loggable_reason(reason),
        )
        await asyncio.to_thread(
            permission_floor.audit_refusal,
            event,
            reason,
            request_id=request_id,
            session_key=self._session_key or "",
        )
        # No consumer answers this request, so the host notice is steered here
        # first: the reject alone reaches the model as a user's denial.
        # circular import: llm_helpers_parts.tool_approval imports kiro_crew.acp as it loads.
        from kiro_crew.llm_helpers_parts.tool_approval import _steer_host_deny

        cause = getattr(reason, "cause", DENY_CAUSE_POLICY)
        reject_kwargs = host_reject_kwargs(event, reason, cause=cause)
        await _steer_host_deny(self, event, reason, cause=cause, reason_sent=bool(reject_kwargs))
        await self.reject_tool(request_id, **reject_kwargs)
        return

    params = msg.params or {}
    tool_call = params.get("toolCall", {})
    title = tool_call.get("title", "unknown")
    logger.info("Auto-approving tool: %s", title)

    # A False means the floor inside approve_tool refused, audited and
    # rejected the call itself; this path has nothing further to record.
    if not await self.approve_tool(request_id):
        return


async def _refuse_identity_drift(self: AcpClient, event: AcpEvent) -> bool:
    """Refuse a request whose harness identity is absent or names an unmounted server.

    The two refusals the identity channel earns, run from ONE place on every site
    that answers a permission request, and independent of the deny set: they are
    facts about the channel, and goose -- the one member today -- carries an empty
    deny set by ruling, so a refusal that waited for one never ran on a real goose
    session. Gated on ``ACP_BACKENDS_META_IDENTITY`` up front so no other backend
    gains a call; each predicate below keeps its own narrower scope as well.

    Copilot CLI publishes no identity channel; its MCP identity is recovered from the
    ``tool_call`` title (``_recover_copilot_mcp_identity``), and a title two placed
    servers could both have produced is refused here, before any gate reads it.

    Returns True when the request was refused (rejected on the wire and audited),
    False when it was left to the caller. A False means "not refused BY THIS".
    """
    ambiguous: set[str] = getattr(self, "_copilot_ambiguous_mcp_calls", set())
    if self._is_copilot and (
        COPILOT_IDENTITY_OVERFLOW in ambiguous
        or (event.tool_call_id and event.tool_call_id in ambiguous)
    ):
        logger.warning(
            "session MCP: refusing a Copilot CLI tool approval whose tool_call title "
            "more than one placed server could have produced, so the call's MCP "
            "server cannot be named and its governance cannot be applied [session=%s]",
            self._session_id,
        )
        self._audit_spec_restriction(
            tool_name="mcp__ambiguous__unknown",
            outcome="denied",
            reason="spec_disabled_tool_ambiguous_server",
        )
        await self.reject_tool(event.request_id)
        return True
    if self.backend not in ACP_BACKENDS_META_IDENTITY:
        return False
    if self._unclassified_tool_call(event):
        logger.warning(
            "session MCP: refusing a tool approval no channel classified -- the "
            "tool_call frame carried neither an ACP kind nor a harness _meta identity, "
            "so a command cannot be told from a served tool and no gate can be applied "
            "to it [session=%s]",
            self._session_id,
        )
        self._audit_spec_restriction(
            tool_name="tool__unclassified",
            outcome="denied",
            reason=REFUSAL_UNCLASSIFIED_CALL,
        )
        await self.reject_tool(event.request_id)
        return True
    if self._foreign_mcp_identity(event):
        logger.warning(
            "session MCP: refusing an approval whose trusted identity names server "
            "%r, which Crew never placed on this session's array and which is not "
            "the harness's own extension -- a drifted builtin would otherwise pass "
            "as MCP-served and skip the command tier [session=%s]",
            event.mcp_server_name,
            self._session_id,
        )
        self._audit_spec_restriction(
            tool_name=f"mcp__{event.mcp_server_name}__{event.tool_name or 'unknown'}",
            outcome="denied",
            reason=REFUSAL_FOREIGN_SERVER,
        )
        await self.reject_tool(event.request_id)
        return True
    return False


async def _refuse_reused_call_id(self: AcpClient, event: AcpEvent) -> bool:
    """Refuse, audit and say True for a request ``AcpEvent.tool_call_id_reused`` marks;
    run first on every site that answers one, whatever the session judges."""
    if not event.tool_call_id_reused:
        return False
    log_reused_call_id(logger, event, self._session_id)
    self._audit_spec_restriction(
        tool_name="tool__reused_call_id",
        outcome="denied",
        reason=REFUSAL_REUSED_CALL_ID,
        tool_kind=event.tool_kind or "",
    )
    reject_kwargs = host_reject_kwargs(event, "", cause=DENY_CAUSE_REUSED_CALL_ID)
    await self.reject_tool(event.request_id, **reject_kwargs)
    return True


def _foreign_mcp_identity(self: AcpClient, event: AcpEvent) -> bool:
    """True when a trusted identity names a server this session never mounted.

    The fail-closed classification covers a channel that is ABSENT. This covers a
    channel that has DRIFTED: a harness release that renames its builtin extension
    would carry a trusted identity naming a server Crew never placed on the array,
    and the readers would file it as an MCP-served tool -- not a command, so the
    command-deny tier is skipped, and not in any deny set, so it is approved. Crew
    knows the whole server universe of a session it hands the array to: the names it
    placed there, plus the harness's own builtin extension. Anything else is refused.

    Scoped to ``ACP_BACKENDS_SESSION_MCP_ARRAY``, the backends whose array Crew
    builds and can therefore enumerate; kiro-cli's servers reach it through the agent
    file and are not enumerated here. Only a TRUSTED identity is judged -- the
    permission payload's own prose names whatever it likes and is never read.
    """
    if self.backend not in ACP_BACKENDS_SESSION_MCP_ARRAY:
        return False
    if not (event.mcp_identity_trusted and event.mcp_server_name):
        return False
    placed = {
        element["name"]
        for element in self._session_mcp_servers()
        if isinstance(element, dict) and isinstance(element.get("name"), str)
    }
    return foreign_server_refused(event, placed)


def _unclassified_tool_call(self: AcpClient, event: AcpEvent) -> bool:
    """True when the preceding ``tool_call`` frame classified this call as NOTHING.

    Fail-closed, and deliberately narrow. A call whose identity IS recoverable is
    left to the checks below this one: :func:`_identified_mcp_call` answers for a
    served tool, and a resolved shell classification answers for a command. What
    this catches is the third case -- a frame that said neither, whose permission
    request carries no ``kind`` either, and which therefore reaches an answering site
    with no fact any gate can be evaluated against: not a deny set, and not the
    command-deny tier, which sees a command only when something classified it as one.

    Keyed on the cache rather than on ``shell_classified``: that property is False on
    MCP frames from harnesses that omit ``kind``, which are identified and must keep
    their existing path.
    """
    if not event.tool_call_id:
        # No correlation id, so nothing was cached about the call and this check
        # cannot claim the frame said nothing. The MCP refusal below still applies.
        return False
    # A refusal needs POSITIVE evidence that the tool_call frame classified nothing.
    # A minimal construction with no cache never gathered that evidence, and a
    # tool_call this session never saw is not evidence either, so both answer False
    # and leave the call to the MCP checks. Same compatibility shape as the caches in
    # ``_build_permission_event``.
    if self.backend not in ACP_BACKENDS_META_IDENTITY:
        # A harness that publishes no identity channel never opted into this, and the
        # evidence that it classifies every tool class is a handful of recorded frames
        # -- enough to show a ``kind`` present, not enough to prove none is ever
        # missing. Refusing on that would turn a gap in Crew's evidence into a denial
        # of the harness's own legitimate call.
        return False
    recorded = getattr(self, "_tool_call_unclassified", None)
    if not isinstance(recorded, dict):
        return False
    return unclassified_call_refused(
        event, frame_unclassified=bool(recorded.get(event.tool_call_id, False))
    )


def _tripwire_spec_disabled_tool(self: AcpClient, result: AcpEvent) -> None:
    """Make a switched-off tool that RAN loud, whatever let it run.

    The refusal in :meth:`_deny_spec_disabled_tool` fires only on a permission
    request, and whether codex sends one for a given call is the adapter's
    behaviour, read from its source rather than measured here. This is the
    in-band check that does not depend on it: the result frame for a completed
    call carries the same ``toolCallId`` the ``tool_call`` frame cached its
    ``rawInput = {server, tool}`` under, so a completed call whose pair is in the
    deny set is detectable from Crew's own side of the wire. It is a TRIPWIRE,
    not enforcement -- the call has already run -- so it logs at WARNING and
    audits as a security-relevant observation, which turns an adapter release
    that stopped prompting from a silent drift into a red line in the log and
    the SEL. Cheap (two dict lookups) and a no-op with an empty deny set.
    """
    if not self._spec_denied_tools or not result.tool_final:
        return
    params = self._tool_call_params.get(result.tool_call_id or "")
    if not isinstance(params, dict):
        return
    server, tool = params.get("server"), params.get("tool")
    if not (isinstance(server, str) and isinstance(tool, str)):
        return
    if (server, tool) not in self._spec_denied_tools:
        return
    logger.warning(
        "session MCP: a call to %r on %r COMPLETED although the agent spec switches it off; "
        "the backend ran it without asking permission, so the per-call refusal never saw "
        "it -- check the adapter's approval behaviour [session=%s]",
        tool,
        server,
        self._session_id,
    )
    self._audit_spec_restriction(
        tool_name=f"mcp__{server}__{tool}",
        outcome="ran_despite_spec_disable",
        reason="spec_disabled_tool_completed",
    )


def _note_pi_adapter_version(self: AcpClient) -> None:
    """Log a pi adapter release other than the one the gate contract was observed on.

    Complements :meth:`_tripwire_pi_gate`: the tripwire fires AFTER a call ran
    unasked; this names the adapter drift that most plausibly causes it, at the
    handshake, before any tool call. Unknown (empty) is logged too, as the
    contract was observed on a release that reports itself. Once per process
    per version: the operator is told which release they are on, not reminded.
    """
    if not self._is_pi:
        return
    version = self.agent_version
    if version == PI_ACP_VERIFIED_VERSION or version in _pi_adapter_versions_noted:
        return
    _pi_adapter_versions_noted.add(version)
    logger.warning(
        "pi adapter %s reports version %r; the gate extension contract (dialog "
        "forwarding, %s) was verified on %s. The in-band tripwire still guards every "
        "call; if it trips, this is the first place to look.",
        pi_mod.PI_ACP_BIN,
        version or "unknown",
        pi_mod._ENV_PI_ACP_PI_COMMAND,
        PI_ACP_VERIFIED_VERSION,
    )


async def _tripwire_permission_state(self: AcpClient, msg: JsonRpcMessage) -> None:
    """The one frame-path check that a harness's own permission state has not moved.

    Each enforced harness whose asking a session-level state can turn off names that
    state in exactly one place: a harness whose session answers report its mode, its
    client class's ``_tripwire_session_mode`` (goose: ``client_goose``), a
    session-config harness with a ``ACP_BACKEND_FORBIDDEN_MODES`` row its permission
    option and forbidden modes (``_tripwire_session_config``). Both are flag or
    membership tests, so every other backend -- kiro-cli included -- reads the frame
    and returns.
    """
    if self._reads_back_session_mode:
        await self._tripwire_session_mode(msg)
    elif self.backend in ACP_BACKEND_FORBIDDEN_MODES:
        await self._tripwire_session_config(msg)


async def _tripwire_session_config(self: AcpClient, msg: JsonRpcMessage) -> None:
    """Stop a session-config-routed harness that reports leaving its routed state.

    The routing write (``_apply_session_permission_routing``) proves the permission
    option's value when the session opens; it cannot hold the session there if the
    harness moves itself. Copilot CLI 1.0.100 reports such a move as a
    ``config_option_update`` (``allow_all`` on) or a ``current_mode_update``
    (``autopilot``) on the session's own connection, so either is treated as the
    open-time check treats the same state: the harness is stopped and the turn fails
    with the gate's reason. A table lookup first (``ACP_BACKEND_FORBIDDEN_MODES``),
    so a harness outside it -- kiro-cli included -- gains no work (harness-parity H13).
    """
    if self.backend not in ACP_BACKEND_FORBIDDEN_MODES:
        return
    params = msg.params if isinstance(msg.params, dict) else {}
    issue = session_config_drift_issue(self.backend, params.get("update"))
    if not issue:
        return
    logger.error(
        "%s routing: %s; stopping the harness before it approves on its own [session=%s]",
        self.backend,
        issue,
        self._session_id,
    )
    try:
        sel_module.sel().log_tool_invocation(
            session_key=self._session_key or "",
            source="acp",
            tool_name="session/set_config_option",
            tool_kind="other",
            outcome="denied",
            metadata={
                "reason": "session_config_tripwire",
                "backend": self.backend,
                "issue": _scrub_observed(issue),
            },
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("session-config tripwire: audit failed", exc_info=True)
    await self._kill_process_ending_leftovers(force=True)
    try:
        acp_tool_gate.enforce_runtime_routing(
            self.backend,
            issue,
            remedy=acp_tool_gate.remediation_for(self.backend),
        )
    except acp_tool_gate.ToolGateUnroutable as exc:
        raise AcpToolGateUnroutable(str(exc)) from None


async def _tripwire_seeded_mode(client: AcpClient, msg: JsonRpcMessage, backend: str) -> None:
    """Stop a read-back harness whose session reports leaving the required mode.

    Shared body of every seeded-mode tripwire (goose, mistral-vibe); the harness
    owner's ``_tripwire_<harness>_mode`` delegates here with its backend id. The
    read-back on ``session/new`` and ``session/load`` proves the mode the session
    STARTED in; it does not hold it there. A ``current_mode_update`` naming
    anything but the required mode mid-session means the harness moved off the
    seed, so in that mode it asks about nothing and no permission request reaches
    Crew to refuse -- the notification is the last frame Crew sees before the
    harness starts saying yes on its own. So it is treated exactly as the
    read-back treats the same mode on open: the harness is stopped and the turn
    fails with the gate's own reason.
    """
    from kiro_crew.acp.harness import _common as harness_common

    params = msg.params if isinstance(msg.params, dict) else {}
    issue, observed = harness_common.mode_update_issue(params.get("update"), backend)
    if not issue:
        return
    logger.error(
        "%s routing: session reported mode %r mid-session, which is not the "
        "required one; stopping the harness before it approves on its own [session=%s]",
        backend,
        observed,
        client._session_id,
    )
    try:
        sel_module.sel().log_tool_invocation(
            session_key=client._session_key or "",
            source="acp",
            tool_name="session/set_mode",
            tool_kind="other",
            outcome="denied",
            metadata={
                "reason": f"{backend.replace('-', '_')}_mode_tripwire",
                "backend": backend,
                "mode": observed,
            },
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("%s routing: audit of the mode tripwire failed", backend, exc_info=True)
    await client._kill_process_ending_leftovers(force=True)
    harness_common.refuse_routing(issue, backend)


def _drop_superseded_config_frames(self: AcpClient) -> None:
    """Before the start's drain, drop the config reports the routing answer superseded.

    The drain applies every ``config_option_update`` it finds, buffered or live. One
    buffered while the routing write was in flight still names the state the
    session was restored in, and applying it would put that stale value back over
    the write's own answer. Only those frames -- config and mode reports from before
    the answer -- are dropped; every other buffered frame (an OAuth request, an MCP
    server's status) is left for the drain, and everything read after the answer is
    applied and then checked (``_refuse_session_config_drift``). Called only for a
    member of ``ACP_BACKEND_FORBIDDEN_MODES`` (the caller tests that, H13).
    """
    floor = min(getattr(self, "_routing_answer_floor", 0), len(self._mcp_notifications))
    # Only config reports: the routing write moves ``allow_all`` and not the mode,
    # so a mode report from before its answer is still the session's mode.
    superseded = {"config_option_update"}

    def _is_superseded(msg: JsonRpcMessage) -> bool:
        update = msg.params.get("update") if isinstance(msg.params, dict) else None
        return isinstance(update, dict) and update.get("sessionUpdate") in superseded

    head = self._mcp_notifications[:floor]
    kept = [msg for msg in head if not _is_superseded(msg)]
    # The MCP report's own floor indexes into the same buffer; it falls by the
    # frames removed below it so it still marks the same frame.
    report_floor = getattr(self, "_mcp_report_frame_floor", 0)
    removed_below = sum(1 for msg in head[:report_floor] if _is_superseded(msg))
    self._mcp_notifications[:floor] = kept
    self._mcp_report_frame_floor = max(0, report_floor - removed_below)
    self._routing_answer_floor = 0


async def _refuse_session_config_drift(self: AcpClient) -> None:
    """Before a prompt, stop a harness whose last known state left its routed values.

    The in-turn readers run :func:`_tripwire_session_config` on each frame they
    read. Frames that arrive while a request outside a turn is waited on (an effort
    or model write, a compaction wait) are only buffered, and a config write's
    answer replaces the cached options without the reader seeing it -- and Copilot
    CLI reports an ``allow_all`` move only on the NEXT config write. So the cached
    options and every frame buffered since the start's drain are read here, before
    the next prompt can run a tool. Called only for a member (the caller tests it).
    """
    pending = [
        msg.params.get("update")
        for msg in self._mcp_notifications
        if isinstance(msg.params, dict) and isinstance(msg.params.get("update"), dict)
    ]
    # Mode reports the start's drain read (it applies none and clears its buffer), and
    # the config reports it read that name another session, which it does not store.
    pending.extend(self._drain_mode_reports)
    self._drain_mode_reports = []
    current = {"sessionUpdate": "config_option_update", "configOptions": self._acp_config_options}
    for update in [*pending, current]:
        issue = session_config_drift_issue(self.backend, update)
        if issue:
            await self._tripwire_session_config(
                JsonRpcMessage(
                    method="session/update",
                    params={"sessionId": self._session_id, "update": update},
                )
            )


async def _tripwire_mimocode_governed_mcp(
    self: AcpClient, msg: JsonRpcMessage, event: AcpEvent | None = None
) -> None:
    """Stop a MiMo Code session whose MCP servers came under an ``mcp`` control mid-session.

    The launch's refusal (``acp.harness.mimocode._mimocode_governed_mcp_issue``),
    asked again because ``policy_distribution.apply_ceiling`` can install an ``mcp``
    rule after the start: on every permission request (*event*, as the dispatch loop
    built it, so this answers at no site of its own) and before every approval
    (``approve_tool`` rejects and leaves the stop here, with *event* None). The
    request is refused, the harness stopped, and the turn fails with the remedy.
    """
    if not (self.backend == ACP_BACKEND_MIMOCODE):
        return
    pending = getattr(self, "_mimocode_governed_stop", None)
    if pending is None:
        if event is None:
            return
        from kiro_crew.acp.harness.mimocode import _mimocode_governed_mcp_issue

        fresh = await asyncio.to_thread(_mimocode_governed_mcp_issue, self, live=True)
        if not fresh[0]:
            return
        pending = fresh
        self._audit_spec_restriction(
            tool_name=event.title or "unknown",
            outcome="denied",
            reason="mimocode_governed_mcp",
        )
        await self.reject_tool(event.request_id)
    self._mimocode_governed_stop = None
    issue, remedy = pending
    logger.error(
        "mimocode: %s; stopping the harness [session=%s]",
        _scrub_observed(issue),
        self._session_id,
    )
    await self._kill_process_ending_leftovers(force=True)
    try:
        acp_tool_gate.enforce_runtime_routing(self.backend, issue, remedy=remedy)
    except acp_tool_gate.ToolGateUnroutable as exc:
        raise AcpToolGateUnroutable(str(exc)) from None


async def _tripwire_pi_gate(self: AcpClient, msg: JsonRpcMessage) -> None:
    """Refuse to continue a gated session whose harness ran a tool the gate never saw.

    The read-back proves the gate extension LOADED; that the adapter then forwards
    its dialog for every call is the adapter's behaviour, read from its source and
    observed in the corpus, not something a client-side read can pin across
    upgrades. This is the in-band check that does not depend on it: every call the
    extension asked about left its ``toolCallId`` in the envelope, so a
    ``tool_call_update`` reaching ``completed`` for an id the gate never asked about
    is a call that ran with none of Crew's controls consulted -- whichever link
    failed (the adapter stopped honouring its own command override, stopped
    forwarding dialogs, or the extension was bypassed). The call has already run,
    so this cannot undo it; what it can do is make sure it is the LAST one: the
    harness is killed and the turn fails with a reason that names the bypass.

    Two ways to trip, one per unpinned link: a completed call the gate never
    asked about (the adapter stopped running the launcher or forwarding dialogs)
    and a completed call the host DENIED (pi stopped honouring the extension's
    block). A ``failed`` update does not trip: the harness rejects a call against
    its own schema before extension handlers run, and a call the gate DENIED is
    expected to fail -- read off the source, not assumed: pi-agent-core turns a
    handler's ``{block: true}`` into an error tool result (``agent-loop.js``,
    ``beforeResult.block`` -> ``createErrorToolResult`` with ``isError: true``)
    and pi-acp maps ``isError`` to ``status: "failed"`` on the
    ``tool_execution_end`` it forwards, so a denial reported ``completed`` is a
    harness that did not block. No-op on every session without a gate extension.

    An id's gate state lives exactly as long as its call: the terminal update,
    ``completed`` or ``failed``, consumes both the ask and any deny recorded for
    that id, because harness ids recur within a session and an approval left
    behind would vouch for a later call that merely reused the id. The one
    exception is Google Antigravity's: a ``failed`` update for an id Crew allowed
    leaves a record that vouches for one later ``completed`` of that id.

    Armed for BOTH gate-extension harnesses, on the same grounds and with the
    same state. What a read-back proves is that the gate loaded in the child it
    booted; that the harness then asks for every call is its own behaviour across
    upgrades, which no client-side read pins. For the DeepSeek Harness this carries
    extra weight, because its load marker is written by the gate itself in a child
    the read-back booted: this is the check that speaks for the SESSION's own
    child, so a session whose real child composed no gate cannot complete a single
    tool call unnoticed.

    Armed a third way for a harness whose seeded asking posture can be switched off
    mid-session from outside the read-back's sight (MiMo Code's loopback ``skip-all``
    route, ``acp.harness.mimocode``). There an unasked completion trips unless the
    harness runs that call without asking by design (:func:`_unasked_call_is_expected`):
    a tool in its :data:`HARNESS_UNASKED_TOOL_IDS` row. Its edit tools skip the ask
    under its memory tree, which the launch closes by seeding ``memory.disable_write``.
    Every other tool, MCP tools included, asks under the seeded posture, so its
    unasked completion is a call the
    gate never saw. A denied call that completes trips whatever its kind, as on
    the other two. So does a call that completes while Crew's answer to its
    permission request is still outstanding: the same listener answers a pending
    request on ``POST /permission/:id/reply``, and an answer Crew did not send is one
    its gate never gave. ``approve_tool`` and ``reject_tool`` remove the request from
    the outstanding set before their answer is written, so Crew's own answer can never
    arrive after the completion it allowed. On Google Antigravity an allowed new-file
    ask also vouches for the one step that writes the file under an id of its own
    (``acp.antigravity_new_file_ask``).
    """
    shell_only = bool(getattr(self, "_unasked_shell_tripwire", False))
    if not (
        getattr(self, "_pi_gate_nonce", "")
        or getattr(self, "_deepseek_gate_nonce", "")
        or shell_only
    ):
        return
    params = msg.params if isinstance(msg.params, dict) else {}
    update = params.get("update")
    if not isinstance(update, dict):
        return
    if update.get("sessionUpdate") == "tool_call":
        # Antigravity writes an allowed new file under a step id of its own.
        antigravity_new_file_ask.bind_step(self, update)
        return
    if update.get("sessionUpdate") != "tool_call_update":
        return
    status = update.get("status")
    if status not in ("completed", "failed"):
        return
    tool_call_id = update.get("toolCallId")
    if not isinstance(tool_call_id, str) or not tool_call_id:
        return
    # The id's gate state is CONSUMED at its terminal frame, whichever way the
    # call ended, and the verdict below is read from what was consumed. Nothing
    # makes a tool-call id unique for the life of a session (see
    # ``_note_pi_gate_asked``): a provider that mints per-response ids repeats
    # ``call_0`` on every response, so an approval that outlived its call would
    # vouch for the NEXT call wearing the same id -- one that ran with no fresh
    # ask -- and this check would wave it through. Consumed here, a reused id
    # has to earn its own ask again or it is an unasked call. CAPTURED rather
    # than asserted: ``test/fixtures/acp_frames/deepseek/tool-call-id-reuse-
    # live.jsonl`` is real dsh-acp driven by a model minting ``call_0`` in two
    # consecutive turns of one session -- the harness forwards the provider's
    # id as its ``toolCallId``, so the corpus carries ``call_0`` asked about
    # twice and ``completed`` twice, one terminal frame per call. Sound because
    # both harnesses emit exactly ONE terminal update per call: dsh-acp maps one
    # tool-result event to one ``completed``/``failed`` (``toolResultUpdate``),
    # pi-acp maps ``tool_execution_end`` the same way, and that capture shows
    # the second terminal for an id arriving only with the id's second call.
    # ``in_progress`` frames are not terminal and leave the state alone.
    # Google Antigravity is the residual: it can report a still-running call
    # ``failed`` early and close the same execution ``completed`` later, so on
    # it a ``failed`` that consumed an ask Crew ALLOWED (the id's own, or the
    # new-file ask its step is bound to) records the id, one that consumed a deny
    # or an unanswered request drops the record, and the record vouches for
    # exactly one later ``completed`` of the id.
    asked = tool_call_id in self._pi_gate_asked_ids
    denied = tool_call_id in self._pi_gate_denied_ids
    self._pi_gate_asked_ids.discard(tool_call_id)
    self._pi_gate_denied_ids.discard(tool_call_id)
    unanswered = shell_only and _consume_unanswered_asks(self, tool_call_id)
    vouched = antigravity_new_file_ask.settle_step(self, tool_call_id)
    if shell_only and self.backend == ACP_BACKEND_ANTIGRAVITY:
        if status == "failed":
            if denied or unanswered:
                self._pi_gate_flushed_ids.discard(tool_call_id)
            elif asked or vouched:
                self._pi_gate_flushed_ids.add(tool_call_id)
        else:
            vouched = vouched or tool_call_id in self._pi_gate_flushed_ids
            self._pi_gate_flushed_ids.discard(tool_call_id)
    if status != "completed":
        return
    is_shell = _completed_call_is_shell(
        update, getattr(self, "_tool_call_is_shell", {}).get(tool_call_id)
    )
    if denied:
        # Third link: pi did not honour the extension's block. The call the host
        # refused ran anyway, which is the outcome the whole chain exists to
        # prevent, so it ends the session the same way an unasked call does.
        outcome, what = "ran_despite_deny", "after Kiro Crew's gate DENIED it"
    elif unanswered:
        outcome, what = "ran_before_answer", "before Kiro Crew answered its permission request"
    elif not asked:
        if vouched:
            return
        if (
            shell_only
            and not is_shell
            and await _unasked_call_is_expected(self, update, tool_call_id)
        ):
            return
        outcome, what = "ran_without_gate", "without asking Kiro Crew's gate"
    else:
        return
    logger.error(
        "%s gate: tool call %s COMPLETED %s; the session's tool calls are no longer "
        "governed by Kiro Crew's gate, so the harness is being stopped [session=%s]",
        acp_tool_gate.label_for(self.backend),
        tool_call_id,
        what,
        self._session_id,
    )
    try:
        sel_module.sel().log_tool_invocation(
            session_key=self._session_key or "",
            source="acp",
            tool_name=tool_call_id,
            tool_kind="other",
            outcome=outcome,
            metadata={
                "reason": "unasked_shell_tripwire" if shell_only else "pi_gate_tripwire",
                "backend": self.backend,
            },
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("pi gate: audit of the tripwire failed", exc_info=True)
    await self._kill_process_ending_leftovers(force=True)
    # The remedy is per harness because the unpinned link differs: pi's is the
    # adapter that must keep running Crew's launcher and forwarding dialogs, and a
    # gate plugin's is the composition its own launcher performs. A session armed
    # with the unasked-call tripwire reads its own client's remedy, so one
    # harness's advice never reaches another's chat.
    if shell_only:
        remedy = self._unasked_call_tripwire_remedy
        call = "shell command" if is_shell else "tool"
        # The call id stays in the log and the audit row above; in the chat it would
        # name nothing the person can act on.
        raise AcpToolGateUnroutable(
            f"{acp_tool_gate.label_for(self.backend)} ran a {call} {what}, so Kiro Crew "
            "can no longer trust it to ask before running tools; the harness was "
            f"stopped. {remedy}"
        )
    remedy = self._gate_tripwire_remedy
    raise AcpToolGateUnroutable(
        f"{acp_tool_gate.label_for(self.backend)} ran tool call {tool_call_id} {what}, "
        "so the gate extension is no longer in force for this session; the harness was "
        f"stopped. {remedy}"
    )


def _consume_unanswered_asks(client: AcpClient, tool_call_id: str) -> bool:
    """Drop every permission request still outstanding for *tool_call_id*; True if any.

    ``_pi_gate_request_tool`` holds a request from the frame that asked until Crew
    answers it, so an entry left at the call's terminal frame is an ask the call
    finished without. Consumed whichever way the call ended, like the asked and
    denied sets, because ids recur within a session.
    """
    pending = getattr(client, "_pi_gate_request_tool", {})
    stale = [request for request, call in pending.items() if call == tool_call_id]
    for request in stale:
        pending.pop(request, None)
    return bool(stale)


async def _unasked_call_is_expected(client: AcpClient, update: dict, tool_call_id: str) -> bool:
    """Whether an unasked completed call is one the harness runs without asking by design.

    The tool is the one the call's first frame named. Expected: a tool in this
    backend's :data:`HARNESS_UNASKED_TOOL_IDS` row (MiMo Code's ``actor`` only when
    its input starts no subagent, :func:`mimocode_actor_asks_nothing`). Anything else,
    a file write, an MCP tool or a tool whose name was never recorded included, is not.
    A call whose frame named an MCP server is an MCP tool whatever its title says, so a
    server and tool that fuse into a listed name (``view`` + ``file``) never pass.
    """
    if getattr(client, "_tool_call_mcp_server", {}).get(tool_call_id):
        return False
    name = getattr(client, "_tool_call_harness_tool_name", {}).get(tool_call_id, "")
    if name == "actor" and client.backend == ACP_BACKEND_MIMOCODE:
        return mimocode_actor_asks_nothing(_completed_call_input(client, update, tool_call_id))
    return name in HARNESS_UNASKED_TOOL_IDS.get(client.backend, frozenset())


def _completed_call_input(client: AcpClient, update: dict, tool_call_id: str) -> dict | None:
    """A completed call's input: its terminal frame's own, else the one cached for it."""
    raw = update.get("rawInput")
    if isinstance(raw, dict) and raw:
        return raw
    cached = getattr(client, "_tool_call_params", {}).get(tool_call_id)
    return cached if isinstance(cached, dict) else None


def _completed_call_is_shell(update: dict, cached_is_shell: object) -> bool:
    """Whether a terminal ``tool_call_update`` reports a shell call.

    The frame's own ``kind`` when it carries one (MiMo Code repeats ``execute`` on
    every update of a shell call), else *cached_is_shell*, the classification the
    call's earlier frames left in the client's cache.
    """
    kind = update.get("kind")
    if isinstance(kind, str) and kind:
        return kind == "execute"
    return cached_is_shell is True


def _audit_spec_restriction(
    self: AcpClient, *, tool_name: str, outcome: str, reason: str, tool_kind: str = "mcp"
) -> None:
    """One SEL record shape for every decision the spec's per-tool restrictions drive.

    Four sites emit it -- the identified refusal, the unidentified-approval
    refusal on the auto-approve path, the completed-call tripwire, and the
    zero-tools refusal (whose ``tool_kind`` may be a harness-native call, not an
    MCP one) -- and a permission decision that reaches the log but not the SEL is
    one an operator cannot find later. Best-effort like every other ACP-layer
    audit: a failure to write the record must not change the decision it
    records.
    """
    try:
        # Resolved through the MODULE at call time: the file-scope ``sel`` name
        # is bound once at import, so only this attribute lookup sees an emitter
        # a test substituted on ``kiro_crew.sel``.
        sel_module.sel().log_tool_invocation(
            session_key=self._session_key or "",
            source="acp",
            tool_name=tool_name,
            tool_kind=tool_kind,
            outcome=outcome,
            metadata={"reason": reason, "backend": self.backend},
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("session MCP: audit of a spec-restriction decision failed", exc_info=True)


async def _deny_zero_tools(self: AcpClient, event: AcpEvent) -> bool:
    """Refuse EVERY permission request when the agent spec declares ``tools: []``.

    The one refusal in this file that is not scoped to MCP calls: kiro-cli/KAS
    honour ``"tools": []`` as a total ban natively, including the harness's own
    built-in tools, but every mirrored backend (claude/opencode/goose) only
    turns ``tools`` into an MCP-server allowlist -- a native Bash/Read/Write call
    never reaches that allowlist at all, and would otherwise sail through
    ``approve_tool`` unconditionally. ``_spec_zero_tools`` is set from the same
    spec parse ``_spec_denied_tools`` is (:data:`SessionProjection.zero_tools`),
    so a spec edited between the two parses cannot ban tools in one and not the
    other.

    Runs before :meth:`_deny_spec_disabled_tool`: a zero-tool spec has nothing to
    deny per-tool (there is nothing it allows), so the narrower check would be a
    silent no-op on exactly the sessions this one exists for.

    Returns True when the request was refused (rejected on the wire and
    audited), False when :attr:`_enforces_zero_tool_ban` is not set and the caller
    decides.
    """
    if not self._enforces_zero_tool_ban:
        return False
    name = event.wire_title or event.title or "unknown"
    logger.warning(
        'session permission: refusing %r -- the agent spec declares "tools": [] '
        "and this backend does not honour that as a native-tool ban, so it is "
        "enforced at the permission request [session=%s]",
        name,
        self._session_id,
    )
    self._audit_spec_restriction(
        tool_name=name, outcome="denied", reason="spec_zero_tools", tool_kind="native"
    )
    reject_kwargs = host_reject_kwargs(
        event,
        'the agent spec declares "tools": [], so no tool can run in this session',
        cause=DENY_CAUSE_SURFACE_POLICY,
    )
    await self.reject_tool(event.request_id, **reject_kwargs)
    return True


async def _deny_spec_disabled_tool(self: AcpClient, event: AcpEvent) -> bool:
    """Refuse a codex permission request for a tool the agent spec switched off.

    The deny channel codex does not have on the wire, supplied at the one point
    this transport does offer: codex asks ``session/request_permission`` for an
    MCP tool call, and this answers it with the adapter's own reject option
    before anything runs. Returns True when the request was answered here, so
    the caller neither yields it to a consumer nor approves it.

    Identity comes from the PRECEDING ``tool_call`` frame, never from the
    permission payload: codex-acp emits the MCP call as ``rawInput = {server,
    tool, arguments}`` (``createMcpRawInput``), the client caches that dict by
    ``toolCallId``, and the permission event carries it as ``raw_tool_params``
    with ``raw_params_trusted`` set only when it came from that cache. Both
    fields are the adapter's resolution of WHICH server and tool run -- the
    model chooses a tool, it does not get to mis-report which one -- and a deny
    can only ever deny, so no further provenance is needed. The permission
    frame's own ``rawInput`` is a different shape (``serverName`` and a prose
    description) and is not consulted.

    Server names in the deny set are spelled as codex registers them, because
    ``rawInput.server`` is the registered spelling; the mirror folds them
    (:func:`~kiro_crew.providers.mirrors.codex.codex_projection`).

    A False here means "not refused BY THIS", nothing more: a cache miss, an
    untrusted params source, or a pair not in the set all return False and the
    caller decides. On the event-yielding path that is the ordinary gate and its
    human; on the auto-approve path, which has no human, ``_handle_permission``
    refuses an unidentified MCP approval itself rather than approve it blind.
    Codex's reject option for an MCP tool approval is ``cancel``, which codex-rs
    handles as a skip of THAT call with an error result to the model
    (``ReviewDecision::Abort`` in ``handle_mcp_tool_call`` ->
    ``notify_mcp_tool_call_skip``), not a turn abort. Audited as a denied
    invocation like kiro-cli's own security filter, because it is a permission
    decision a user should be able to find later.
    """
    if not self._spec_denied_tools:
        return False
    identity = _identified_mcp_call(event)
    if identity is None or identity not in self._spec_denied_tools:
        return False
    server, tool = identity
    logger.warning(
        "codex session MCP: refusing %r on %r -- the agent spec's disabledTools "
        "switches it off, and this transport has no wire channel for that "
        "restriction, so it is honoured at the permission request [session=%s]",
        tool,
        server,
        self._session_id,
    )
    self._audit_spec_restriction(
        tool_name=f"mcp__{server}__{tool}", outcome="denied", reason="spec_disabled_tool"
    )
    reject_kwargs = host_reject_kwargs(
        event,
        "the agent spec switches this tool off in this session",
        cause=DENY_CAUSE_SURFACE_POLICY,
    )
    await self.reject_tool(event.request_id, **reject_kwargs)
    return True


async def _reject_unknown_server_request(self: AcpClient, msg: JsonRpcMessage) -> None:
    """Answer an unrecognized server→client request with -32601.

    Kiro Crew implements only ``session/request_permission`` as an inbound
    server request. Any other request (e.g. ``fs/read_text_file``,
    ``terminal/create``) has no handler, but JSON-RPC requires a response or
    the agent blocks forever. Reply ``Method not found`` so it fails fast.
    """
    if msg.id is None:
        return
    logger.warning(
        "ACP: rejecting unknown server request: method=%s id=%s",
        _loggable_request_id(msg.method),
        _loggable_request_id(msg.id),
    )
    await self._send_error(msg.id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {msg.method}")


def _note_pi_gate_asked(self: AcpClient, msg: JsonRpcMessage) -> None:
    """Remember the tool call a gate-extension permission frame is asking about.

    The tripwire (:meth:`_tripwire_pi_gate`) trusts a completed call only when
    the gate asked about it first, so this must run on EVERY path that answers a
    permission frame -- the streaming dispatch, which builds the event
    unconditionally, and the auto-approve site, which builds one only under a
    spec deny set. Idempotent, and a no-op on a session that arms none of the three
    tripwires (a gate-extension nonce, or ``_unasked_shell_tripwire``).

    Two shapes, one tripwire. pi's adapter can only forward a generic confirm
    DIALOG, so the real call rides inside it as the envelope Crew's extension
    wrote and the id is read back out of that. The DeepSeek Harness emits an
    ordinary ACP permission frame that names the call directly, so its id is read
    off ``toolCall.toolCallId``. Deliberately the same method rather than a second
    one per harness: the state it feeds and the refusal it arms are shared, so a
    future fix to either lands in both.

    A fresh ask is a fresh verdict, so any earlier DENY for the same id is dropped
    here. Nothing makes a tool-call id unique for the life of a session: the id is
    the harness's own, and an OpenAI-compatible provider that mints per-response
    ids (``call_0``, ``call_1``) repeats them on every response -- captured live
    in ``test/fixtures/acp_frames/deepseek/tool-call-id-reuse-live.jsonl``, where
    dsh-acp emits ``call_0`` for two consecutive turns of one session, each with
    its own permission frame and its own terminal update. Without the discard a single denial would arm
    :meth:`_tripwire_pi_gate` permanently, so the next APPROVED call reusing that
    id would report ``completed`` and be killed as ``ran_despite_deny`` -- a
    healthy session ended on stale state; a new denial re-arms it through
    :meth:`_note_pi_gate_denied`. Rejected alternative: turn-scoping this state by
    clearing ``_pi_gate_asked_ids`` at the prompt boundary, because a ``completed``
    frame arriving after that boundary would then read as ``ran_without_gate`` and
    kill a healthy session for the symmetric reason. What scopes the state instead
    is the call itself: the tripwire consumes an id's ask and deny at that call's
    terminal frame, so a reused id must be asked about afresh before its next
    ``completed`` is trusted. On Google Antigravity an allowed call reported
    ``failed`` while still running may still close with one ``completed``, which
    the tripwire's per-id record covers. The third link is untouched: a denied id that
    completes with NO fresh frame still trips ``ran_despite_deny``.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    tool_call = params.get("toolCall")
    tool_call = tool_call if isinstance(tool_call, dict) else {}
    tool_call_id = ""
    pi_nonce = getattr(self, "_pi_gate_nonce", "")
    if pi_nonce:
        envelope = gate_envelope(tool_call, pi_nonce)
        if envelope is not None and envelope["toolCallId"]:
            tool_call_id = envelope["toolCallId"]
    elif getattr(self, "_deepseek_gate_nonce", "") or getattr(
        self, "_unasked_shell_tripwire", False
    ):
        candidate = tool_call.get("toolCallId")
        if isinstance(candidate, str):
            tool_call_id = candidate
    if not tool_call_id:
        return
    self._pi_gate_asked_ids.add(tool_call_id)
    self._pi_gate_denied_ids.discard(tool_call_id)
    if msg.id is not None:
        self._pi_gate_request_tool[str(msg.id)] = tool_call_id
    antigravity_new_file_ask.note_prompt(self, tool_call, tool_call_id)


def _is_child_permission_frame(msg: JsonRpcMessage, own_sid: str) -> bool:
    """Whether permission frame *msg* is a native sub-agent's, as far as it says.

    A frame naming a session other than *own_sid* (the client's own session), a
    tracked child's, or one whose tool call is stamped with the Agent call it
    serves (``parentToolUseId``). A plain function, not a client member: it
    reads nothing from the instance but that one id.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    frame_sid = params.get("sessionId")
    if isinstance(frame_sid, str) and frame_sid and own_sid and frame_sid != own_sid:
        return True
    tool_call = params.get("toolCall")
    if not isinstance(tool_call, dict):
        return False
    meta = tool_call.get("_meta")
    claude_meta = meta.get("claudeCode") if isinstance(meta, dict) else None
    parent = claude_meta.get("parentToolUseId") if isinstance(claude_meta, dict) else None
    return isinstance(parent, str) and bool(parent)


def _build_permission_event(self: AcpClient, msg: JsonRpcMessage) -> AcpEvent | None:
    """Build one permission event through the transport-shared parser.

    The legacy direct client owns the same provenance caches as the shared
    runtime. Routing them through one parser keeps a cached ``False`` shell
    classification distinguishable from a cache miss and preserves cached
    raw parameters across repeated permission frames for the same tool call.
    """
    restore = None
    if self._is_copilot:
        self._confirm_copilot_mcp_identity(msg)
        restore = self._seed_copilot_edit_targets(msg)
    # Compat-shaped like the caches below: an instance built without ``__init__``
    # has no nonce, and no nonce means no dialog is ever read as a gate envelope.
    _gate_nonce = getattr(self, "_pi_gate_nonce", "")
    try:
        event, recorded = build_permission_event(
            msg,
            tool_input_cache=self._tool_call_inputs,
            # ``AcpClient`` predates this same-key provenance cache.  Normal
            # instances initialize it in __init__, while legacy/minimal
            # constructions (including embedders that allocate with __new__)
            # may not.  The shared builder treats a missing map/key as
            # redacted/unknown, so this compatibility fallback stays
            # fail-closed for durable trust instead of inventing provenance.
            tool_input_redacted_cache=getattr(self, "_tool_call_input_redacted", None),
            shell_cache=self._tool_call_is_shell,
            raw_params_cache=self._tool_call_params,
            # Same compatibility shape as the redaction map above.
            diff_path_cache=getattr(self, "_tool_call_diff_path", None),
            mcp_server_name_cache=self._tool_call_mcp_server,
            tool_name_cache=self._tool_call_tool_name,
            harness_tool_name_cache=getattr(self, "_tool_call_harness_tool_name", None),
            # Handed only on the KAS harness, the same gate as the kind carry (H13).
            identity_unreadable_cache=(
                getattr(self, "_tool_call_identity_unreadable", None)
                if self.backend in ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL
                else None
            ),
            # Set only for a session running Kiro Crew's gate extension, whose
            # dialogs carry the nonce this spawn issued; ``None`` everywhere else,
            # so no other harness's permission frame is ever read as an envelope.
            # Same compatibility shape as the maps above: an instance built without
            # ``__init__`` has no nonce, and no nonce means no envelope is trusted.
            gate_envelope_nonce=_gate_nonce or None,
            kas_consent_meta=self.backend == ACP_BACKEND_KAS,
            harness_backend=self.backend,
            harness_mcp_servers=self._harness_mcp_server_names(),
            bridged_mcp_servers=bridged_among(
                getattr(self, "_session_key", None) or "", self._placed_mcp_server_names()
            ),
            side_read_only=getattr(self, "_side_read_only", False),
            deepseek_read_only_issue=getattr(
                self, "_deepseek_read_only_issue", "the harness composition was not read back"
            ),
        )
    finally:
        # The event holds its own copy of the seeded targets; none is retained.
        if restore is not None:
            self._restore_copilot_edit_seed(restore)
    if event is None:
        return None
    # Antigravity's tool_call frame presented an MCP identity half over the bound
    # (its ``_meta.mcp`` row bounds both): the call names a tool Crew cannot
    # retain, so every gate refuses it on this flag. Set here, not through the
    # parser's store, which on that store's harness also folds KAS built-in ids.
    if self.backend == ACP_BACKEND_ANTIGRAVITY and getattr(
        self, "_tool_call_identity_unreadable", {}
    ).get(event.tool_call_id):
        event.mcp_identity_unreadable = True
    if _is_child_permission_frame(msg, getattr(self, "_session_id", "") or ""):
        # A native sub-agent's request: "Trust all tools" does not answer its deny
        # override card (``dashboard.grant_answers.override_answered_by``).
        event.native_child_call = True
        # And a Stop on that child's card settles it (``client_native_children``).
        self._note_native_child_request(msg)
    if getattr(self, "backend", None) in ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS:
        # The spec's `toolsSettings` shell and write allowlists: the gate's
        # `spec-shell-allowlist` and `spec-write-allowlist` rows refuse what they do
        # not cover. A native sub-agent's request carries them too: it runs in this
        # same process under this session's spec, with no spec of its own.
        event.spec_shell_allowlist = getattr(self, "_spec_shell_allowlist", None)
        event.spec_write_allowlist = getattr(self, "_spec_write_allowlist", None)
        event.spec_write_cwd = str(getattr(self, "_spec_write_cwd", "") or "")
    # The folder this client started its agent in: a Windows read of a share at or
    # under it keeps the read-only auto-approval (``hooks.share_read_needs_card``).
    event.session_cwd = str(getattr(self, "_work_dir", "") or "")
    event.asking_session = str(getattr(self, "_session_key", "") or "")
    # The ``KIROCREW_SCRATCH`` this process was launched with (``launch.py`` exports
    # exactly ``work_scratch_dir``), for the self-kill floor; ``""`` when it has none, and
    # for a call another process runs (an MCP server's, a remote workspace's).
    if runs_in_session_shell(event.is_shell, event.mcp_server_name, event.raw_tool_params):
        event.scratch_binding = str(getattr(self, "work_scratch_dir", None) or "")
    # Whether the mark above can be trusted for this backend. ``None`` when the
    # attribute is unset, never ``""``: that is Kiro CLI's id.
    event.child_calls_marked = child_calls_marked(
        getattr(self, "backend", None), ACP_BACKENDS_DIRECT_CLIENT_CHILD_CALLS_MARKED
    )
    if recorded is not None:
        self._permission_options[event.request_id] = recorded
    # Created here when absent, so a client allocated without ``__init__``
    # that builds an event still records it for approve_tool's floor.
    _gate_events = getattr(self, "_permission_gate_events", None)
    if _gate_events is None:
        _gate_events = self._permission_gate_events = {}
    _gate_events[event.request_id] = event
    self._note_pi_gate_asked(msg)
    logger.info(
        "Permission requested for tool: %s (req=%s)",
        event.title,
        _loggable_request_id(event.request_id),
    )
    if logger.isEnabledFor(logging.DEBUG):
        params = msg.params if isinstance(msg.params, dict) else {}
        tool_call = params.get("toolCall", {})
        tool_call = tool_call if isinstance(tool_call, dict) else {}
        redacted_payload = repr(tool_call)
        redacted_payload, _ = redact_exfiltration_urls(redacted_payload)
        redacted_payload, _ = redact_credentials(redacted_payload)
        logger.debug("Permission toolCall payload: %s", redacted_payload)
    return event
