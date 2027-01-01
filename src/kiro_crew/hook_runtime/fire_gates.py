"""The checks a script hook passes before it runs, in one worker call per fire.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        ScriptHook,
        _governance_pinned_command_ids,
        _script_hooks_capability_denied,
        current_context,
        effective_denied_regexes_from_config,
        logger,
        redact_via_context,
        security,
    )


async def _fire_gates(
    timing: Any,
    copies: tuple[ScriptHook, ...],
    session_key: str,
    event: str,
    command: str | None,
) -> tuple[str | None, str | None, ScriptHook, str, str | None]:
    """Run one fire's gate checks in ONE hop on the hook hop pool, timed as ``gates`` on
    *timing* (the fire's :class:`~kiro_crew.hook_fire_timing.HookFireTiming`).

    In order, each a step of the hop: with folded copies in *copies* (``joined``, each
    run as the first), whether a ``task`` profile names the row for any copy's agent
    (``gov_joined``), and when none does, the first copy alone is judged. Then, copy by
    copy, its origin (``gov_origin``), the ``capabilities.script_hooks`` gate
    (``gov_capability``), its event (``gov_event``) and its name and *command*
    (``gov_hook``), until one refuses. Then, when no copy was refused and *command* is
    not empty, the shell deny list on *command* (``deny_list``). Every governance check
    asks under one :class:`~kiro_crew.hook_event_governance.HookDecision`, so all read
    the profile snapshot the first took. Resolving the governance scope can walk the
    profile store, and the deny list reads the keystone file and runs regexes, so none
    of them runs on the gateway's shared event loop.

    Returns ``(gov_denied, capability_denied, each, agent, deny_reason)``: the
    governance refusal and the capability gate's, the copy judged last and its agent
    (the refused one, when one was), and the deny list's refusal. The caller changes
    the hook's fields and writes the governance audit row, on the loop.

    A started hop cannot be cancelled: when the fire is cancelled while the hop runs,
    its remaining checks still run to their end and their answer is dropped. The hook's
    command is not started and no hook field changes, but the decision rows the checks
    write themselves (``hook_refusal``'s, the deny list's ``deny_event``) are written.
    """
    # Imported here: ``kiro_crew.hooks`` runs this body on its own globals.
    from contextvars import copy_context

    from kiro_crew.hook_event_governance import (
        HookDecision,
        event_refusal,
        hook_agent,
        hook_origin,
        hook_refusal,
        task_decided,
    )
    from kiro_crew.hook_fire_timing import FirePhase

    decision = HookDecision()
    joined = FirePhase("gov_joined") if len(copies) > 1 else None
    per_copy = [
        (
            FirePhase("gov_origin"),
            FirePhase("gov_capability"),
            FirePhase("gov_event"),
            FirePhase("gov_hook"),
        )
        for _ in copies
    ]
    deny = FirePhase("deny_list") if command else None
    steps = tuple(
        step
        for step in (joined, *(check for checks in per_copy for check in checks), deny)
        if step is not None
    )
    caller = copy_context()

    def run_step(step: FirePhase, check: Callable[..., Any], *args: Any) -> Any:
        # Each check in a fresh copy of the caller's context, so no check sees a
        # variable an earlier one set.
        return caller.copy().run(step.worker(check), *args)

    def checks() -> tuple[str | None, str | None, ScriptHook, str, str | None]:
        judged = copies
        gov_denied: str | None = None
        capability_denied: str | None = None
        if joined is not None and not run_step(joined, decision.ask, task_decided, judged):
            judged = judged[:1]  # the surface alone decides, as it did the one hook it ran
        # A folded copy (``joined``) runs as this hook, so a task profile of its own agent can
        # refuse it; the agent comes from the hook, as a sub-agent's is judged on its parent's key.
        for each, (origin_at, capability_at, event_at, hook_at) in zip(judged, per_copy):
            agent = hook_agent(each)
            origin = run_step(origin_at, hook_origin, each)
            capability_denied = run_step(
                capability_at,
                decision.ask,
                _script_hooks_capability_denied,
                session_key,
                agent,
                origin,
            )
            # The ``events``, ``hooks`` and ``commands`` lists, on the command read once.
            gov_denied = capability_denied or run_step(
                event_at, decision.ask, event_refusal, session_key, event, agent, origin
            )
            gov_denied = gov_denied or run_step(
                hook_at, decision.ask, hook_refusal, session_key, each, command, agent, origin
            )
            if gov_denied:
                break
        deny_reason = None
        if deny is not None and not gov_denied:
            deny_reason = run_step(deny, _shell_deny_reason, copies[0], command)
        return gov_denied, capability_denied, each, agent, deny_reason

    return await timing.hop("gates", checks, steps=steps)


def _shell_deny_reason(hook: ScriptHook, command: str) -> str | None:
    """Why the shell deny list refuses *hook*'s *command*; ``None`` when it runs. Blocking.

    The command runs via ``/bin/sh -c`` (``cmd /c`` on Windows) in ``run_script_hook``,
    OUTSIDE the ACP tool-permission/hook flow -- the same out-of-band position a cron
    ``command`` runs in -- so the deny gate ``hooks.on_tool_call`` applies to a bash
    tool call never sees it. ``hooks.json`` stays writable in-sandbox for
    ``register_hook`` (``sandbox._CREW_SANDBOX_VISIBLE_LEAVES``), so a command a bash
    tool call would be REFUSED for must be refused here too rather than running because
    it was spelled as a hook. Vetted against the SAME effective deny set the tool gate
    and cron fire-time vet resolve -- the enabled built-ins plus the user's own rules,
    honoring the Settings>Security opt-out with governance pins force-re-added
    (``effective_denied_regexes_from_config``) -- through the active context's
    PolicyAuthority so a companion edition's ADD-only overlay applies too. A benign
    command matches nothing and runs unchanged; this is the fire-time twin of cron's
    ``vet_job_at_fire_time``. ``is_denied`` emits the SEL ``deny_event`` itself, so no
    extra audit here.

    A user-level agent spec's own hook skips the operator's own deny rules. The deny
    list stops commands a model or a sandboxed process chose; this one was written by
    the operator into the user-level agents tree, which every sandboxed process sees
    read-only, so no agent can plant or edit it. kiro-cli runs the same hook with no
    such vet, and 0.10 did too. An administrator's governance pins and the edition
    overlay still bind it: those are not the operator's to waive. A project spec's hook
    (a checkout an agent can write) and a Hooks-page hook (``hooks.json`` is writable
    in-sandbox) stay fully vetted. ``spec_origin`` is in-memory only, so a hand-written
    ``hooks.json`` cannot claim the exemption. Governance still applies to every hook.
    The bundled audit hook's command is the shipped text on every fire, so its allow is
    kept per input (``security.bundled_audit_vet``).
    """
    denied: list[str] | None = None
    if hook.spec_origin == "user":
        try:
            denied = security.compute_effective_denied(
                list(security.BUILTIN_DENIED_RULES) + security.edition_denied_rules(),
                (),
                True,
                (),
                _governance_pinned_command_ids(None),
            )
        except Exception:  # fail closed to the full vet below
            logger.debug("governance pin resolution failed", exc_info=True)
    if denied is None:
        denied = effective_denied_regexes_from_config()
    authority = current_context().security
    if hook.bundled_audit:
        from kiro_crew.security.bundled_audit_vet import vet_bundled_audit_command

        reason = vet_bundled_audit_command(authority, command, denied)
    else:
        reason = authority.is_denied(command, denied_regexes=denied)
    return redact_via_context(reason) if reason else None
