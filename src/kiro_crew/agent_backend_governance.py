"""Which ACP harness THIS DEPLOYMENT may select — the ``agent_backend`` scope.

Two different questions decide whether a backend can be chosen:

* **Can this build serve it?** ``acp_backends.selectable_backends()`` — a capability
  fact contributed by the edition that registered the provider. Not governable: a
  policy cannot conjure a harness the build has no code for.
* **May this deployment select it?** the ``agent_backend`` governance scope,
  answered here, so a managed fleet can qualify one harness and bound the rest.

## Where this is enforced, and why it is the only place it can be

By NARROWING the registry itself — :func:`narrow_selectable_backends`, driven from
``bootstrap_context`` after ``set_context`` and after every edition's
``register_acp_backends``, so the first session already sees the policy.

Nothing downstream gains a check: the single selectability gate
``resolve_selected_backend`` already reads ``selectable_backends()`` per call, so a
persisted value the policy denies degrades to the floor with a logged reason on the
next load, and the PATCH allowlist, ``GET /api/config/schema`` and the provider
factory all inherit the narrowed answer for free.

## What this promise covers, and what it deliberately does not

The set is decided at GATEWAY START. A ceiling installed mid-process — a fleet policy
picked up by ``policy_distribution``'s poll thread, or ``refresh_now()`` from the CLI —
does NOT re-derive it, and that is a choice rather than an oversight.

Recomputing the registry on that path would bind the new ceiling for backend
SELECTION while leaving sessions and pooled providers already running a now-denied
harness untouched. That is an enforcement that reads as complete and is not, which is
worse than a narrow promise kept: an operator would see the option disappear and
conclude the harness had stopped being used. Retiring live work needs a
session-lifecycle path that does not exist yet, so this scope promises only what it can
keep — a policy change binds on the next gateway start — and says so in the dashboard
panel and in ``docs/system-specs/modules/governance.md``.

The recompute is nevertheless ``baseline - denied`` ASSIGNED not subtracted
(:func:`~kiro_crew.acp_backends.apply_selectable_denials`), so it is idempotent and
restores what a stricter earlier pass removed. That costs nothing at boot and means
adding the runtime call site, once retirement exists, is a one-line change rather than
a redesign.

Three documented invariants make every other position wrong, which is worth stating
because a per-call check reads as the more obvious design:

* **H3** — the one gate ``resolve_selected_backend`` runs inside
  ``KiroCrewConfig.load()`` and must never read the platform context, because
  ``current_context()``'s lazy branch loads config and would re-enter that load.
* **H4** — selectability has exactly ONE gate. A second derivation (an intersection
  in the dashboard handler, say) is the drift a registry replaced in the first place.
* **H13** — the Kiro construction path gains no conditional, no new required
  argument and no new failure mode in service of an adapter, and it names
  ``create_provider_factory`` as a constrained site.

Narrowing at the registry satisfies all three: the context is installed before the one
call site runs (so no re-entrant load), the registry stays the single source, and no
call site changes.

## Additive over a floor

``{"agent_backend": {"mode": "allow", "allow": ["claude"]}}`` means **also allow
claude**, not **only claude**: an allow list that omits
:data:`~kiro_crew.acp_backends.GOVERNANCE_FLOOR_BACKEND` (KAS) keeps it. Outside an
LTS build (``acp_backends.floor_is_deniable``) a deny that NAMES the floor removes
it: a deny-mode ``kas`` denied KAS before the Kiro CLI harness was removed, and
keeps doing so, and a deny of ``kiro`` denies it too (:func:`_floor_explicitly_denied`).
The floor stays in the set when nothing else would be left, where its spawn still
refuses (``backends.floor_denied_by_policy``), and on an evaluation error. In an
LTS build no rule can remove it. The exclusive reading was
rejected because it can empty the selectable set, and an install with no startable
harness cannot be repaired from the dashboard — the trust-root policy is the one file
the dashboard may not write.

## Disposition on error: closed, which here does not mean bricked

A governance error denies a non-floor backend it was evaluating and keeps the
floor (:func:`_floor_explicitly_denied`). That is fail-closed (an unqualified
harness never becomes selectable on an unreadable policy) while still leaving the
floor selectable, which is only true BECAUSE of the floor: without it, closed and
bricked would be the same state. A floor kept without the scope's permit is
audited as allowed under its own rule (:data:`FLOOR_KEPT_RULE`), never with the
refusing decision's fields. An error that stops the whole recompute does the same
when a policy or profile constrains this scope (only the floor stays), and changes
nothing when none does.
"""

