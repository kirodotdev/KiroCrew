"""The security floor every ACP permission approval passes through.

Each consumer of a permission request (dashboard, Slack, channels, cron,
subagents, ...) is expected to consult ``HookManager.on_tool_call`` and refuse
a ``TOOL_DENY`` before it approves. That is a per-consumer duty, and a consumer
that forgets it approves a call the deny floor refuses everywhere else.

The two transports that can send an ``allow`` answer -- ``AcpClient`` and
``SessionHandle`` -- call :func:`refusal_for` inside ``approve_tool``, so the
always-on security tiers (the denied-command floor, the sensitive-path read and
write checks, the unverifiable-shell refusal) hold for every consumer, whether
or not it wired the gate.

Only a SECURITY deny refuses at the transport. The governance ceiling is a
POLICY deny that depends on the calling surface's identity (session, agent,
app), which a transport does not know, so asking it here with an empty identity
could refuse a call the consumer's own identity-aware check allowed. Governance
stays the consumer's job; the transport floor is the part that needs no
identity. A consumer that has an identity (the Agent-Channels loop) calls the
same :func:`refusal_for` with it and ``security_only=False``, so there is one
gate-consultation body for both.

A caller can also withdraw an approval it asked for. Both ``approve_tool``
methods take an optional ``withdraw_if`` predicate and read it after each of
their own awaits: after the floor's thread hop, and under the write lock right
before the answer is written. Once it holds, nothing is written, the request's
records are put back as they were, and :class:`ApprovalWithdrawn` is raised, so
the request is still pending and the caller answers it once.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from typing import Any

from kiro_crew import hooks as hooks_mod
from kiro_crew import sel as sel_mod
from kiro_crew.config import KiroCrewConfig, load_memo
from kiro_crew.deny_notice import (
    DENY_CAUSE_CHECK_FAILED,
    DENY_CAUSE_NO_ALLOW_OFFERED,
    HostSaid,
)
from kiro_crew.hooks import hook_gate_kwargs

logger = logging.getLogger(__name__)

#: SEL outcome for an approval the transport floor turned into a rejection.
OUTCOME_REJECTED_TRANSPORT_FLOOR = "rejected_transport_floor"

#: SEL outcome written before an audit-or-deny approval reaches the transport.
OUTCOME_PENDING_APPROVAL = "approval_pending"

#: Refusal for an approval of a request id the transport recorded no event for.
REASON_NO_EVENT = HostSaid(
    "Blocked: no permission request was recorded for this id", DENY_CAUSE_CHECK_FAILED
)

#: Refusal when the backend's request holds no allow of the kind asked for. The
#: transports keep it beside the floor's own reasons, for the caller's audit row.
REASON_NO_ALLOW_OFFERED = HostSaid(
    "the backend's request offered no way to allow this one call", DENY_CAUSE_NO_ALLOW_OFFERED
)

#: Refusal when the gate itself cannot be built or consulted.
REASON_GATE_UNAVAILABLE = HostSaid(
    "Blocked: the tool security gate could not be consulted", DENY_CAUSE_CHECK_FAILED
)
REASON_LOG_UNAVAILABLE = "[reason unavailable]"


class ApprovalWithdrawn(Exception):
    """An approval its caller withdrew before any of it was written.

    Raised by ``approve_tool`` when its ``withdraw_if`` holds (see the module
    docstring). The request is still pending: the caller answers it.
    """


def raise_if_withdrawn(withdraw_if: Callable[[], bool] | None) -> None:
    """Raise :class:`ApprovalWithdrawn` when *withdraw_if* is given and holds."""
    if withdraw_if is not None and withdraw_if():
        raise ApprovalWithdrawn


def _redacted_label(value: Any) -> str:
    return sel_mod._redact_and_clip(value if isinstance(value, str) else "")


def loggable_reason(reason: str) -> str:
    """Return a redacted refusal reason suitable for operator logs, its cause kept."""
    try:
        text = sel_mod._redact_and_clip(reason)
    except Exception:
        text = REASON_LOG_UNAVAILABLE
    return HostSaid(text, reason.cause) if isinstance(reason, HostSaid) else text


def refusal_for(
    event: Any,
    *,
    session_key: str = "",
    agent: str = "",
    app: str = "",
    security_only: bool = True,
    deny_waivers: frozenset[str] = frozenset(),
) -> str | None:
    """The gate's refusal reason for approving ``event``, or ``None`` to allow.

    ``event`` is the permission event built for this request. The gate is built
    from the live config exactly as the KAS hook gate builds it
    (``kas_wire._gate_hook_command``), so the user's denied-command opt-outs in
    the keystone file apply here the same as on every consumer.

    With ``security_only=True`` (the transports) only a SECURITY deny refuses,
    and the consultation is neither counted nor governance-audited: it is a
    second look at a request the consumer already counted and audited. With
    ``security_only=False`` (a consumer that passes its own ``session_key``,
    ``agent`` and ``app``, so the governance ceiling can apply) any
    ``TOOL_DENY`` refuses and the consultation is counted as that consumer's own
    gate decision.

    Synchronous: it reads config, the keystone file and governance state, so
    callers run it off the event loop. Fails CLOSED: a gate that cannot be built
    or consulted refuses the approval rather than letting an unjudged call
    through.

    ``deny_waivers`` are the deny-rule refusal keys a person overrode on the
    dashboard approval card for this call; the gate applies them exactly as the
    dashboard's own judgement did (``HookManager.judge``). Only that card's
    approval passes any.
    """
    try:
        # Every permission request asks, so the config is not rebuilt for it while its
        # files are unchanged. Read-only: the object is shared across calls.
        cfg = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
        manager = hooks_mod.HookManager(hooks_mod.hooks_config_from_config_dict(cfg.hooks))
        counting = hooks_mod.uncounted_gate() if security_only else contextlib.nullcontext()
        with counting:
            decision = manager.on_tool_call(
                getattr(event, "title", "") or "",
                session_key=session_key,
                agent=agent,
                app=app,
                deny_waivers=deny_waivers,
                **hook_gate_kwargs(event),
            )
    except Exception:
        logger.warning("tool gate could not be consulted for a permission request", exc_info=True)
        return REASON_GATE_UNAVAILABLE
    if decision.action != hooks_mod.TOOL_DENY:
        return None
    if security_only and not decision.security_deny:
        return None
    return decision.reason or "Blocked by security policy"


def audit_refusal(
    event: Any, reason: str, *, request_id: str | int = "", session_key: str = ""
) -> None:
    """Record the refusal where operators read tool decisions. Best-effort.

    It names the calling session, so ``debug_refusals`` lists it there.

    A path the gate could not verify in time (``security.paths.UnverifiablePathRefusal``)
    also records which resolver branch refused (``resolver_branch``) and the prefix the
    stall names (``stalled_prefix``), which the reason's text omits when none was charged.
    """
    try:
        metadata = {
            "reason": loggable_reason(reason),
            "mechanism": "always_deny_transport",
        }
        resolver_branch = getattr(reason, "resolver_branch", "")
        if resolver_branch:
            metadata["resolver_branch"] = _redacted_label(resolver_branch)
            metadata["stalled_prefix"] = _redacted_label(getattr(reason, "stalled_prefix", ""))
        sel_mod.sel().log_tool_invocation(
            session_key=session_key,
            source="transport_floor",
            tool_name=_redacted_label(getattr(event, "title", "")),
            tool_kind=_redacted_label(getattr(event, "tool_kind", "")),
            outcome=OUTCOME_REJECTED_TRANSPORT_FLOOR,
            request_id=getattr(event, "request_id", "") or request_id,
            metadata=metadata,
        )
    except Exception:
        logger.debug("transport floor SEL audit failed", exc_info=True)
