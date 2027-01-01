"""Tool-permission policy a dashboard turn applies to a request, and the permission arm's own
answers (``_on_permission_request``): the hooks, the trust reads, the grants and auto-approve."""

from __future__ import annotations

import asyncio
import functools
import time
from typing import TYPE_CHECKING, Any, Literal

from kiro_crew.agent_sdk.spec_hooks import post_tool_identity, spec_keys_notice
from kiro_crew.dashboard.chat_utils import _broadcast_auto_tool, open_construct_at_end
from kiro_crew.dashboard.crew_api_app_turn import grant_of as _grant_of
from kiro_crew.dashboard.crew_api_unattended import gate_fails_closed
from kiro_crew.dashboard.deny_override import (
    DenyOverrideOffer,
    as_it_came,
    client_accepts_deny_waivers,
    override_offer_scoped,
    slot_deny_waivers,
    slot_takes_chat_mode,
)
from kiro_crew.dashboard.grant_answers import (
    note_grant_approved_call,
    on_trust,
    override_answered_by,
    takes_answers,
    turn_grant,
)
from kiro_crew.deny_notice import REFUSED_TURN_RESUME_MAX
from kiro_crew.executors import run_in_tool_gate_pool
from kiro_crew.hook_output import keep_post_tool_input
from kiro_crew.hooks import (
    GOVERNANCE_UNEVALUATED,
    HOOK_EVENT_PRE_TOOL_USE,
    TOOL_ALLOW,
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    ToolHookResult,
    approver_present,
    hook_gate_kwargs,
    hook_tool_input,
    identity_grant_covers_child,
    reads_unfamiliar_share,
    unattended_turn,
    uncounted_gate,
)
from kiro_crew.name_grant import log_decline, shell_command_for_event, should_log_decline

# Kept on the runner facade's surface (its base-name contract); the refusal label
# is now chosen by ``_audit_approve_refused`` through ``batch_guard.refusal_outcome``.
from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR  # noqa: F401
from kiro_crew.security.deny_waiver import deny_key_description
from kiro_crew.security.readonly_bash import command_invokes_git, is_read_only_bash
from kiro_crew.tool_gate_busy import hook_gate_busy
from kiro_crew.tool_row_prefix import tool_row
from kiro_crew.trust_patterns import (
    GrantEnded,
    approval_command,
)
from kiro_crew.trust_patterns import extract_bash_command as _extract_bash_command
from kiro_crew.trust_patterns import live_trusted_patterns as _live_trusted_patterns
from kiro_crew.trust_patterns import (
    path_trust_target,
    path_trust_unresolved,
)
from kiro_crew.trust_patterns import redirect_outside_grant as _redirect_outside_grant
from kiro_crew.trust_patterns import timed_grant_deadline as _timed_grant_deadline

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        Refusal,
        _matches_trusted_pattern,
        _name_grant_refusal_off_loop,
        _validate_tool_name,
        capabilities_of,
        is_claude_backend_name,
        logger,
        read_effective_agent,
        redact_credentials,
        redact_exfiltration_urls,
        safety_override,
        sel,
    )
    from kiro_crew.dashboard.chat_turn.cron_fork_offer import _cron_fork_offer_meta
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _redact_display_text,
        _reject_attributed,
        _reject_hook_blocked,
        _reject_hook_error,
        _reject_invalid_tool,
        _steer_policy_notice,
    )
    from kiro_crew.dashboard.chat_turn.grant_override import _answer_override_by_grant
    from kiro_crew.dashboard.chat_turn.host_refusals import _take_over_refusal
    from kiro_crew.dashboard.chat_turn.native_cards import _safe_native_crew_debug_title
    from kiro_crew.dashboard.chat_turn.override_card import (
        _note_deny_kind,
        _note_held_kinds,
        _override_waivers,
    )
    from kiro_crew.dashboard.chat_turn.own_child_lineage import (
        _conductor_own_child_verbs_enabled,
        _vouched_creator_of,
    )
    from kiro_crew.dashboard.chat_turn.pre_tool_gate import (
        _lesson_triggers_advise,
        _pre_tool_hooks_refused,
        _steer_pre_tool_hook_notes,
    )
    from kiro_crew.dashboard.chat_turn.tool_rows import _tcid_identity_key, _tool_meta
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _wt_note_approved
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _cut_segment
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _fire
    from kiro_crew.trust_patterns import GrantDeadline


def _audit_approve_refused(turn: _ChatTurn, sel: Any, event: Any) -> None:
    """Record the SEL row for an auto-approve that ``approve_tool`` answered ``False``.

    The transport floor and the batch write guard both answer a refusal with
    ``False``; ``client.take_batch_refusal`` tells the two apart (it is taken once),
    so the row says batch guard when the guard refused and transport floor otherwise.
    A guard refusal on a backend with no refusal steer (claude, codex) reached its
    model as a user's refusal, so it is taken over as a host refusal is
    (:func:`_take_over_refusal`) and the refusal recovery carries its reason. A
    sub-agent's call is not the lead's to send again, so it is not taken over.
    """
    from kiro_crew import agent_sdk

    reason = agent_sdk.take_batch_guard_refusal(turn.client, event.request_id)
    outcome, metadata = agent_sdk.batch_guard_refusal_outcome(reason)
    sel().log_tool_invocation(
        session_key=turn.session_key,
        agent=turn.slot.agent or "kirocrew",
        source="dashboard",
        tool_name=_redact_display_text(event.title),
        tool_kind=event.tool_kind,
        outcome=outcome,
        request_id=event.request_id,
        **({"metadata": metadata} if metadata else {}),
    )
    if reason is None or not metadata or getattr(turn.client, "supports_refusal_steer", False):
        return
    if event.sub_session_id or getattr(event, "native_child_call", False):
        return
    owed = turn.slot._refusal_recovery_depth < REFUSED_TURN_RESUME_MAX
    _take_over_refusal(turn, event.title, reason, metadata["cause"], owed=owed)


def _pre_tool_hooks_should_block(pre_hook_results: Any) -> bool:
    """Deny-by-default for unexpected hook output, plus explicit BLOCKED:.

    PreToolUse script hooks return a list of strings (each either a
    stdout-injection string or a 'BLOCKED:<name>:<reason>' marker emitted
    by ``_fire`` when a hook exits 2). This helper returns True when the
    auto-approve path must reject the tool: anything that's not a list of
    strings is treated as suspicious (deny-by-default), and any
    BLOCKED:-prefixed string blocks. An empty list is the documented
    pass-through contract (no hooks registered, or all registered hooks
    exited 0 with no stdout) and returns False.
    """
    if pre_hook_results is None or not isinstance(pre_hook_results, list):
        return True
    return any(not isinstance(r, str) or r.startswith("BLOCKED:") for r in pre_hook_results)


def _pre_tool_block_reason(pre_hook_results: Any) -> str:
    """Return the first hook-authored block reason, or a safe fallback."""
    if isinstance(pre_hook_results, list):
        for result in pre_hook_results:
            if isinstance(result, str) and result.startswith("BLOCKED:"):
                parts = result.split(":", 2)
                reason = parts[2].strip() if len(parts) == 3 else ""
                if reason:
                    return reason
    return "blocked by a PreToolUse policy hook"


#: The block ``_fire`` returns for a PreToolUse when the agent spec's own hooks
#: could not be read. A deny hook that was never loaded gave no verdict, and a
#: PreToolUse gate with no verdict blocks, as it does for an uninitialized store.
_SPEC_HOOKS_UNREADABLE_BLOCK = "BLOCKED:system:the agent spec's hooks could not be read"
#: The same block when a folder's turned-on ``.kiro/hooks`` files cannot be read;
#: :func:`_project_hook_files_unreadable_block` names the file and the reason.
_PROJECT_HOOK_FILES_UNREADABLE_BLOCK = (
    "BLOCKED:system:the project's .kiro/hooks files could not be read"
)


def _project_hook_files_unreadable_block(path: str = "", reason: str = "") -> str:
    from kiro_crew.tool_permission import project_hook_files_unreadable

    return "BLOCKED:system:" + project_hook_files_unreadable(path, reason)


#: The session-start notice for spec keys this backend never receives; sub-agent,
#: task-runner and cron turns show the same text.
_spec_keys_notice = spec_keys_notice


def _slot_is_trusted(slot: Any, *, granted: bool = False) -> bool:
    """True when this slot's tool calls are auto-approved. TWO representations.

    * ``slot._trust`` — the interactive "trust this session" grant. A human clicked
      it, so it does not expire and the click is its own audit record.
    * ``slot._trust_scope`` — a ``SafetyOverride`` SCOPED grant, for an unattended
      app worker where there is no human to click anything. It is SEL-audited
      fail-closed at activation, TTL-bounded, and re-checked HERE on every approval
      via ``is_scope_active`` — so the grant lapsing is what revokes trust, with no
      cooperation required from whatever armed it.

    A scheduled job's tab also has the job's Trust, on the turn that hands the job a
    sub-agent's result (``run_mode.lends_tab``).

    Strictly additive: the scope is consulted only when the slot carries a key.
    A job's wake that takes no grant (``background_tasks.running_wake_takes_no_grant``)
    reads it as off; *granted* asks whether the grant is on anyway, for a check that
    holds back because of it (``turn_ending``, the channel host).

    Deliberately does NOT renew the grant. The task runner slides its grant forward
    on tool activity because the run's own progress is the liveness signal; a crew's
    signal is its watchdog, and renewing here would let a crew whose watchdog died
    keep its grant alive off its own tool calls — which is the bound this is for.
    """
    if getattr(slot, "_trust", False):
        return granted or not _bg().running_wake_takes_no_grant(slot)
    scope = str(getattr(slot, "_trust_scope", "") or "")
    if not scope:
        from kiro_crew.cron_service import run_mode

        return run_mode.lends_tab(slot)
    if not granted and _bg().running_wake_takes_no_grant(slot):
        return False
    from kiro_crew.dashboard.approval_posture import remote_scope_denied

    if remote_scope_denied(scope):
        # A hub conductor's Trust carried to this worker stands in for Trust, so the
        # ceiling's ``trust`` verdict masks it on every approval, as at arming.
        return False
    return bool(safety_override().is_scope_active(scope))