from __future__ import annotations

import logging

from kiro_crew.acp_backends import (
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_KNOWN,
    POLICY_ID_BY_BACKEND,
    apply_selectable_denials,
    floor_is_deniable,
    governance_floor_backend,
    registered_backends,
    selectable_backends,
)

logger = logging.getLogger(__name__)

#: Scope key in ``SCOPE_CATALOG``. Named once so the reader, the audit record and
#: the deny message cannot spell it differently.
SCOPE = "agent_backend"


def _policy_id(backend: str) -> str:
    """Policy-facing spelling of *backend*.

    Unknown ids pass through verbatim rather than raising: this is a gate, and an id
    it does not recognize must reach the scope to be judged (where an allow-mode rule
    denies it by omission), not bypass the gate on a KeyError.
    """
    return POLICY_ID_BY_BACKEND.get(backend, backend)


#: Audit ``rule`` of a floor kept although the scope did not permit it: no rule
#: denied ``kas`` or ``kiro`` by name (an allow list that omits it, a disabled
#: scope), or the evaluation failed. Distinct from every ``Decision.rule`` so a
#: log query never reads such a keep as the policy allowing KAS.
FLOOR_KEPT_RULE = "floor-kept"
#: Audit ``layer`` of those records: the floor rule decided, not a policy layer.
FLOOR_KEPT_LAYER = "floor"
FLOOR_KEPT_NO_DENY_REASON = (
    "KAS kept as the governance floor: the policy does not permit it, but no rule "
    "denies 'kas' or 'kiro' by name"
)
FLOOR_KEPT_ERROR_REASON = "KAS kept as the governance floor: the policy could not be evaluated"
#: Audit ``reason`` of a backend removed because the recompute itself failed under a
#: policy that constrains this scope (:func:`_floor_only`).
RECOMPUTE_ERROR_REASON = (
    "removed: the agent_backend recompute failed under a policy that constrains it"
)


def _audit_floor_kept(floor: str, reason: str) -> None:
    """Record a floor kept by the floor rule, with that rule's own fields."""
    _audit(
        floor,
        None,
        True,
        rule=FLOOR_KEPT_RULE,
        layer=FLOOR_KEPT_LAYER,
        reason=reason,
    )


def _audit(
    backend: str,
    decision: object,
    permitted: bool,
    *,
    rule: str | None = None,
    layer: str | None = None,
    reason: str | None = None,
) -> None:
    """Record ONE governance decision on the security event log; never raise.

    Both directions, unlike the publish gate which audits denials only. That gate
    is evaluated per candidate row on every panel open, so auditing permits would
    turn an authorization log into a page-view log; this runs once per process boot
    (every process that calls ``boot_platform``) and not when a ceiling is pushed,
    since ``apply_ceiling`` does not re-narrow, so its volume follows process starts
    (for example each CLI command, MCP server process and script cron run), not
    requests or panel opens — and "which harnesses did this deployment admit" is the
    question an operator actually reconstructs afterwards, which a denials-only log
    cannot answer.

    ``"allowed"``/``"denied"`` is the vocabulary ``log_governance_decision`` pins in
    its own docstring (``sel.py``) and the one the canonical helper
    (``governance_profiles``) emits. A local spelling like ``"permitted"`` would make
    this scope's records the only ones a log query for allowed decisions misses.

    ``rule``, ``layer`` and ``reason`` replace the decision's own fields when the
    outcome was not the decision's (:func:`_audit_floor_kept`).
    """
    try:
        from kiro_crew import sel as _sel_mod

        _sel_mod.sel().log_governance_decision(
            session_key=_host_session_key(),
            tool_name=f"agent_backend:{_policy_id(backend)}",
            scope=SCOPE,
            item=_policy_id(backend),
            outcome="allowed" if permitted else "denied",
            rule=rule if rule is not None else str(getattr(decision, "rule", "") or ""),
            layer=layer if layer is not None else str(getattr(decision, "layer", "") or ""),
            reason=reason if reason is not None else str(getattr(decision, "reason", "") or ""),
        )
    except Exception:
        logger.debug("agent_backend governance audit failed for %r", backend, exc_info=True)


