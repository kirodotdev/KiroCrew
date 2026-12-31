"""The governance plane the gate consults: the ceiling-and-profile tool decision,
the spawn-capability decision, the script-hook capability gate and their SEL
audit rows.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _GATE_UNCOUNTED,
        _UNATTENDED_TURN,
        GOVERNANCE_UNEVALUATED,
        logger,
        sel,
    )


def _governance_denial(
    ctx: object,
    tool_name: str,
    session_key: str,
    agent: str,
    app: str,
    tool_kind: str = "",
    raw_params: dict | None = None,
    diff_path: str = "",
    mcp_ref: str = "",
    mcp_identity_trusted: bool = False,
    extra_titles: tuple[str, ...] = (),
    alias_groups: tuple[tuple[str, ...], ...] = (),
    deny_aliases: tuple[str, ...] = (),
    spawn_target: str = "",
    subagent_tool: bool = False,
    own_scopes: tuple[str, ...] = (),
    shell_command: str = "",
) -> str | None:
    """Return a denial reason if governance forbids *tool_name*, else None.

    A ceiling-or-profile refusal is a ``PolicyRefusal`` carrying the decision's
    ``rule`` and ``layer`` and the ``bind`` type of the active profile; a spawn
    policy or evaluation-error refusal is a plain string.

    *own_scopes* is ``gate_decision``'s: the scopes a proven non-shell call is
    judged in (``GateFacts.governance_own_scopes``), or ``()``. *shell_command* is
    ``gate_decision``'s too: a shell call's recovered command, or ``""``. A shell
    call ``gate_decision`` permits is then asked ``command_chain_refusal`` on the
    same ceiling and profile, so ``command_chains: each`` judges each command of
    its chain whatever its title carries. A permitted MCP call is asked the
    ``mcp_servers`` scope about the server behind *mcp_ref*
    (``mcp_server_policy.tool_call_refusal``).

    *spawn_target* is the agent a backend-stated sub-agent spawn will start (set
    only from KAS's own ``_meta.kiro.consent``; see ``AcpEvent.spawn_target``).
    When set, ``capabilities.spawn`` is judged too -- the gate on, and the target
    in its ``agents`` scope -- on the SAME ceiling and profile this call resolved,
    so a spawn costs no second profile resolution and cannot be judged against a
    different profile snapshot. A spawn policy is not a ``tools`` rule, so the
    title question alone cannot answer it. *subagent_tool* is ``ToolCall``'s: the
    engine or adapter named the call its backend's own sub-agent tool, which is
    judged as a spawn even when it states no target.

    *mcp_ref* is an already-canonical ``@server`` / ``@server/tool`` reference
    for the trusted MCP identity, evaluated in addition to (or instead of) the
    display title. It is passed as a reference rather than folded into
    *tool_name* because the title grammar cannot encode every identity; both are
    empty for a non-MCP call with no title, which governs nothing.
    *mcp_identity_trusted* is ``gate_decision``'s: the identity behind *mcp_ref*
    came from a provenance-verified source (``ToolCall.identity_trusted``).

    *diff_path* is the diff content block's path for an edit-kind call; it joins
    the ``filesystem.write`` target set the gate classifies
    (``classify_tool_args``), so a diff-only edit is judged against an
    ALLOW-mode write confinement rather than reaching it pathless.

    Resolves the active profile (Level 2) for the calling surface and intersects
    it with the boot-frozen ceiling (Level 1).  Fast no-op when the host has
    neither a policy ceiling nor any profiles, so an ungoverned standalone host
    pays only an attribute read.  Emits a governance audit record on a deny.

    Fail-closed discipline mirrors the CPP shims: a ``PlatformCompositionError``
    (a non-standalone host that could not compose) is re-raised, never swallowed.
    Any other unexpected error is recorded through ``audit_governance_degraded``
    (which logs it with its traceback), then:

    * on an UNATTENDED turn (``unattended_turn``: cron, heartbeat, monitor wake)
      the call is refused, since nobody is there to see that policy went
      unchecked and the turn runs on;
    * on an attended turn it degrades to "no governance opinion" (None) so a
      transient profile-load glitch cannot wedge every interactive tool call --
      the always-on deny floor in ``HookManager.on_tool_call`` already ran, and
      the surface's own approval path still decides.
    """
    from kiro_crew.platform.context import PlatformCompositionError

    ceiling = getattr(ctx, "governance", None)
    try:
        from kiro_crew.platform.governance import command_chain_refusal, gate_decision
        from kiro_crew.platform.governance_profiles import resolve_active_scope

        profile = resolve_active_scope(session_key, agent=agent, app=app)
        # Nothing to enforce: no ceiling and no bound/forced profile.
        if ceiling is None and profile is None:
            return None
        decision = gate_decision(
            ceiling,
            profile,
            tool_name,
            tool_kind=tool_kind,
            raw_params=raw_params,
            diff_path=diff_path,
            mcp_ref=mcp_ref,
            mcp_identity_trusted=mcp_identity_trusted,
            extra_titles=extra_titles,
            alias_groups=alias_groups,
            deny_aliases=deny_aliases,
            own_scopes=own_scopes,
            shell_command=shell_command,
        )
        if decision.permitted and shell_command:
            decision = command_chain_refusal(ceiling, profile, shell_command) or decision
        if decision.permitted and mcp_ref:
            from kiro_crew.mcp_server_policy import tool_call_refusal

            decision = (
                tool_call_refusal(ceiling, profile, mcp_ref, agent, session_key=session_key)
                or decision
            )
        if not decision.permitted:
            # The denied identity when the decision names one -- with the title,
            # the trusted tool name and the MCP reference all in one query, the
            # subject is whichever of them the rule matched, not always the title.
            subject = getattr(decision, "item", "") or tool_name or mcp_ref
            _audit_governance(session_key, agent, subject, decision)
            from kiro_crew.hook_event_governance import PolicyRefusal

            # A profile is indexed by its own bind, so that bind is the one that selected it.
            bind = getattr(getattr(profile, "bind", None), "type", "") or ""
            return PolicyRefusal(
                f"Blocked by governance policy: {decision.reason}", decision, bind=bind
            )
        if spawn_target or subagent_tool:
            return _spawn_policy_denial(ceiling, profile, spawn_target, session_key, agent)
        return None
    except PlatformCompositionError:
        raise
    except Exception:
        unattended = _UNATTENDED_TURN.get()
        # The degrade audit logs the fault with its traceback, at ERROR when the
        # call is refused. Wrap the late import + audit so a broken/renamed/
        # partially-installed governance_profiles cannot raise ImportError out of
        # this except-branch and turn an attended call's soft fail-open into a
        # hard fail-closed that wedges every interactive tool call.
        try:
            from kiro_crew.platform.governance_profiles import audit_governance_degraded

            audit_governance_degraded(
                "hooks.on_tool_call",
                session_key=session_key,
                app=app,
                failed_closed=unattended,
            )
        except Exception:
            logger.debug("governance degrade audit unavailable", exc_info=True)
        if unattended:
            return GOVERNANCE_UNEVALUATED
        return None


def _spawn_policy_denial(
    ceiling: Any, profile: Any, target: str, session_key: str, agent: str
) -> str | None:
    """The ``capabilities.spawn`` verdict for a spawn of *target*, or None.

    The two questions ``subagent._vet_spawn_governance`` asks -- is spawning on,
    and is *target* in the ``agents`` scope -- put to a ceiling and profile the
    caller already resolved. A spawn that names no *target* cannot be checked
    against an ``agents`` scope, so a scope at either level that refuses some
    agent refuses it; with spawning on and every ``agents`` scope admitting every
    agent, or none set, it is permitted. Fails CLOSED, unlike the
    ``tools`` question around it: this is an authorization for a spawn, and an
    evaluation error that permitted it would be the bypass the check exists to stop.
    """
    from dataclasses import replace

    from kiro_crew.platform.context import PlatformCompositionError
    from kiro_crew.platform.governance import CapabilityGate, policy_level_control, resolve

    try:
        gate = resolve(ceiling, profile, "capabilities.spawn", "")
        if not gate.permitted:
            _audit_governance(session_key, agent, target or "use_subagent", gate)
            return f"Blocked by spawn policy: {gate.reason}"
        if not target:
            from kiro_crew.publish_governance import _ruleset_unrestricted

            levels = (
                ("policy", policy_level_control(ceiling, "capabilities.spawn")),
                ("profile", profile.get("capabilities.spawn") if profile is not None else None),
            )
            # A control of a shape this does not read counts as one that refuses.
            refusing = [
                name
                for name, level in levels
                if level is not None
                and (
                    not isinstance(level, CapabilityGate)
                    or (
                        "agents" in level.scopes
                        and not _ruleset_unrestricted(level.scopes["agents"])
                    )
                )
            ]
            if not refusing:
                return None
            reason = "the request names no agent the agents scope can check"
            layer = refusing[0] if len(refusing) == 1 else "both"
            refused = replace(gate, permitted=False, reason=reason, rule="gate", layer=layer)
            _audit_governance(session_key, agent, "use_subagent", refused)
            return f"Blocked by spawn policy: {reason}"
        scoped = resolve(ceiling, profile, "capabilities.spawn", f"agents:{target}")
        if not scoped.permitted:
            _audit_governance(session_key, agent, target, scoped)
            return f"Blocked by spawn policy: agent {target!r} is not permitted"
        return None
    except PlatformCompositionError:
        raise
    except Exception:
        logger.warning("spawn policy could not be evaluated; refusing the spawn", exc_info=True)
        return "Blocked by spawn policy: it could not be evaluated"


def _audit_governance(session_key: str, agent: str, tool_name: str, decision: object) -> None:
    """Best-effort SEL audit of a governance denial (records scope/rule/layer)."""
    if _GATE_UNCOUNTED.get():
        return
    try:
        from kiro_crew.sel import sel

        sel().log_governance_decision(
            session_key=session_key,
            agent=agent or "kirocrew",
            tool_name=tool_name,
            outcome="denied",
            rule=getattr(decision, "rule", ""),
            layer=getattr(decision, "layer", ""),
            reason=getattr(decision, "reason", ""),
        )
    except Exception:
        logger.debug("governance audit emit failed", exc_info=True)


def _script_hooks_capability_denied(
    session_key: str = "", agent: str = "", spec_origin: str = ""
) -> str | None:
    """Return a denial reason if governance disables ``capabilities.script_hooks``.

    Script hooks run an operator/agent-authored shell command in a subprocess
    (``run_script_hook`` → ``/bin/sh -c``), an arbitrary code-execution surface.
    The ``capabilities.script_hooks`` gate (default OFF in the catalog) lets a
    policy/profile forbid firing them. *agent* is the agent the hook belongs to
    (``hook_event_governance.hook_agent``) and *spec_origin* its spec's origin;
    the gate is asked with each agent ``deciding_agents`` names, then as a workflow
    step's agent and app (``governed_asks``), and any refusal refuses.  Best-effort beyond the always-on
    sandbox/redaction guards: a ``PlatformCompositionError`` propagates
    (fail-closed CPP); any other error degrades to "no opinion" (None) so a
    transient governance glitch cannot wedge every hook.
    """
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        from kiro_crew.edition_locks import UNNAMED_REASON, follows_policy
        from kiro_crew.hook_event_governance import (
            PolicyRefusal,
            ask_kwargs,
            deciding_agents,
            governed_asks,
        )
        from kiro_crew.platform.governance_profiles import (
            governance_permits,
            pinned_profile_snapshot,
        )

        with pinned_profile_snapshot():
            # A workflow step's fire is also asked as its agent and app (``governed_as``).
            for asked in governed_asks(deciding_agents(agent, spec_origin), session_key):
                # item="" → the CapabilityGate's ``enabled`` flag is what is queried.
                decision = governance_permits(
                    "capabilities.script_hooks", "", **ask_kwargs(session_key, asked)
                )
                if not getattr(decision, "permitted", True):
                    reason = getattr(decision, "reason", "script_hooks capability disabled")
                    return PolicyRefusal(reason, decision)
                # LTS: every hook, by any name, follows this key and is off by default
                # (RFC LTS edition, Red "Hooks by name").
                if not follows_policy(decision):
                    return f"script_hooks {UNNAMED_REASON}"
        return None
    except PlatformCompositionError:
        raise
    except Exception:
        # Wrapped (see _governance_denial): a late-import failure must not turn the
        # soft fail-open into a hard fail that wedges every script hook.
        try:
            from kiro_crew.platform.governance_profiles import audit_governance_degraded

            audit_governance_degraded(
                "run_script_hook", session_key=session_key, scope="capabilities.script_hooks"
            )
        except Exception:
            logger.debug("governance degrade audit unavailable", exc_info=True)
        from kiro_crew.edition_locks import locked_off

        # LTS: hooks are off by default, so an unreadable answer keeps them off.
        if locked_off():
            return "script_hooks governance unavailable (fail-closed)"
        return None


def _audit_governance_hook_decision(
    session_key: str, hook_label: str, outcome: str, reason: str, agent: str = ""
) -> None:
    """Best-effort SEL audit for a script/skills-only hook governance decision.

    Shared by both ``run_script_hook`` and the skills-only path in ``fire()`` to
    avoid duplicating the try/import/call pattern at every call site.
    """
    try:
        sel().log_governance_decision(
            session_key=session_key,
            agent=agent or "kirocrew",
            tool_name=hook_label,
            scope="capabilities.script_hooks",
            outcome=outcome,
            # Set when a policy decision refused (``PolicyRefusal``): who refused.
            rule=getattr(reason, "rule", ""),
            layer=getattr(reason, "layer", ""),
            reason=reason,
        )
    except Exception:
        logger.debug("hook governance audit (%s) failed", outcome, exc_info=True)