def _auto_approve_reason(slot: Any, yolo_active: bool) -> str:
    """SEL provenance for an auto-approval: yolo, session trust, or a scoped grant.

    Yolo first because it is process-wide and outranks anything per-slot, then the
    human's session flag, then the scoped grant — the same precedence
    :func:`_slot_is_trusted` decides by. Purely descriptive; it authorises nothing.
    """
    if yolo_active:
        return "yolo"
    if getattr(slot, "_trust", False):
        return "trust"
    if str(getattr(slot, "_trust_scope", "") or ""):
        return "trust_scope"
    return "trust"


def _bg() -> Any:  # dashboard.background_tasks, imported at first use
    from kiro_crew.dashboard import background_tasks

    return background_tasks


def _persistable_session_policy(slot: Any, yolo_active: bool) -> str:
    """The session-level approval policy to STORE for this slot: ``"auto"`` or ``""``.

    Deliberately NOT :func:`_slot_is_trusted`, and that difference is the whole
    point of this function. Everything else on the trust path decides ONE approval
    and re-decides the next one; this value is written into the session store and
    read LATER — by the subagent spawn gate and by each subagent's own approval
    policy — at a point where nothing re-checks whether the grant still holds.

    So only a grant that cannot lapse may be cached here:

    * ``slot._trust`` — a human clicked "trust this session". It does not expire,
      and the click is its own audit record, so caching it changes nothing.
    * yolo — process-wide, and revoking it deactivates the override for everyone.

    A ``SafetyOverride`` SCOPED grant (``slot._trust_scope``) must NOT reach here.
    Its entire value is being re-checked on every approval, so a cached ``"auto"``
    would outlive it: pause or retire the crew, or disable the app, and a turn
    already in flight would keep auto-approving subagent tool calls off a policy
    written before the revocation — exactly the property the scoped grant exists to
    provide, defeated by caching it.

    A scope-trusted worker is not left stalling: its own tool approvals never
    consult this value. They go through :func:`_slot_is_trusted` per event, which
    re-checks the scope each time.

    A Crew Mode card trust ("Trust this worker", ``slot._trust_card_scoped``) is
    a ``slot._trust`` too and IS cached: trusting a worker trusts the subagents it
    spawns (``approval_posture.trust_reaches_subagents``). The sessions it creates
    read the slot, not this value (``trust_carries``).
    """
    if yolo_active:
        return "auto"
    from kiro_crew.dashboard.approval_posture import trust_reaches_subagents

    return "auto" if trust_reaches_subagents(slot) else ""


def _native_crew_should_auto_approve(native_tracker, state, slot, turn=None) -> bool:
    """Return True only when a native crew subagent is ACTIVE *and* an
    auto-approve condition holds — otherwise deny (CWE-1188 secure default).

    Active-crew is a NECESSARY precondition: with no live native subagent the
    parent turn is not blocked on a crew tool, so this path must never
    auto-approve — regardless of the ``auto_approve_subagent_tools`` hook,
    the slot's trust, or yolo. Only when a crew is active do those signals grant
    approval; with all three false the tool still falls through to the normal
    interactive/trust gate rather than being silently approved here. A background
    card (a Claude Code Workflow agent, which runs no crew tool) is never a crew.
    """
    has_active_crew = bool(native_tracker) and any(
        not info.get("done") and not info.get("background") for info in native_tracker.values()
    )
    if not has_active_crew:
        return False
    hook = state.context_builder and state.context_builder.hooks.auto_approve_subagent_tools
    if hook or (turn is not None and _bg().wake_takes_no_grant(turn, slot)):
        return bool(hook)
    return bool(_slot_is_trusted(slot) or (state.is_yolo_active() and state.yolo_reaches(slot)))


#: The reads a Crew Mode root makes of its own crew members. ``session_send`` is NOT
#: here: a send runs text as the target's user turn under the target's grants, so it
#: is decided by :func:`_conductor_own_child_call`, which is keyed on the caller's
#: agent and an operator switch instead (rfc-conductor-own-child-verbs.md).
_CREW_ROOT_OWN_WORKER_VERBS = frozenset({"session_status", "session_read_message"})

#: The writes a conductor makes into its OWN children without a prompt, and the
#: agents allowed to (rfc-conductor-own-child-verbs.md, section 5.2). A Bot's
#: conducting worker is admitted beside them by ``members.conducting_worker_session``,
#: never by its template's name. Any other conductor agent, verb or target keeps
#: prompting.
_CONDUCTOR_OWN_CHILD_VERBS = frozenset({"session_send", "session_close"})
_CONDUCTOR_OWN_CHILD_AGENTS = frozenset({"kirocrew-conductor", "kirocrew-team-lead"})


def _crew_root_own_worker_call(state: Any, slot: Any, event: Any) -> bool:
    """A Crew Mode conductor's OWN read of one of ITS crew members.

    Keyed on the verified ``kirocrew-dashboard`` identity, a read verb
    (:data:`_CREW_ROOT_OWN_WORKER_VERBS`), and the verified ``target`` argument,
    which must be the exact key of a live session whose gateway-vouched creator
    (:func:`_vouched_creator_of`) is this conductor. Anything else (a send, a
    subagent's call, a title-only or unverified identity, another session, a target
    by title, a creator known only from saved metadata) keeps asking. Inert
    (``False`` for every call) until ``crew_mode.APPROVAL_ROUTING_LIVE`` is on,
    which the Crew panel part turns on.
    """
    from kiro_crew import crew_mode

    if not crew_mode.APPROVAL_ROUTING_LIVE:
        return False
    if not _targets_own_child(state, slot, event, _CREW_ROOT_OWN_WORKER_VERBS):
        return False
    return crew_mode.slot_is_crew_mode_root(slot)


def _targets_own_child(state: Any, slot: Any, event: Any, verbs: frozenset[str]) -> bool:
    """Whether *event* is the caller's own verified ``kirocrew-dashboard`` call to
    one of *verbs*, aimed by exact key at a live session it created (vouched lineage).

    A sub-agent's call is never the caller's own: one with a ``sub_session_id``, and
    a native KAS child's, which carries only ``native_child_call``.
    """
    if event.sub_session_id or getattr(event, "native_child_call", False):
        return False
    if not (event.mcp_identity_trusted and event.raw_params_trusted):
        return False
    if event.mcp_server_name != "kirocrew-dashboard":
        return False
    if event.tool_name not in verbs:
        return False
    if not isinstance(event.raw_tool_params, dict):
        return False
    from kiro_crew.agent_sdk import mcp_call_arguments

    # The harness envelopes (a deferred ``tool_call``'s ``{tool_id, arguments}``,
    # Codex's ``{server, tool, arguments}``) are opened only when they name this
    # same verified tool.
    target = mcp_call_arguments(event, event.mcp_server_name, event.tool_name).get("target")
    slots = getattr(state, "_slots", {}) or {}
    if not isinstance(target, str) or target == slot.key or target not in slots:
        return False
    return _vouched_creator_of(target, slots) == slot.key


async def _conductor_own_child_call(state: Any, slot: Any, event: Any) -> bool:
    """A conductor's OWN ``session_send`` / ``session_close`` into a session it created.

    The caller's agent must be ``kirocrew-conductor`` or ``kirocrew-team-lead``
    (:data:`_CONDUCTOR_OWN_CHILD_AGENTS`), or the caller is a Bot's conducting worker
    (``mate_worker_conducts.holds_conducting_kit``: the Bot's own worker, created by
    the Bot's thread, whose running handle took the session-control mount at start,
    so a switch change reaches it at its next start; never admitted by its
    template's name, so an unmarked worker on the same template keeps asking);
    the rest is the same verified-target, vouched-creator fence as the read
    exemption (:func:`_targets_own_child`), and ``agent.conductor_own_child_verbs``
    must be on. Unlike the read exemption it does not wait for
    ``crew_mode.APPROVAL_ROUTING_LIVE``: it is keyed on the caller, so it serves a
    Bot conductor in an ordinary tab and a conductor mode chat alike. Deny rules
    and PreToolUse hooks have already run by the time it is consulted.
    """
    from kiro_crew.mate_worker_conducts import holds_conducting_kit

    def own_child() -> bool:
        agent = getattr(slot, "agent", "") or ""
        if agent not in _CONDUCTOR_OWN_CHILD_AGENTS and not holds_conducting_kit(state, slot):
            return False
        return _targets_own_child(state, slot, event, _CONDUCTOR_OWN_CHILD_VERBS)

    if not own_child():
        return False
    # Off the loop: after a degraded config load it reads the config files on every call.
    if await asyncio.to_thread(_operator_confirms_call, state, event):
        return False
    # Again: the child may have been released, or the caller changed, meanwhile.
    return _conductor_own_child_verbs_enabled() and own_child()


def _operator_confirms_call(state: Any, event: Any) -> bool:
    """Whether an operator ``hooks.confirm_tools`` pattern names this call.

    The gate's own grants withhold on the same match (``gate_tiers._operator_confirms``);
    this rung runs after the gate, so it asks again. Every call is matched on its
    title, normalized title and tool name, a shell call also on each command segment,
    an MCP call also on its MCP identity spellings. Fails CLOSED: no hooks config, or
    a confirm list the load could not read, names every call.
    """
    from kiro_crew.hooks import _normalize_tool_name, _tool_matches, mcp_identity_ref
    from kiro_crew.platform.governance import confirm_tools_unknown_now
    from kiro_crew.shell_grant_match import event_confirm_targets

    builder = getattr(state, "context_builder", None)
    config = getattr(getattr(builder, "hooks", None), "_config", None)  # noqa: SLF001
    if config is None or getattr(config, "confirm_tools_unknown", False):
        return True
    server = getattr(event, "mcp_server_name", "") or ""
    tool = getattr(event, "tool_name", "") or ""
    title = event.title if isinstance(getattr(event, "title", None), str) else ""
    # Every spelling the gate's matcher tries (the title and its normalized form
    # included), plus the tool name. Extra spellings can only make this ask more,
    # never less.
    targets = [title, _normalize_tool_name(title), tool, *event_confirm_targets(event)]
    if not server and tool:
        from kiro_crew.platform.tool_names import builtin_names

        # A built-in answers to its aliases too (``run_command`` -> ``execute_bash``),
        # the same names the gate's own confirm match tries.
        targets += builtin_names(tool)
    if server:
        ref = mcp_identity_ref(server, tool)
        targets += [ref, f"Running: {ref}", mcp_identity_ref(server, ""), f"mcp__{server}__{tool}"]
    patterns = list(getattr(config, "confirm_tools", None) or ())
    if any(_tool_matches(p, t) for p in patterns for t in targets if t):
        return True
    return confirm_tools_unknown_now()