def _host_session_key() -> str:
    """``HOST_SESSION_KEY`` — the sentinel for an in-process host action.

    NOT the empty string, which is the whole point: an empty key classifies to
    surface ``unknown`` and matches no profile, so a host-bound profile
    (``bind: {type: surface, id: host}``) would be silently ignored and the harness
    it denies would stay selectable. Resolved through a deferred import because this
    module is imported from ``bootstrap`` at boot and must not pull the platform
    tree onto that path at module load.
    """
    from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY

    return HOST_SESSION_KEY


def _scope_permits(backend: str) -> bool:
    """Ask the ``agent_backend`` scope about ONE non-floor backend, and audit it.

    Bound to the HOST surface (see :func:`_host_session_key`) — this is an
    in-process boot-time decision with no user-facing surface behind it, the same
    binding the app-activation and messaging host gates use.

    Fails closed on any error. ``governance_permits(fail_closed=True)`` produces the
    DENY for errors raised inside it; the ``except`` here covers what it does not
    swallow (an absent platform context, an import failure).
    """
    try:
        from kiro_crew.platform.governance_profiles import governance_permits

        decision = governance_permits(
            SCOPE,
            _policy_id(backend),
            session_key=_host_session_key(),
            fail_closed=True,
        )
        permitted = bool(getattr(decision, "permitted", False))
        _audit(backend, decision, permitted)
        return permitted
    except Exception:
        logger.debug(
            "agent_backend governance evaluation failed for %r; denying", backend, exc_info=True
        )
        _audit(backend, None, False)
        return False


def _floor_explicitly_denied(floor: str) -> bool:
    """Whether the ``agent_backend`` scope names *floor* in a deny. Audited; never raises.

    Only an explicit deny counts (``Decision.explicit_deny``): an allow list that
    omits the floor keeps it, as it kept the Kiro CLI floor before, and an
    evaluation that fails keeps it too, so an unreadable policy never leaves the
    install with less than it had.

    The floor is KAS, and the removed Kiro CLI harness's id ``kiro`` names KAS too
    (the maintainer ruling the RFC that drops kiro-cli records), so a deny of
    either id denies it. Both are asked through the scope's own matcher, so a rule
    denies ``kiro`` in every spelling and pattern it already matched, and no
    policy document is rewritten.
    """
    try:
        from kiro_crew.platform.governance_profiles import governance_permits

        floor_decision = None
        for backend in (floor, ACP_BACKEND_KIRO):
            decision = governance_permits(
                SCOPE, _policy_id(backend), session_key=_host_session_key(), fail_closed=True
            )
            if floor_decision is None:
                floor_decision = decision
            denied = not getattr(decision, "permitted", True) and bool(
                getattr(decision, "explicit_deny", False)
            )
            if denied:
                if backend != floor:
                    logger.warning(
                        "agent_backend: the policy denies 'kiro' (the removed Kiro CLI "
                        "harness); it denies KAS, which a 'kiro' choice runs on"
                    )
                # One record for the floor, carrying the decision that denied it.
                _audit(floor, decision, False)
                return True
        if getattr(floor_decision, "permitted", False):
            # Allowed: the record carries the floor's own decision, not the removed id's.
            _audit(floor, floor_decision, True)
        elif _is_evaluation_error(floor_decision):
            _audit_floor_kept(floor, FLOOR_KEPT_ERROR_REASON)
        else:
            _audit_floor_kept(floor, FLOOR_KEPT_NO_DENY_REASON)
        return False
    except Exception:
        logger.debug("agent_backend governance evaluation failed for the floor", exc_info=True)
        _audit_floor_kept(floor, FLOOR_KEPT_ERROR_REASON)
        return False


def _is_evaluation_error(decision: object) -> bool:
    """Whether *decision* is the DENY ``governance_permits`` returns on an error."""
    from kiro_crew.platform.governance_profiles import GOVERNANCE_ERROR_REASON

    return str(getattr(decision, "reason", "") or "").startswith(GOVERNANCE_ERROR_REASON)


