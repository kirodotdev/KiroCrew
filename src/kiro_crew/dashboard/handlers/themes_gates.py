"""Who may write a theme or see where it came from, and whether policy admits an install.

``_theme_write_refusal`` is the owner gate every theme write passes;
``_may_see_install_locator`` decides whether a caller sees a pack's recorded
source; ``_theme_install_admission`` is the governance chokepoint an install and
a refresh share, audited by ``_audit_theme_install_governance``.

Served through :mod:`kiro_crew.dashboard.handlers.themes`, which callers and
tests import and patch; this module never imports it.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web


async def _theme_write_refusal(request: web.Request, operation: str) -> web.Response | None:
    """The owner gate for a theme write: the owner or a teammate, never another session.

    Reads and asset serving stay open, since every dashboard renders a theme.
    Imported in the body: ``_shared`` reaches back into sibling handler modules.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    return await require_owner_for_dashboard_caller(request, operation)


def _may_see_install_locator(request: web.Request) -> bool:
    """Whether the theme list may show where a pack was installed from.

    The recorded local path names a folder on the owner's machine, so only a
    dashboard session the theme write gate admits (the owner or a teammate, the
    callers that can press Refresh) sees it. Any other dashboard session, and an
    app token or internal caller, gets the source type alone. A predicate, not
    the gate itself: a non-owner read is not a refusal and writes no denial row.
    It fails closed: a request it cannot evaluate gets the type alone. A request
    the pane relay forwarded presents the owner's session for a capability
    holder, so like ``owner_view_for_request`` it never gets the owner's view.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    try:
        if relayed_by_pane(request):
            return False
        return bool(is_owner_dashboard_request(request))
    except Exception:
        # No dashboard state to name an owner by (or an unexpected shape): not an
        # owner request, the same fail direction as ``owner_view_for_request``.
        return False


def _audit_theme_install_governance(
    outcome: str,
    decision: object,
    reason: str = "",
    tool_name: str = "api_themes_install",
    session_key: str = "",
    agent: str = "",
) -> None:
    """Best-effort SEL audit of the theme-install admission decision.

    Writes to the JSONL SEL file (never stdout) and NEVER raises. A theme
    install ingests third-party content (local move / server-side git clone) and
    serves sandboxed JS into the dashboard, so BOTH outcomes belong in the
    security audit trail: the ``allowed`` case records that external content was
    admitted, the ``denied`` case records the policy block (and the
    governance-unavailable fail-closed). Mirrors mcp_core._audit_governance_deny,
    extended to also record the permitted admission (an install is a rare,
    high-consequence mutation, unlike a routine per-call tool gate).
    ``tool_name`` tells a fresh install (``api_themes_install``) from a refresh
    (``api_themes_refresh``) and a ``theme.install`` card preview
    (``theme_install_preview``); all are decided under the same scope.
    *session_key* is a card's proposing session, *agent* the agent whose own
    profile answered the row.
    """
    try:
        from kiro_crew.sel import sel

        # ``agent`` only on a row an agent's own profile answered; the rest keep
        # the logger's default.
        named: dict[str, Any] = {"agent": agent} if agent else {}
        sel().log_governance_decision(
            session_key=session_key,
            **named,
            tool_name=tool_name,
            scope="capabilities.theme_install",
            outcome=outcome,
            rule=getattr(decision, "rule", ""),
            layer=getattr(decision, "layer", ""),
            reason=reason or getattr(decision, "reason", ""),
        )
    except Exception:
        # SEL writes to a file, but an audit failure must never wedge install.
        pass


def _theme_install_admission(
    tool_name: str = "api_themes_install",
    *,
    session_key: str | None = None,
    agents: tuple[str, ...] = (),
) -> web.Response | None:
    """The governance refusal for a theme install, or ``None`` when permitted.

    A refresh fetches third-party content exactly as an install does, so it is
    admitted here too, under the same scope; only the audit row's ``tool_name``
    differs. A ``theme.install`` card's preview passes ``theme_install_preview``.

    *session_key* is a card's proposing session, at its preview and its press, so
    the profile bound to that session is asked too, and *agents* are the agents
    that session's chat runs as, each asked under its own ``task`` profile. ``None``
    is a Settings install or a refresh, which the owner asks for directly: the
    policy alone decides it. An empty key on a card would match no profile, so it
    is refused unasked.
    """
    if session_key is not None and not session_key:
        reason = "card has no proposing session (fail-closed)"
        _audit_theme_install_governance("denied", None, reason=reason, tool_name=tool_name)
        return web.json_response(
            {
                "error": "theme installation blocked (card has no proposing session)",
                "code": "theme_install_no_proposer",
            },
            status=403,
        )
    key = session_key or ""
    # Only a card's rows name a session, so a Settings install or a refresh
    # audits with the logger's default exactly as before.
    keyed: dict[str, Any] = {"session_key": key} if key else {}
    # Governance admission gate: installing a pack ingests third-party content
    # (local move or server-side git clone) and serves sandboxed JS into the
    # dashboard, so an enterprise POLICY must be able to ban it wholesale
    # (capabilities.theme_install SCOPE_CATALOG row, default-allow standalone).
    # fail_closed=True: this is an admission chokepoint for external content, so
    # a governance-evaluation error DENIES rather than silently ingesting; the
    # DENY is produced inside governance_permits (it swallows its own errors).
    try:
        from kiro_crew.platform.governance_profiles import (
            governance_permits,
            resolve_task_bound_profile,
        )

        _gd = governance_permits(
            "capabilities.theme_install",
            "",
            session_key=key,
            log_warning=False,
            fail_closed=True,
        )
        _permitted = getattr(_gd, "permitted", False)
        _audit_theme_install_governance(
            "allowed" if _permitted else "denied", _gd, tool_name=tool_name, **keyed
        )
        # Each agent the proposing chat runs as that a ``task`` profile names is
        # asked under that profile too (``agents_deny_browse``'s rule): it can
        # refuse, never permit what the session's answer refused.
        for agent in agents if _permitted else ():
            if resolve_task_bound_profile(agent) is None:
                continue
            _gd = governance_permits(
                "capabilities.theme_install",
                "",
                session_key=key,
                agent=agent,
                log_warning=False,
                fail_closed=True,
            )
            _permitted = getattr(_gd, "permitted", False)
            _audit_theme_install_governance(
                "allowed" if _permitted else "denied",
                _gd,
                tool_name=tool_name,
                **keyed,
                agent=agent,
            )
            if not _permitted:
                break
        if not _permitted:
            return web.json_response(
                {"error": getattr(_gd, "reason", "theme installation disabled by policy")},
                status=403,
            )
    except Exception:
        _audit_theme_install_governance(
            "denied",
            None,
            reason="governance unavailable (fail-closed)",
            tool_name=tool_name,
            **keyed,
        )
        return web.json_response(
            {"error": "theme installation blocked (governance unavailable)"}, status=403
        )
    return None