async def _approve_for_me_allows(state: Any, session_key: str, event: Any) -> bool:
    """Whether KAS's approve-for-me verdict may approve *event* after Crew's checks.

    The engine must be one known to send its verdict to Crew, the session's owner
    check must hold (``dashboard.approve_for_me.owner_allows``: the person's pick,
    the policy, an owner-driven slot and owner-sent turn with no channel text, no
    governance profile, no Trust/Reads/YOLO, no card turn), and no operator
    ``hooks.confirm_tools`` pattern may name the call. Fails closed.
    """
    try:
        from kiro_crew.agent_sdk.kas_approve_for_me import engine_supported
        from kiro_crew.dashboard.approve_for_me import owner_allows
        from kiro_crew.platform.governance_profiles import pinned_profile_snapshot, profile_pin

        if not engine_supported():
            return False
        confirms, pin = await asyncio.to_thread(
            lambda: (_operator_confirms_call(state, event), profile_pin())
        )
        if confirms:
            return False
        # Asked once, after the await, so nothing it reads is from before it. The profiles
        # are as the thread read them.
        with pinned_profile_snapshot(pin):
            return owner_allows(state, session_key)
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "approve-for-me check failed; the call asks", exc_info=True
        )
        return False


async def _name_grant_refusal_for(event: object) -> Refusal | None:
    """Why a shell *event* may not be auto-approved by program NAME, or ``None``.

    Every auto-approve tier is a statement about a PROGRAM, and the shell
    resolves the name itself afterwards through a ``PATH`` that legitimately
    leads with directories the agent can write.

    This lives here rather than inside ``HookManager.on_tool_call``, which is
    synchronous and called ON the loop. The hook layer decides its own tiers and
    this downgrades an auto-approve it granted, so a refusal costs one
    interactive prompt and never blocks.

    A thin wrapper over :func:`kiro_crew.name_grant.refusal_for_event` rather
    than an alias to it, so the module-level ``_name_grant_refusal_off_loop``
    stub seam still covers this path. The decline-not-raise guard lives inside
    :func:`kiro_crew.name_grant.refusal_for_command_off_loop` (the chokepoint
    every tier reaches), so this — and the trusted-pattern and trust-reads
    rungs that call the seam directly — inherit it without a second copy.

    ``None`` for a non-shell tool or an unrecoverable command: there is no
    program name to vouch for, and those tiers are unchanged.
    """

    command = shell_command_for_event(event)
    if command is None:
        return None
    return await _name_grant_refusal_off_loop(
        command, shell_loads_no_profile=getattr(event, "shell_loads_no_profile", False) is True
    )


def _audit_name_grant_refusal(
    *, session_key: str, slot: Any, event: Any, refusal: Refusal, tier: str
) -> None:
    """Record that a name-based auto-approve was DECLINED, and on which tier.

    A thin wrapper over :func:`kiro_crew.name_grant.log_decline`, which owns
    the payload convention (the CODE, never the ``detail``; redacted title;
    not ``critical``) for every surface. This module's ``sel`` binding is
    passed through so the dashboard's audit seam still observes the row.
    """

    log_decline(
        source="dashboard",
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        event=event,
        refusal=refusal,
        tier=tier,
        sel_factory=sel,
    )


def _pay_permission_cut(turn: _ChatTurn) -> None:
    """Cut the segment owed at a permission request, now that a row lands for it."""
    if turn.assistant_text and not open_construct_at_end(turn.assistant_text):
        _cut_segment(turn)
        _turn_flushed_visible_text = True
        turn._turn_flushed_visible_text = _turn_flushed_visible_text


def _audit_card_turn_decline(
    *,
    session_key: str,
    slot: Any,
    event: Any,
    tier: str,
    held: bool = False,
    web_term: str = "",
    wake: str = "",
    commits: bool = False,
) -> None:
    """Record that an auto-approve was withheld because the turn is a Dashboard card's,
    the call is under a held Bot limit, an organisation's ``ask`` rule names its web
    term (*web_term*, ``web_ask_rule.needs_person``), or the turn is a job's wake that
    does not follow the chat's mode (*wake*, ``background_tasks.wake_hold_reason``).

    Written only for the tiers that decide without asking anyone (the hook
    auto-approve list and session trust or YOLO), where the grant WOULD have applied.
    ``tier`` names which one. The title is redacted like every other tool row.
    """
    if held:
        error = (
            "the call falls under a Bot limit that could not be applied as written, "
            "so a person must approve it"
        )
        reason = "bot_limit_held"
    elif web_term:
        from kiro_crew.person_ask import decline_audit

        error, reason = decline_audit(web_term)
    elif commits:
        error = "the press sends, deletes, pays or the like, which Approve for me asks about"
        reason = "commits"
    elif wake:
        error = "a background job's end started the turn, which does not take the chat's mode"
        reason = wake
    else:
        error = "the turn was started by a Dashboard card, which never inherits an auto-approval"
        reason = "card_origin_turn"
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=_redact_display_text(event.title),
        tool_kind=event.tool_kind,
        outcome="auto_approve_declined",
        request_id=event.request_id,
        error=error,
        metadata={"reason": reason, "tier": tier},
    )


def _note_wake_hold(turn: _ChatTurn, event: Any) -> None:
    """Say why a job's wake that takes no grant did not take the chat's Trust or YOLO.

    Only where the mode is on and would otherwise have answered: an audit row, and
    the reason on the call's card (``turn._mode_set_aside``, ``mode_set_aside`` in its
    permission row). It reads the hold and changes nothing the gate decides. Never raises.
    """
    try:
        from kiro_crew.dashboard import answering_mode

        slot = turn.slot
        reason = _bg().wake_hold_reason(slot)
        if not reason or not answering_mode.chat_mode(
            turn.state, slot, channel_origin=turn._directive_channel_origin, granted=True
        ):
            return
        _audit_card_turn_decline(
            session_key=turn.session_key, slot=slot, event=event, tier="trust", wake=reason
        )
        turn._mode_set_aside = reason
    except Exception:  # noqa: BLE001 -- the card asks either way; only its reason is lost
        logger.debug("Could not explain a job wake's held mode", exc_info=True)


async def _on_permission_request(turn: _ChatTurn, event) -> Literal[_Flow.CONTINUE] | None:
    """Decide a permission request, cutting the segment only where a row lands.

    The cut is owed, not made: a grant answered with no row (YOLO, session
    trust, a native crew) leaves the reply running, and cutting there saved one
    message as several rows with nothing between them. Codex sends a sub-agent's
    approvals on the parent session in the middle of the parent's message. The
    slot pays the cut before the first durable row the decision appends, and
    the interactive card gets it before it is drawn.
    """
    slot = turn.slot
    # The id the request names the tool by is what the call's PostToolUse
    # spec hooks match on, as PreToolUse's do here.
    if event.tool_call_id:
        _post_identity = post_tool_identity(
            turn.client,
            event,
            is_shell=False,
            earlier=turn._pending_tool_ids.get(event.tool_call_id),
        )
        if _post_identity is not None:
            turn._pending_tool_ids[event.tool_call_id] = _post_identity
        # The input this request's PreToolUse gets, for the call's PostToolUse.
        keep_post_tool_input(turn._pending_tool_inputs, event, permission_request=True)
        # A backend may name the tool only on its permission request; a
        # ``session_send`` it names picks up its delivery receipt on its result.
        from kiro_crew.dashboard import session_send_receipts

        _selectors = getattr(turn, "_send_receipt_selectors", None)
        if _selectors is not None:
            session_send_receipts.note_call(_selectors, event, initial=False)
    if turn.assistant_text and not open_construct_at_end(turn.assistant_text):
        slot._owed_segment_cut = functools.partial(_pay_permission_cut, turn)
    try:
        flow = await _decide_permission_request(turn, event)
    finally:
        owed = getattr(slot, "_owed_segment_cut", None)
        slot._owed_segment_cut = None
    if flow is None and owed is not None:
        owed()
    return flow