def narrow_selectable_backends() -> list[str]:
    """Recompute which backends this deployment may select. Returns what was removed.

    Called from ``bootstrap_context`` only (after the context installs and every
    edition has finished registering), so once per process boot;
    ``policy_distribution.apply_ceiling`` deliberately does not call it (see the
    module docstring). It sits outside ``KiroCrewConfig.load()``, so
    ``governance_permits`` can read the ceiling without re-entering that load.

    Iterates the BASELINE, not the currently-selectable set: asking the narrowed set
    what to narrow is how a one-way ratchet gets built, and it is exactly what made
    the earlier destructive version unable to restore a loosened policy.

    The floor is skipped, not asked about, in a build that keeps it undeniable (LTS).
    Elsewhere it is removed only by an explicit deny of its id
    (:func:`_floor_explicitly_denied`), never by an allow list that omits it;
    ``apply_selectable_denials`` still keeps it when nothing else would be left.
    Never raises: a boot that aborts because a policy could not be evaluated
    is worse than one that starts on the floor alone.
    """
    try:
        floor = governance_floor_backend()
        denied = {
            backend
            for backend in sorted(registered_backends())
            if backend != floor and not _scope_permits(backend)
        }
        if floor_is_deniable() and _floor_explicitly_denied(floor):
            denied.add(floor)
        removed = sorted(apply_selectable_denials(denied))
        if removed:
            logger.info(
                "agent_backend policy removed %s from the selectable set; selectable now: %s",
                ", ".join(repr(_policy_id(b)) for b in removed),
                ", ".join(repr(b) for b in sorted(selectable_backends())),
            )
        return removed
    except Exception:
        if not _scope_governed():
            logger.warning("narrow_selectable_backends failed; registry unchanged", exc_info=True)
            return []
        logger.warning(
            "narrow_selectable_backends failed under an agent_backend policy; "
            "only the floor stays selectable",
            exc_info=True,
        )
        return _floor_only()


def _scope_governed() -> bool:
    """Whether the policy ceiling or a loaded profile constrains this scope at all.

    For the error path of :func:`narrow_selectable_backends`: an install with neither
    keeps every harness on an error, as before. One that cannot be read counts as
    governed, as ``governance.mcp_scope_governed_now`` does.
    """
    try:
        from kiro_crew.platform.context import current_context
        from kiro_crew.platform.governance import _ruleset_has_an_opinion
        from kiro_crew.platform.governance_parts.evaluator import policy_level_control
        from kiro_crew.platform.governance_profiles import any_configured_profile_constrains

        ceiling = getattr(current_context(), "governance", None)
        if _ruleset_has_an_opinion(policy_level_control(ceiling, SCOPE)):
            return True
        return any_configured_profile_constrains(SCOPE)
    except Exception:  # noqa: BLE001 -- cannot tell -> governed
        logger.warning("cannot resolve the governance ceiling or profiles for agent_backend")
        return True


def _floor_only() -> list[str]:
    """Leave only the floor selectable, as a policy evaluation error does per backend.

    Denies every known id but the floor, so it needs no registry read (the read
    that may have failed). A floor the policy explicitly denies stays denied
    (:func:`_floor_explicitly_denied`), so its spawn still refuses. Each removal is
    audited under :data:`RECOMPUTE_ERROR_REASON`. Never raises.
    """
    try:
        floor = governance_floor_backend()
        denied = set(ACP_BACKENDS_KNOWN) - {floor}
        if floor_is_deniable() and _floor_explicitly_denied(floor):
            denied.add(floor)
        removed = sorted(apply_selectable_denials(denied))
        for backend in removed:
            _audit(backend, None, False, rule="recompute-error", reason=RECOMPUTE_ERROR_REASON)
        if removed:
            logger.warning(
                "agent_backend: removed %s after the recompute failed; selectable now: %s",
                ", ".join(repr(_policy_id(b)) for b in removed),
                ", ".join(repr(b) for b in sorted(selectable_backends())),
            )
        return removed
    except Exception:
        logger.warning("agent_backend: could not narrow to the floor", exc_info=True)
        return []


__all__ = ["SCOPE", "narrow_selectable_backends"]