async def _decide_permission_request(turn: _ChatTurn, event) -> Literal[_Flow.CONTINUE] | None:
    """Decide a permission request the turn can answer itself: hooks, trust reads, grants and auto-approve."""
    _native_tracker = turn._native_tracker
    _refusal_notices = turn._refusal_notices
    _refusal_reasons = turn._refusal_reasons
    _wt_pending_coding = turn._wt_pending_coding
    client = turn.client
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    # Set only by a deny-rules refusal this request may override (below), and read
    # by _on_permission_prompt's card; every request starts with none.
    turn._deny_override = None
    # Which rule kept the chat's Trust or YOLO off this request (``_note_wake_hold``),
    # read by the same card; every request starts with none.
    turn._mode_set_aside = ""
    # Set once the gate below has fired this request's PreToolUse hooks and they
    # passed. The trust arm and _on_permission_prompt's approved answer read it so
    # the hooks run once per call; every request starts unfired.
    turn._pre_tool_hooks_fired = False
    turn._pre_tool_hook_notes = []
    # A call an earlier sub-agent activity event named is a native child's, on any
    # transport (the set the directive refusal reads), so Approve for me does not
    # answer its override card for it (``grant_answers.override_answered_by``).
    _tc = getattr(event, "tool_call_id", "") or ""
    if _tc and _tc in (getattr(turn, "_native_child_tc", None) or ()):
        event.native_child_call = True
    turn._pre_tool_hook_note_child = bool(getattr(event, "sub_session_id", "")) or (
        getattr(event, "native_child_call", False) is True
    )
    # A scheduled job's Trust, or the routine's this chat runs, as the store holds it now.
    from kiro_crew.cron_service import run_mode

    await run_mode.refresh(session_key)
    # The mode that answers this turn's calls (YOLO, Trust or none), read before the
    # holds below; the unconditional rung at the end reads it again.
    turn._grant = turn_grant(state, slot, turn)
    # The rules a person overrode for this session on the deny card, if any apply
    # to this request (``deny_override``): the gate and every transport approval
    # of the request below carry the same keys.
    turn._session_deny_waivers = _request_deny_waivers(slot, event, client, turn._grant)
    # The turn runs a Dashboard card's reply: words a page chose. It never inherits an
    # auto-approval, so every rung below that approves without asking anyone (the
    # hook auto-approve list, native crew, trusted patterns, trust-reads, session
    # trust, a scoped grant and YOLO) is skipped and the call reaches the approval
    # card. A hook DENY still denies: that rung only ever refuses. A tool the agent's own
    # spec pre-allows (``allowedTools``) never raises a permission request on a host that
    # reads those grants, so it never reaches this function and is outside the rule. An
    # adapted harness (claude, for one) forwards no spec grant, so its calls come here.
    _card_turn = turn._card_origin
    from kiro_crew import mate_held_rules, person_ask
    from kiro_crew.dashboard import (
        background_grant_end,
        computer_card,
        deferred_approvals,
        session_approvals,
    )
    from kiro_crew.security import soft_confirm as _soft_confirm

    async def _approve(**timed: Any) -> Any:
        timed.update(_deny_waiver_kwargs(turn))
        return await computer_card.approve(client, event, session_key, None, _judged, **timed)

    # What the owner's mode and earlier yes answer of the holds below: nothing on a turn
    # that does not follow the chat's mode.
    _mode = turn._grant if takes_answers(slot, turn) else ""
    # A moved Bot's limit its worker could not carry exactly (``mate_held_rules``):
    # a call it covers is never approved without a person, so it takes the same path as
    # a card's turn and reaches the approval card. YOLO answers it, and under Trust an
    # earlier yes to the same limit.
    _held = await asyncio.to_thread(
        mate_held_rules.held_for, event, session_key=session_key, agent=slot.agent or ""
    )
    if _mode:
        _held = [
            limit
            for limit in _held
            if not session_approvals.covers(slot, session_approvals.limit_kind(limit))
        ]
    _yolo_took_limit = _mode == "yolo" and bool(_held)
    if _mode == "yolo":
        _held = []
    # A call no rule may approve on its own (``person_ask``): an LTS organisation's
    # ``ask`` rule on a KAS web term; the AWS access tool's first use of an identity,
    # which a mode answers; or a cloud command that cannot be undone
    # (``security.soft_confirm``), outside YOLO and a service allowed for the session. An
    # app's unattended slot runs that one as before, audited.
    turn._session_allowed = session_approvals.cloud_services(slot) if _mode else frozenset()
    _term = await person_ask.needs_person(
        event,
        soft_confirm=not slot.unattended and turn._grant != "yolo",
        allowed=turn._session_allowed,
    )
    person_ask.answered_by_mode(event, _mode)
    turn._web_ask = person_ask.term_past_mode(_term, _mode)
    await background_grant_end.note_trusted_call(
        slot,
        event,
        mode=turn._grant,
        held=_yolo_took_limit or bool(_held),
        term=turn._web_ask,
        allowed=turn._session_allowed,
    )
    if slot.unattended:
        await _soft_confirm.audit_unattended(
            event, session_key=session_key, agent=slot.agent or "", surface="unattended"
        )
    await _note_held_kinds(turn, event, _held, turn._web_ask)
    # A press that sends, deletes, pays or the like, in a chat on Approve for me. One that does not
    # goes through below with what it was judged by, and is judged again if that changed meanwhile.
    _commits, _judged = await computer_card.asks_first(turn, event)
    _card_turn = _card_turn or bool(_held) or bool(turn._web_ask) or _commits
    _card_turn = _card_turn or await deferred_approvals.flagged_card_waits(turn, event)
    # Read by _on_permission_prompt's timeout note: no auto-approve but YOLO answers
    # this request.
    turn._no_auto_approve = _card_turn
    turn._bot_limit_held = bool(_held)
    # Drain the key as soon as its permission decision begins. The
    # stream handles one decision at a time, so one bounded key is
    # enough for every approval arm below and in _on_permission_prompt;
    # denials need no state. The key is the same digest the add site
    # stored, so the two ends agree by construction.
    _wt_key = _tcid_identity_key(event.tool_call_id)
    turn._wt_deciding_coding = bool(_wt_key and _wt_key in _wt_pending_coding)
    if _wt_key:
        _wt_pending_coding.discard(_wt_key)
    # Permission is part of the tool group, not a break in it —
    # leaving in_tool_group True ensures the post-tool text fallback
    # (in _on_text_chunk, chat_turn/stream_chunks.py) still fires once the tool resolves
    # and the LLM continues with text. Resetting it here was the
    # cause of pills staying in "running" state until the next tool
    # call or message end.
    # The segment cut before a row this decision lands is owed by
    # _on_permission_request. The same open-construct deferral as the
    # tool-call cut applies: an approval-gated call (parent or child)
    # that lands inside an open options marker, fence or widget would
    # otherwise split it and undo a deferral the tool-call site just
    # made.
    _open_construct = open_construct_at_end(turn.assistant_text)
    if turn.assistant_text and _open_construct:
        turn._deferred_cut_text = turn.assistant_text
        logger.debug(
            "segment cut deferred on %s — %s still open",
            slot.key,
            _open_construct,
        )
    # "Not applied — approve this command explicitly" notices from a
    # rung that declined its grant. Held until the request actually
    # reaches the interactive card: a later unconditional rung
    # (native crew, session trust, YOLO) may still approve it, and
    # then the notice asks for an approval nobody is asked for. Keyed
    # by the refusal's detail: the hook and trusted-pattern rungs
    # refuse one shadowed name with the same detail, and one card
    # needs that sentence once.
    _declined_grant_notices: dict[str, str] = {}
    turn._declined_grant_notices = _declined_grant_notices
    if turn._web_ask and (_line := person_ask.card_notice(turn._web_ask)):
        _declined_grant_notices["web_ask_rule"] = _line
    if _flag := person_ask.flagged(event):
        _declined_grant_notices[person_ask.FLAG_TERM] = _flag
    if _held:
        # Redact complete texts before card_notice can truncate a credential.
        _declined_grant_notices["bot_limit_held"] = _redact_display_text(
            mate_held_rules.card_notice([_redact_display_text(text) for text in _held])
        )
    # Backend-subagent request whose SECURITY context is absent
    # (structured params missing, or shell with no recoverable
    # command — see AcpEvent.child_low_fidelity): every
    # auto-approve gate below is skipped for it, falling through
    # to the interactive card. A child WITH full context takes the
    # same branches as the main agent (mode parity).
    _child_low_fidelity = event.child_low_fidelity
    # Verified-identity half of the fidelity split — see
    # AcpEvent.child_unconditional_grant_eligible for which grant
    # paths may honor it (unconditional grants: trust-all / YOLO /
    # native crew) and which must not (content-matching paths).
    _child_grant_eligible = event.child_unconditional_grant_eligible
    if _child_low_fidelity:
        # Diagnostic for a path that is otherwise invisible in
        # logs: without it a trust-all session watching its
        # subagent stall on an approval card has no log line to
        # find (the annotate-and-prompt branch is silent).
        logger.info(
            "low-fidelity child permission request (child=%s, " "mcp_identity=%s): %s",
            event.sub_session_id,
            (
                f"verified {event.mcp_server_name}/{event.tool_name}"
                if event.child_mcp_identity_trusted
                else "unverified"
            ),
            (
                "unconditional and identity-keyed grants still apply"
                if _child_grant_eligible
                else "all auto-approve paths skipped"
            ),
        )
    # DISPLAY-ONLY warning for the interactive card: the human
    # must know the title is ALL there is (the params the gates
    # would verify are absent, so the displayed text is
    # agent-authored and unverifiable). Computed HERE — outside
    # the context-builder block — so the card is labeled whenever
    # the fidelity guards are active, including hosts with no
    # context builder. Never written into event.title: the
    # TrustDropdown derives its learned patterns from the title,
    # and a mutated title would store junk pattern entries for
    # exactly the requests that need the clearest presentation.
    _child_lf_warning = (
        "Warning: UNVERIFIED child request (security context "
        "missing — title is agent-authored): "
        if _child_low_fidelity
        else ""
    )
    turn._child_lf_warning = _child_lf_warning
    if state.context_builder:
        # Pass the raw shell command (not just the display title)
        # so the security gate evaluates what actually executes.
        # event.title may be an LLM-authored description that hides
        # a dangerous command (see HookManager.on_tool_call).
        # A monitor wake (the loop's own delivered turn, set only by the
        # dispatch) and an App's Crew API turn that may run a listed tool run
        # with nobody watching: a governance check that cannot be evaluated
        # refuses the call. Every request here can reach the approval card.
        _gate_hooks = state.context_builder.hooks

        async def _run_gate(closed: bool) -> Any:
            """The hook gate on this call; *closed* refuses a governance check that
            cannot be evaluated."""
            with unattended_turn(closed), approver_present():
                return await run_in_tool_gate_pool(
                    _gate_hooks.on_tool_call,
                    event.title,
                    on_queue_timeout=hook_gate_busy,
                    session_key=session_key,
                    agent=slot.agent or "",
                    app=slot._app or "",
                    **hook_gate_kwargs(event),
                    # The RESOLVED agent (what actually served the turn), not
                    # slot.agent — that is an alias resolve_agent_bindings
                    # maps to a concrete kiro agent, so it must never decide
                    # which builtin app an agent belongs to.
                    resolved_agent=read_effective_agent(client),
                    # The slot's Reads approval mode, so the gate's read-only
                    # tier may prove one of Kiro Crew's OWN read-only MCP
                    # tools by its trusted identity (``@kirocrew-core/
                    # memory_recall`` and its siblings). A surface fact, like
                    # ``classifier_only``: it unlocks that one proof and
                    # nothing else, and the auto-approve it yields walks the
                    # same hook branch below. Never in a Bot's job wake (no grant).
                    trust_reads=bool(slot._trust_reads) and not _bg().wake_asks_nobody(turn, slot),
                    # The hook branch below fires the PreToolUse hooks on an
                    # auto-approve too, so the gate may answer a grant a hook held.
                    pre_tool_hooks_fire=True,
                    # The rules a person overrode for this session on the deny card,
                    # passed only when there are any (``deny_override``).
                    **_deny_waiver_kwargs(turn),
                )

        tool_result = await _run_gate(await gate_fails_closed(turn))
        # A text reply where the turn's channel message came from may go without asking
        # (``reply_grant``): asked of the facade this client mounted, then the operator's
        # ``confirm_tools`` off the loop, then the gate once more with governance failing
        # closed, uncounted (one request, one decision). Its refusal is this call's, and
        # takes the refusal path below; a check that could not be evaluated only keeps
        # the grant away. A grant's chat gets none: its channel reply waits for the
        # owner like every other call it makes.
        from kiro_crew.channel_host import reply_grant

        _reply_cleared = False
        if (
            tool_result.action != TOOL_DENY
            and turn._channel_replies
            and not _grant_of(slot)
            and reply_grant.allows(
                turn._channel_replies,
                event,
                await asyncio.to_thread(reply_grant.mounted_facades, client),
            )
            and not await asyncio.to_thread(_operator_confirms_call, state, event)
        ):
            with uncounted_gate():
                _again = await _run_gate(True)
            if _again.action != TOOL_DENY:
                _reply_cleared = True
            elif (_again.reason or "") != GOVERNANCE_UNEVALUATED:
                tool_result = _again
        if tool_result.action == TOOL_DENY:
            # Surface WHY: carry the deny reason into the pill so
            # the user sees "Blocked by security policy: ..." rather
            # than an opaque "(blocked)" (or, on the claude provider,
            # a cryptic "Tool use aborted" with no explanation).
            _deny_reason = (tool_result.reason or "blocked").strip()
            if event.stated_input:
                # The rule read the command, so the call goes on as that command: its card,
                # its record and the owner's yes are those of any shell call.
                event.judge_as_stated_command()
                _child_lf_warning = ""
                turn._child_lf_warning = _child_lf_warning
            _deny_title = _redact_display_text(event.title)
            _deny_msg, _ = redact_exfiltration_urls(_deny_reason)
            _deny_msg, _ = redact_credentials(_deny_msg)
            # A deny-rules refusal in a session a person drives from the dashboard is an override
            # offer, so no auto-approve rung below answers it: a chat mode above the rule's scope
            # stop, or an earlier yes to this kind of rule in the session, allows it once with no
            # card (grant_override); otherwise the card decides. The
            # offer reads governance pins off the loop; a queue timeout offers nothing, so the flat
            # refusal below stands.
            _offer = (
                await run_in_tool_gate_pool(
                    override_offer_scoped,
                    tool_result,
                    slot,
                    event,
                    on_queue_timeout=_no_override_offer,
                )
                if client_accepts_deny_waivers(client)
                else None
            )
            if _offer is not None:
                _override_key, _stop = _offer
                turn._deny_override = DenyOverrideOffer(
                    key=_override_key,
                    reason=_deny_msg,
                    detail=deny_key_description(_override_key),
                    stop=_stop,
                )
                background_grant_end.note_denied_call(
                    slot, event.tool_call_id, _override_key, _stop
                )
                if _by := override_answered_by(state, slot, turn, _override_key, event, stop=_stop):
                    _bg().note_timed_grant_call(event, _by == "yolo", _bg().grant_chat(slot, turn))
                    done = await _answer_override_by_grant(turn, event, turn._deny_override, _by)
                    if done is not None:
                        return done
                    # It also breaks a rule that needs its own yes, so that rule's card
                    # decides, and the note of what passed the first goes.
                    _bg()._GRANT_CALLS.pop(event.tool_call_id, None)
                    _bg().note_card_call(event, slot.key)
                    return None
                if slot_takes_chat_mode(slot):
                    _note_deny_kind(turn, _override_key)
                    _bg().note_card_call(event, slot.key)  # its card, which a YOLO may answer
                    return None
                # A cron's or a channel conversation's tab: only YOLO passes the rule there.
                turn._deny_override = None
            # Audit FIRST, before any wire I/O for this decision
            # (see _reject_hook_blocked): a stalled ACP reader
            # cancels this coroutine at the turn deadline, and an
            # SEL write sequenced after the awaits never runs.
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name=_deny_title,
                tool_kind=event.tool_kind,
                outcome="denied",
                request_id=event.request_id,
                error="hook_deny",
                metadata={"rule_id": tool_result.tier} if tool_result.tier else None,
            )
            # In-band first, and BEFORE the rejection goes on the
            # wire: holding the unanswered permission request is what
            # guarantees the turn is still in flight, so the notice is
            # queued and folded in at the boundary after this tool
            # resolves. Without it the model only ever sees kiro-cli's
            # generic "User denied tool execution" and concludes the
            # user cancelled.
            await _steer_policy_notice(
                client, _deny_title, _deny_msg, _refusal_notices, slot, state
            )
            await _reject_attributed(client, event.request_id, attribution="steered")
            slot.append(
                "tool",
                tool_row("refused", f"{_deny_title} — {_deny_msg}"),
                "msg msg-tool",
                meta=_cron_fork_offer_meta(turn, tool_result, _tool_meta(event, refusal=True)),
            )
            # Broadcast a visible activity event (mirrors the
            # auto-approve branch) so the block isn't silent.
            state.broadcast_ws(
                "activity_event",
                {
                    "slot": slot.key,
                    "kind": "permission",
                    "text": f"Blocked: {_deny_title} — {_deny_msg}",
                },
            )
            # Recoverable host-gate refusal: record for auto-recovery.
            # _deny_title/_deny_msg are ALREADY redacted just above
            # (redact_exfiltration_urls + redact_credentials) for the
            # display pill; reuse those sanitized values so the
            # model-bound recovery prompt never sees raw command
            # fragments, paths, or credentials.
            _refusal_reasons.append((_deny_title, _deny_msg))
            return _Flow.CONTINUE
        if tool_result.action == TOOL_ALLOW and tool_result.reason:
            # The gate's note on why this call asks (an allowedCommands
            # entry kept off by shell composition). Fixed gate text, shown
            # on the card like the other declined-grant notices.
            _declined_grant_notices.setdefault(
                "ask_note", f"🛡 Auto-approve not applied — {tool_result.reason}"
            )
        if _child_low_fidelity:
            # Backend-subagent origin whose tool_call frames never
            # reached us (cache miss): command bytes are absent, so
            # every gate below would judge the LLM-authored title
            # alone. Fail closed past all auto-approve paths — the
            # request falls through to the interactive card (which
            # carries the _child_lf_warning display prefix). When
            # the child's session/update frames WERE routed (the
            # normal case), tool_input carries the real command
            # bytes and the child takes the exact same mode
            # branches as the main agent below.
            #
            # One grant survives the downgrade: a hook auto-approve
            # decided by the call's VERIFIED MCP identity
            # (ToolHookResult.identity_grant — the app-own-server
            # grant, or an ``auto_approve_tools`` pattern matched
            # against ``@server/tool`` from ``_meta.kiro``). Its
            # matched input is the same identity
            # ``child_mcp_identity_trusted`` verified, so a forged
            # title cannot reach it, and it is the user's own NARROW
            # grant — the alternative, session trust-all or YOLO,
            # approves every tool the child calls. A grant that read
            # the title, the payload's kind or a command is still
            # downgraded.
            _identity_grant_kept = identity_grant_covers_child(tool_result, event)
            if tool_result.action == TOOL_AUTO_APPROVE and not _identity_grant_kept:
                logger.warning(
                    "downgrading auto-approve to interactive card for "
                    "low-fidelity subagent permission request (child=%s)",
                    event.sub_session_id,
                )
                tool_result = ToolHookResult(action=TOOL_ALLOW)
            elif _identity_grant_kept:
                logger.info(
                    "honoring identity-keyed hook auto-approve for "
                    "identity-verified subagent permission request "
                    "(child=%s, mcp=%s/%s)",
                    event.sub_session_id,
                    event.mcp_server_name,
                    event.tool_name,
                )
        if _card_turn and tool_result.action == TOOL_AUTO_APPROVE:
            _audit_card_turn_decline(
                session_key=session_key,
                slot=slot,
                event=event,
                tier="hook_auto_approve",
                held=bool(_held),
                web_term=turn._web_ask,
                commits=_commits,
            )
            tool_result = ToolHookResult(action=TOOL_ALLOW)
        # The reply cleared above asks nobody once nothing since held it; the hooks
        # still fire below.
        _channel_reply = (
            _reply_cleared and tool_result.action == TOOL_ALLOW and not _held and not turn._web_ask
        )
        if _channel_reply:
            tool_result = ToolHookResult(action=TOOL_AUTO_APPROVE)
        if tool_result.action == TOOL_AUTO_APPROVE:
            # The hook layer granted this by NAME (its
            # `auto_approve_tools` globs, or the read-only allowlist).
            # Ask off-loop whether the names still identify the
            # programs they appear to name; a shadowed, agent-tree or
            # unidentified resolution falls through to the interactive
            # card instead. Done HERE rather than inside the hook
            # because the answer needs filesystem work that its
            # synchronous, loop-bound method must not perform.
            _hook_shim = await _name_grant_refusal_for(event)
            if _hook_shim is not None:
                # The LINE is gated, the audit row below is not: a
                # platform-scope refusal says the same thing about
                # every command this session runs.
                if should_log_decline(session_key, _hook_shim):
                    logger.warning(
                        "declining a hook auto-approve: %s; the request "
                        "falls through to interactive approval",
                        _hook_shim.log_text,
                    )
                _audit_name_grant_refusal(
                    session_key=session_key,
                    slot=slot,
                    event=event,
                    refusal=_hook_shim,
                    tier="hook_auto_approve",
                )
                _declined_grant_notices.setdefault(
                    _hook_shim.detail,
                    "🛡️ Auto-approve not applied — "
                    f"{_redact_display_text(_hook_shim.detail)}. "
                    "Approve this command explicitly.",
                )
                tool_result = ToolHookResult(action=TOOL_ALLOW)
        if tool_result.action == TOOL_AUTO_APPROVE:
            try:
                validated_tool = _validate_tool_name(
                    event.title,
                    is_shell=event.is_shell,
                    canonical_name=event.tool_name or event.harness_tool_id,
                )
            except ValueError as e:
                await _reject_invalid_tool(
                    client,
                    slot,
                    event,
                    session_key=session_key,
                    error=e,
                    refusal_notices=_refusal_notices,
                    state=state,
                    refusal_reasons=_refusal_reasons,
                )
            else:
                # Declarative auto-approve must NOT bypass scripted
                # PreToolUse hooks — those are the audit/policy gate
                # and exit-2 BLOCKED takes precedence over auto-approve.
                _parsed_input = hook_tool_input(
                    event.raw_tool_params,
                    event.tool_input,
                    mcp_server=event.mcp_server_name,
                    tool_identity=event.tool_name,
                )
                try:
                    pre_hook_results = await _fire(
                        turn,
                        HOOK_EVENT_PRE_TOOL_USE,
                        tool_name=validated_tool,
                        tool_input=_parsed_input,
                        tool_id=event.harness_tool_id,
                        tool_identity=event.tool_name,
                        mcp_server=event.mcp_server_name,
                    )
                except Exception as hook_exc:
                    await _reject_hook_error(
                        client,
                        slot,
                        event,
                        session_key=session_key,
                        error=str(hook_exc),
                        refusal_reasons=_refusal_reasons,
                        refusal_notices=_refusal_notices,
                        state=state,
                    )
                    return _Flow.CONTINUE
                if _pre_tool_hooks_should_block(pre_hook_results):
                    await _reject_hook_blocked(
                        client,
                        slot,
                        event,
                        session_key=session_key,
                        pre_hook_results=pre_hook_results,
                        refusal_reasons=_refusal_reasons,
                        refusal_notices=_refusal_notices,
                        refusal_causes=turn._refusal_causes,
                        turn=turn,
                    )
                    return _Flow.CONTINUE
                await _lesson_triggers_advise(turn, event)
                approval_sent = await _approve()
                if approval_sent is False:
                    _audit_approve_refused(turn, sel, event)
                    return _Flow.CONTINUE
                _wt_note_approved(turn, event)
                _tool_title = _broadcast_auto_tool(state, slot, event)
                # Defense-in-depth: _broadcast_auto_tool already
                # returns a redacted title, but re-redact before this
                # second external surface (activity feed + sel log) so
                # the guarantee is local and idempotent — event.title
                # is LLM-controlled display text (see below).
                _tool_title, _ = redact_exfiltration_urls(_tool_title)
                _tool_title, _ = redact_credentials(_tool_title)
                state.broadcast_ws(
                    "activity_event",
                    {
                        "slot": slot.key,
                        "kind": "permission",
                        "text": f"Auto-approved: {_tool_title}",
                    },
                )
                sel().log_tool_invocation(
                    session_key=session_key,
                    agent=slot.agent or "kirocrew",
                    source="dashboard",
                    tool_name=_tool_title,
                    tool_kind=event.tool_kind,
                    outcome="auto_approved",
                    request_id=event.request_id,
                    metadata={"tier": reply_grant.TIER} if _channel_reply else None,
                )
                await _steer_pre_tool_hook_notes(turn)
            return _Flow.CONTINUE
        try:
            validated_tool = _validate_tool_name(
                event.title,
                is_shell=event.is_shell,
                canonical_name=event.tool_name or event.harness_tool_id,
            )
        except ValueError as e:
            await _reject_invalid_tool(
                client,
                slot,
                event,
                session_key=session_key,
                error=e,
                refusal_notices=_refusal_notices,
                state=state,
                refusal_reasons=_refusal_reasons,
            )
            return _Flow.CONTINUE
        _parsed_input = hook_tool_input(
            event.raw_tool_params,
            event.tool_input,
            mcp_server=event.mcp_server_name,
            tool_identity=event.tool_name,
        )
        try:
            pre_hook_results = await _fire(
                turn,
                HOOK_EVENT_PRE_TOOL_USE,
                tool_name=validated_tool,
                tool_input=_parsed_input,
                tool_id=event.harness_tool_id,
                tool_identity=event.tool_name,
                mcp_server=event.mcp_server_name,
            )
        except Exception as hook_exc:
            await _reject_hook_error(
                client,
                slot,
                event,
                session_key=session_key,
                error=str(hook_exc),
                refusal_notices=_refusal_notices,
                state=state,
                refusal_reasons=_refusal_reasons,
            )
            return _Flow.CONTINUE
        if _pre_tool_hooks_should_block(pre_hook_results):
            await _reject_hook_blocked(
                client,
                slot,
                event,
                session_key=session_key,
                pre_hook_results=pre_hook_results,
                refusal_reasons=_refusal_reasons,
                refusal_notices=_refusal_notices,
                refusal_causes=turn._refusal_causes,
                turn=turn,
            )
            return _Flow.CONTINUE
        turn._pre_tool_hooks_fired = True
        await _lesson_triggers_advise(turn, event)
        # A ``json_schema`` turn's result call, or an unattended App turn's listed call.
        from kiro_crew.dashboard.crew_api_unattended import approve_unattended_call

        _unattended = await approve_unattended_call(
            turn, event, bool(_held) or bool(turn._web_ask), _deny_waiver_kwargs(turn)
        )
        if _unattended:
            if _unattended == "approved":
                _wt_note_approved(turn, event)
                await _steer_pre_tool_hook_notes(turn)
            return _Flow.CONTINUE
        # Hooks passed — fall through to patterns/trust-reads/trust/yolo/interactive
    # Native crew auto-approve: when a native subagent (crew pipeline)
    # is active and the session is configured to auto-approve subagent
    # tools, approve immediately to avoid deadlocking the blocked
    # parent turn. Deny-by-default (CWE-1188): with no active crew this
    # predicate is False no matter the trust flags, so the tool falls
    # through to the normal trust gate below, then _on_permission_prompt's card.
    # The claude backend never takes either path. Its permission requests do not
    # say which session sent them, so an open child card cannot tell a child's
    # request from the parent's, and the parent's own tool calls would be approved
    # with no card; for the same reason a subagent's send to a crew member would
    # read as the conductor's own.
    # A card turn (words a page chose) never inherits this native-crew auto-approve
    # either, so it is excluded here as it is from every other auto-approve rung.
    _claude_backend = is_claude_backend_name(capabilities_of(client).backend)
    # Only a backend shown to keep a sub-agent's requests apart from the parent's
    # may take the rung (``permission_requests_name_child``, kiro-cli and KAS). Any
    # other, an unknown one included, is treated like claude: an opencode ``task``
    # card, for one, is drawn from the parent's own tool row
    # (``client_native_children._opencode_task_events``) and its requests name no
    # child, so an open card must not approve the parent's calls.
    _unattributed_children = not capabilities_of(client).permission_requests_name_child
    _own_worker_call = not _claude_backend and _crew_root_own_worker_call(state, slot, event)
    _own_child_call = (
        not _claude_backend
        and not _own_worker_call
        and await _conductor_own_child_call(state, slot, event)
    )
    # The rule is for a CHILD's call, so it reads who made this one: a request the
    # transport marks as a sub-agent's (its own ``sub_session_id``, or
    # ``native_child_call`` for a native KAS child sharing this session's id), on a
    # backend proven to mark them (``child_calls_marked``). The parent's own call
    # while a child runs is not a crew call and takes the gate below. A KAS request
    # naming no tool call is marked a child only so no override reaches it
    # (``_is_native_child_call``); it cannot be told apart, so it grants nothing here.
    _crew_child_call = getattr(event, "child_calls_marked", False) is True and bool(
        event.sub_session_id or (getattr(event, "native_child_call", False) and event.tool_call_id)
    )
    if (
        not _card_turn
        and (
            _own_worker_call
            or _own_child_call
            or (
                not _unattributed_children
                and _crew_child_call
                and _native_crew_should_auto_approve(_native_tracker, state, slot, turn)
            )
        )
        and _child_grant_eligible
    ):
        # With no hook config the gate above fired no PreToolUse, and session trust
        # or YOLO alone can bring a request here: fire it now, as the trust rung does.
        if not turn._pre_tool_hooks_fired:
            try:
                validated_tool = _validate_tool_name(
                    event.title,
                    is_shell=event.is_shell,
                    canonical_name=event.tool_name or event.harness_tool_id,
                )
            except ValueError as e:
                await _reject_invalid_tool(
                    client,
                    slot,
                    event,
                    session_key=session_key,
                    error=e,
                    refusal_notices=_refusal_notices,
                    state=state,
                    refusal_reasons=_refusal_reasons,
                )
                return _Flow.CONTINUE
            if await _pre_tool_hooks_refused(turn, event, validated_tool):
                return _Flow.CONTINUE
        logger.debug(
            "Native crew auto-approve: %r (request_id=%s)",
            _safe_native_crew_debug_title(event.title),
            event.request_id,
        )
        approval_sent = await _approve()
        if approval_sent is False:
            _audit_approve_refused(turn, sel, event)
            return _Flow.CONTINUE
        _wt_note_approved(turn, event)
        if turn._grant:
            note_grant_approved_call(turn, event)
        _tool_title = _broadcast_auto_tool(state, slot, event)
        # Defense-in-depth: re-redact before this second external
        # surface (activity feed + sel log). event.title is
        # LLM-controlled display text; _broadcast_auto_tool already
        # redacts, so both passes are idempotent.
        _tool_title, _ = redact_exfiltration_urls(_tool_title)
        _tool_title, _ = redact_credentials(_tool_title)
        state.broadcast_ws(
            "activity_event",
            {
                "slot": slot.key,
                "kind": "permission",
                "text": f"Auto-approved (crew): {_tool_title}",
            },
        )
        sel().log_tool_invocation(
            session_key=session_key,
            agent=slot.agent or "kirocrew",
            source="dashboard",
            tool_name=_tool_title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            metadata={
                "reason": (
                    "crew_mode_own_worker"
                    if _own_worker_call
                    else "conductor_own_child" if _own_child_call else "native_crew"
                )
            },
        )
        await _steer_pre_tool_hook_notes(turn)
        return _Flow.CONTINUE
    # Session-trusted patterns: auto-approve commands matching user globs.
    # Security: shell scope comes from structured tool_input; non-shell
    # scope comes from the ACP-cached canonical server/tool identity.
    # event.title is model-authored display prose and is NEVER authority.
    # Missing identity, unrecognized structured input, or transport
    # redaction skips matching (deny-by-default). Otherwise a reused title
    # or collapsed redaction marker could authorize a different tool.
    #
    # A backend-subagent request whose ARGUMENTS are unverified but whose
    # canonical MCP identity is (child_mcp_identity_trusted) is admitted
    # too: approval_command keys a non-shell grant on exactly that
    # identity and on nothing the agent authors, so the grant the user
    # clicked for this tool covers the child's call to the same tool. A
    # child with no verified identity stays excluded. The admission
    # rule is AcpEvent.child_unconditional_grant_eligible — the same
    # boolean the unconditional grants below read — bound once above
    # as _child_grant_eligible, so it cannot drift here.
    #
    # Timed grants are checked HERE, at decision time, rather than
    # by a timer: a grant past its deadline is dropped before the
    # match, so it can never approve the call in front of it. They
    # live in their own store, so the set below is the chat-long
    # patterns plus whichever timed ones are still live.
    _tp_deadlines = getattr(slot, "_trusted_pattern_deadlines", None)
    _tp_live = (
        _live_trusted_patterns(
            slot._trusted_patterns,
            _tp_deadlines,
            wall=time.time(),
            mono=time.monotonic(),
        )
        if _tp_deadlines
        else slot._trusted_patterns
    )
    if _tp_live and _child_grant_eligible and not event.tool_input_redacted and not _card_turn:
        from kiro_crew import browser_host_trust as _browser_host_trust

        _tp_command = approval_command(
            event.tool_input or "",
            is_shell=event.is_shell,
            tool_name=event.tool_name,
            mcp_server_name=event.mcp_server_name,
            raw_tool_params=event.raw_tool_params,
            path_scope_trusted=event.path_scope_trusted,
            browser_page_url=_browser_host_trust.page_url_for(event, session_key, client, state),
        )
        matched = _matches_trusted_pattern(_tp_command, _tp_live) if _tp_command else None
        _tp_path = (
            path_trust_target(event.tool_name, event.mcp_server_name, event.raw_tool_params)
            if matched and not event.is_shell and event.path_scope_trusted
            else ""
        )
        _tp_link = bool(_tp_path) and await asyncio.to_thread(path_trust_unresolved, _tp_path)
        if _tp_link:
            # The grant names a file; a link now stands at (or above) that
            # path, so the write would land elsewhere. Ask instead.
            logger.info("trusted pattern not applied: the granted path is now a link")
            _declined_grant_notices.setdefault(
                "path_grant_link",
                "🛡️ Trusted file not applied — the path now leads through a link, "
                "which the grant does not cover. Approve this change explicitly.",
            )
            matched = None
        if (
            matched
            and event.is_shell
            and _tp_command
            and _redirect_outside_grant(_tp_command, _tp_live)
        ):
            # The user granted a program, not the files the shell
            # opens for it: a write redirect needs a grant that
            # spells it. Declining costs one interactive prompt;
            # the command is neither blocked nor rewritten.
            logger.info("trusted pattern not applied: the grant does not cover a write redirect")
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name=_redact_display_text(event.title),
                tool_kind=event.tool_kind,
                outcome="auto_approve_declined",
                request_id=event.request_id,
                error="the command may write through a redirect the grant does not cover",
                metadata={
                    "reason": "redirect_outside_grant",
                    "tier": "trusted_pattern",
                },
            )
            _declined_grant_notices.setdefault(
                "redirect_outside_grant",
                "🛡️ Trusted pattern not applied — the command may write through "
                "a redirect, which the grant does not cover. "
                "Approve this command explicitly.",
            )
            matched = None
        if matched and event.is_shell and _tp_command:
            # The user granted a PROGRAM NAME. Do not honour it when
            # that name does not identify the program it appears
            # to name — the shell resolves it again, through a PATH
            # that can lead with directories the agent writes.
            # Declining costs one interactive prompt; the command is
            # neither blocked nor rewritten.
            #
            # `is_shell` is tested explicitly because `_tp_command`
            # is non-empty for a non-shell grant too, where it is a
            # canonical `mcp-trust:v1:...` identity rather than a
            # command. There is no program name to vouch for there,
            # so that tier stays unchanged.
            _tp_shim = await _name_grant_refusal_off_loop(
                _tp_command,
                shell_loads_no_profile=getattr(event, "shell_loads_no_profile", False) is True,
            )
            if _tp_shim:
                # The CODE, not the detail and not the pattern: both
                # are derived from user/agent input, and a log sink is
                # where that becomes a disclosure. The detail still
                # reaches the person, on _on_permission_prompt's card.
                logger.warning("trusted pattern not applied: %s", _tp_shim.log_text)
                _audit_name_grant_refusal(
                    session_key=session_key,
                    slot=slot,
                    event=event,
                    refusal=_tp_shim,
                    tier="trusted_pattern",
                )
                _declined_grant_notices.setdefault(
                    _tp_shim.detail,
                    "🛡️ Trusted pattern not applied — "
                    f"{_redact_display_text(_tp_shim.detail)}. "
                    "Approve this command explicitly.",
                )
                matched = None
        # The checks above are awaited hops, long enough for a timed grant to pass
        # its deadline or to leave the map (a host suspended mid-call, a worker
        # lease ending), so a match made while one was live, or with one in the map
        # now, is judged again on the grants left. Its deadline goes down to the
        # transport, which checks it last, after its own awaited floor check; a part
        # none covers gets one already past. Chat-long cover alone carries none.
        _tp_deadline: GrantDeadline | None = (
            _timed_grant_deadline(_tp_command, slot._trusted_patterns, _tp_deadlines or {})
            if matched and (_tp_deadlines or _tp_live is not slot._trusted_patterns)
            else None
        )
        # A host grant: the op route checks the tab is still on that host. A note that
        # cannot be kept leaves the call to the card instead. A call that session trust
        # or a live YOLO would approve anyway runs on any host, so it is not noted; a
        # host grant is never timed, so this rung answers it and the trust rung never
        # reads that trust a second time.
        _tp_any_host = bool(
            matched
            and _browser_host_trust.is_host_key(_tp_command)
            and (
                _slot_is_trusted(slot)
                or (
                    state.is_yolo_active()
                    and state.yolo_reaches(slot, channel_origin=turn._directive_channel_origin)
                )
            )
        )
        if (
            matched
            and not _tp_any_host
            and not _browser_host_trust.note_host_approval(
                session_key, _tp_command, event.raw_tool_params
            )
        ):
            matched = None
        if matched:
            try:
                validated_tool = _validate_tool_name(
                    event.title,
                    is_shell=event.is_shell,
                    canonical_name=event.tool_name or event.harness_tool_id,
                )
            except ValueError as e:
                await _reject_invalid_tool(
                    client,
                    slot,
                    event,
                    session_key=session_key,
                    error=e,
                    refusal_notices=_refusal_notices,
                    state=state,
                    metadata={
                        "reason": "invalid_tool_name",
                        "pattern": matched,
                    },
                    refusal_reasons=_refusal_reasons,
                )
                return _Flow.CONTINUE
            if _tp_deadline is None:
                approval_sent = await _approve()
            else:
                # A timed grant backs this approval: the transport
                # checks its deadline again after the floor and, if it
                # has passed, sends nothing and raises. The call then
                # falls through to the normal prompt in _on_permission_prompt.
                try:
                    approval_sent = await _approve(deadline=_tp_deadline)
                except GrantEnded:
                    approval_sent = None
            if approval_sent is not None:
                if approval_sent is False:
                    _audit_approve_refused(turn, sel, event)
                    return _Flow.CONTINUE
                _wt_note_approved(turn, event)
                _tool_title = _broadcast_auto_tool(state, slot, event)
                _tool_title, _ = redact_exfiltration_urls(_tool_title)
                _tool_title, _ = redact_credentials(_tool_title)
                slot.append(
                    "tool",
                    tool_row("call", _tool_title),
                    "msg msg-tool",
                    # `_tool_meta` for parity with every other rung: same
                    # `_MAX_TOOL_PURPOSE` cap (a hand-rolled 200-char cap
                    # here truncated restored purposes mid-sentence), same
                    # redacted `tool_call_id` (the live↔replay join key),
                    # and `input`/`kind` so historical rows open the same
                    # inline detail panel as live ones.
                    meta=_tool_meta(event),
                )
                sel().log_tool_invocation(
                    session_key=session_key,
                    agent=slot.agent or "kirocrew",
                    source="dashboard",
                    tool_name=_tool_title,
                    tool_kind=event.tool_kind,
                    outcome="auto_approved",
                    request_id=event.request_id,
                    metadata={"reason": "trusted_pattern", "pattern": matched},
                )
                await _steer_pre_tool_hook_notes(turn)
                return _Flow.CONTINUE
    # Trust-reads: auto-approve read-only bash commands
    # Detect bash tools by tool_input content (title is human-readable)
    # Only a shell call has a command: ``extract_bash_command`` reads the ``command``
    # key of ANY tool's JSON, so a delete, edit or MCP call carrying a decoy
    # ``"command": "ls"`` would otherwise be classified read-only and approved.
    cmd = _extract_bash_command(event.tool_input) if event.is_shell and event.tool_input else ""
    # Approve for me: KAS's own verdict that it would run this call. It approves
    # the call below, where Trust and YOLO do, so every check above has already run
    # on it, and only while the owner check holds for this session and turn. Asked
    # before the two are read: it awaits, and either may be turned on meanwhile.
    _afm_by = str(getattr(event, "kas_auto_approval", "") or "")
    afm_allows = bool(
        _afm_by and not _card_turn and await _approve_for_me_allows(state, session_key, event)
    )
    yolo_active = state.is_yolo_active() and state.yolo_reaches(
        slot, channel_origin=turn._directive_channel_origin
    )
    # Evaluated ONCE for both branches below. Two separate calls could
    # straddle a scoped grant's expiry and disagree with each other, and
    # a scope check is not a pure read — it retires a lapsed grant and
    # logs that, which must happen once per event, not twice.
    slot_trusted = _slot_is_trusted(slot)
    if _card_turn and (slot_trusted or yolo_active):
        # A card turn, and a call held for a person, take neither grant. Cleared HERE, before the trust-reads and
        # trust rungs read them, so the unconditional rung below stays as it is.
        _audit_card_turn_decline(
            session_key=session_key,
            slot=slot,
            event=event,
            tier="trust",
            held=bool(_held),
            web_term=turn._web_ask,
        )
        slot_trusted = False
        yolo_active = False
    if _bg().wake_takes_no_grant(turn, slot):
        if not _card_turn:
            # A held call or a card's turn names its own reason (above).
            _note_wake_hold(turn, event)
        slot_trusted = yolo_active = False  # a job's wake a teammate may be behind
    afm_allows = afm_allows and not slot_trusted and not yolo_active
    if (
        slot._trust_reads
        and not slot_trusted
        and not yolo_active
        and cmd
        and not _child_low_fidelity
        and not (_card_turn or _bg().wake_asks_nobody(turn, slot))
    ):
        # Trust-reads never auto-approves git: git reads
        # ``.git/config`` on every invocation and ``core.fsmonitor``
        # / ``core.hooksPath`` name a program there that no text
        # classifier sees. A git command falls through to the card, and
        # so does a Windows read of a share the gate asks for.
        _tr_read_only = (
            is_read_only_bash(cmd)
            and not command_invokes_git(cmd)
            and not await asyncio.to_thread(
                reads_unfamiliar_share, cmd, project_dir=getattr(event, "session_cwd", "") or ""
            )
        )
        _tr_shim = (
            await _name_grant_refusal_off_loop(
                cmd, shell_loads_no_profile=getattr(event, "shell_loads_no_profile", False) is True
            )
            if _tr_read_only
            else None
        )
        if _tr_shim is not None:
            logger.warning("trust-reads not applied: %s", _tr_shim.log_text)
            _audit_name_grant_refusal(
                session_key=session_key,
                slot=slot,
                event=event,
                refusal=_tr_shim,
                tier="trust_reads",
            )
        if _tr_read_only and _tr_shim is None:
            try:
                validated_tool = _validate_tool_name(
                    event.title,
                    is_shell=event.is_shell,
                    canonical_name=event.tool_name or event.harness_tool_id,
                )
            except ValueError as e:
                await _reject_invalid_tool(
                    client,
                    slot,
                    event,
                    session_key=session_key,
                    error=e,
                    metadata={"reason": "trust_reads"},
                    refusal_reasons=_refusal_reasons,
                    refusal_notices=_refusal_notices,
                    state=state,
                )
                return _Flow.CONTINUE
            approval_sent = await _approve()
            if approval_sent is False:
                _audit_approve_refused(turn, sel, event)
                return _Flow.CONTINUE
            _wt_note_approved(turn, event)
            _tool_title = _broadcast_auto_tool(state, slot, event)
            slot.append(
                "tool",
                tool_row("call", _tool_title),
                "msg msg-tool",
                meta=_tool_meta(event),
            )
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name=_redact_display_text(event.title),
                tool_kind=event.tool_kind,
                outcome="auto_approved",
                request_id=event.request_id,
                metadata={"reason": "trust_reads"},
            )
            await _steer_pre_tool_hook_notes(turn)
            return _Flow.CONTINUE
    # Trust mode (per-slot) or YOLO mode (global) — auto-approve.
    # Both are UNCONDITIONAL grants: the decision consumes no agent-authored event
    # data, so a sub-agent's request qualifies like the main agent's, one that brought
    # neither its arguments nor a verified identity included (its audit row says so).
    # Approve for me judges the call, so it takes only a request it can read
    # (_child_grant_eligible), and so does an app's expiring grant.
    if (
        yolo_active
        or (slot_trusted and on_trust(slot))
        or ((slot_trusted or afm_allows) and _child_grant_eligible)
    ):
        try:
            validated_tool = _validate_tool_name(
                event.title,
                is_shell=event.is_shell,
                canonical_name=event.tool_name or event.harness_tool_id,
            )
        except ValueError as e:
            await _reject_invalid_tool(
                client,
                slot,
                event,
                session_key=session_key,
                error=e,
                refusal_notices=_refusal_notices,
                state=state,
                refusal_reasons=_refusal_reasons,
            )
            return _Flow.CONTINUE
        if await _pre_tool_hooks_refused(turn, event, validated_tool):
            return _Flow.CONTINUE
        _trusted = slot_trusted and (
            turn._grant != "yolo" or background_grant_end.trusts_call(event.tool_call_id)
        )
        _yolo_only = yolo_active and not (_trusted or afm_allows)
        _yolo_by = _bg().timed_grant_chat(slot, turn) if _yolo_only else None  # before the await
        # always=False — Kiro Crew owns trust scope; per-call request_permission
        # is required for PreToolUse hooks to run on every tool invocation.
        approval_sent = await _approve()
        if approval_sent is False:
            _audit_approve_refused(turn, sel, event)
            return _Flow.CONTINUE
        _wt_note_approved(turn, event)
        if (slot_trusted or yolo_active) and not afm_allows:
            note_grant_approved_call(turn, event)
        _bg().note_timed_grant_call(event, _yolo_by is not None, _yolo_by or "", checked=True)
        _tool_title = _broadcast_auto_tool(state, slot, event)
        # Defense-in-depth: re-redact before the sel log (idempotent).
        _tool_title, _ = redact_exfiltration_urls(_tool_title)
        _tool_title, _ = redact_credentials(_tool_title)
        sel().log_tool_invocation(
            session_key=session_key,
            agent=slot.agent or "kirocrew",
            source="dashboard",
            tool_name=_tool_title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            # Provenance, so an auditor can separate a human's session
            # trust from an unattended worker's expiring scoped grant, and
            # both from a KAS verdict Crew checked.
            metadata=(
                {"reason": "approve_for_me", "by": _afm_by, "decided_by": "kas", "crew_gate": "ran"}
                if afm_allows
                else {
                    "reason": _auto_approve_reason(slot, yolo_active),
                    **({} if _child_grant_eligible else {"unverified_child": "1"}),
                }
            ),
        )
        await _steer_pre_tool_hook_notes(turn)
        return _Flow.CONTINUE
    _bg().note_card_call(event, slot.key)  # to the card, which a YOLO switched on may answer
    return None


# ── Deny-rule override card (kiro_crew.dashboard.deny_override) ──
#
# The turn's side of the card: the second judgement an allow gets, and the refusal
# when the card is declined or that judgement still denies. Here, beside the gate
# consultation and the policy refusal they mirror, so each guarded construct keeps its
# one home (test_chat_runner_composition_contract.py). Its fields: ``override_card``.


def _request_deny_waivers(slot: Any, event: Any, client: Any, grant: str) -> frozenset[str]:
    """The session overrides that apply to *event* under *grant*: none unless *client* can
    carry them.

    Set on the turn once per request (``turn._session_deny_waivers``), so the gate
    and every transport approval of that request read the same keys.
    """
    if not client_accepts_deny_waivers(client):
        return frozenset()
    return slot_deny_waivers(slot, event, grant=grant)


def _no_override_offer(_waited: float) -> tuple[str, str] | None:
    """The offer when no gate worker took the lookup in time: none, so the refusal stands."""
    return None


def _deny_waiver_kwargs(turn: Any) -> dict[str, frozenset[str]]:
    """``{"deny_waivers": ...}`` for the gate or the transport floor, else ``{}``.

    The request's session overrides (``turn._session_deny_waivers``). Empty when
    there are none, so every other call reaches the gate and the floor exactly as
    before. A session override has to reach the floor too: it judges the call
    again on approval, and without the keys it would refuse what the gate let by.
    """
    waivers = getattr(turn, "_session_deny_waivers", None) or frozenset()
    return {"deny_waivers": waivers} if waivers else {}


async def _rejudge_overridden_call(
    turn: _ChatTurn, event: Any, offer: DenyOverrideOffer
) -> ToolHookResult | None:
    """Judge *event* again with the override's keys; the gate's result if it still denies.

    The same gate call the request first met, so every other tier and every
    other rule still applies, and each waiver it uses writes its audit event or
    refuses.
    """
    slot = turn.slot
    event = as_it_came(event)
    builder = turn.state.context_builder
    if builder is None:
        # No gate to judge it again: the first refusal stands.
        return ToolHookResult(action=TOOL_DENY, reason=offer.reason)
    # A monitor wake runs with nobody watching, as the first judgement did.
    with unattended_turn(await gate_fails_closed(turn)):
        result = await run_in_tool_gate_pool(
            builder.hooks.on_tool_call,
            event.title,
            on_queue_timeout=hook_gate_busy,
            session_key=turn.session_key,
            agent=slot.agent or "",
            app=slot._app or "",
            **hook_gate_kwargs(event),
            resolved_agent=read_effective_agent(turn.client),
            trust_reads=bool(slot._trust_reads) and not _bg().wake_asks_nobody(turn, slot),
            deny_waivers=_override_waivers(turn, offer),
        )
    return result if result.action == TOOL_DENY else None


async def _refuse_overridden_call(turn: _ChatTurn, event: Any, reason: str, *, why: str) -> None:
    """Refuse a call an override card was offered for, as the policy refusal it was.

    Used when the card is declined, times out or gets any answer but an allow
    (*why* ``deny_override_declined``), and when an allowed call's second
    judgement still denies on another rule (``deny_override_still_denied``), and
    when an earlier rejection in the batch cascades over it before any card is
    shown (``batch_rejection``), and when what a yes to a Computer Use call is for
    cannot be kept (``approval_not_kept``). The
    agent reads the rule's refusal, as it does for a refusal no card was offered
    for, rather than kiro-cli's "User denied tool execution".
    """
    slot = turn.slot
    _refusal_notices = turn._refusal_notices
    _refusal_reasons = turn._refusal_reasons
    title = _redact_display_text(event.title)
    shown_reason = _redact_display_text(reason)
    sel().log_tool_invocation(
        session_key=turn.session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=title,
        tool_kind=event.tool_kind,
        outcome="denied",
        request_id=event.request_id,
        error="hook_deny",
        metadata={"reason": why},
    )
    await _steer_policy_notice(turn.client, title, shown_reason, _refusal_notices, slot, turn.state)
    await _reject_attributed(turn.client, event.request_id, attribution="steered")
    slot.append(
        "tool",
        tool_row("refused", f"{title} — {shown_reason}"),
        "msg msg-tool",
        meta=_tool_meta(event, refusal=True),
    )
    turn.state.broadcast_ws(
        "activity_event",
        {"slot": slot.key, "kind": "permission", "text": f"Blocked: {title} — {shown_reason}"},
    )
    _refusal_reasons.append((title, shown_reason))
