"""Owner-gated dashboard endpoints for the ``SSH_AUTH_SOCK`` forward consent.

The ONLY writer of ``ssh_auth_sock_consent.json`` in the tree (a hand edit from
outside the sandbox still works and reads identically). The store sits on the
keystone floor so an agent cannot write it with file tools or a shell form, and
this handler opens the path directly rather than through the agent tool gate --
the same one-act shape ``handlers/aws_consent.py`` uses for
``aws_service_consent.json``. There is no CLI verb that records a grant.

Every verb is refused to anyone but the dashboard owner or a Shared Crew
teammate the owner gate admits (``is_owner_dashboard_request``). Each audit row
names whoever made the request (``request["user"]``, or ``"anonymous"``): the
owner or teammate on a grant or withdrawal, the refused requester on a refusal,
with the app named in a refused app token's detail. An app token would
otherwise mint a grant with no human in the loop, and an allow-listed messaging non-owner running ``!dashboard``
authenticates with an empty app. Reads are
refused too: the response says whether the owner's ssh-agent is reachable from
inside a session, which is reconnaissance.

Routes and their shapes (the SPA's contract):

* ``GET    /api/ssh-agent/consent`` -> ``{granted, granted_at, socket_present,
  forwarded_without_consent, forwarded_harnesses, harness_labels,
  configured_harnesses, coder_agent_env: {present, granted}}``
* ``POST   /api/ssh-agent/consent`` -> ``{granted: true, granted_at}``
* ``DELETE /api/ssh-agent/consent`` -> ``{granted: false}``
* ``POST`` / ``DELETE`` with ``?grant=coder_agent_env`` -> ``{granted}``: the separate
  grant that keeps a Coder workspace's ``CODER_AGENT_*`` variables in what agents run.
  Any other ``grant`` value is a 400, so a misspelling never changes the ssh-agent one.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging

from aiohttp import web

from kiro_crew import ssh_auth_sock_consent
from kiro_crew.dashboard.handlers._shared import _owner_denial_response
from kiro_crew.dashboard.handlers.source_providers import (
    is_owner_dashboard_request,
)

logger = logging.getLogger(__name__)

_CODE_OWNER_REQUIRED = "dashboard_owner_required"
_CODE_GRANT_WRITE_FAILED = "ssh_agent_grant_write_failed"
_CODE_WITHDRAW_FAILED = "ssh_agent_withdraw_failed"
_CODE_UNKNOWN_GRANT = "ssh_agent_unknown_grant"


def _caller(request: web.Request) -> str:
    """The dashboard user an audit row names, as ``source_providers`` records it."""
    return str(request.get("user") or "anonymous")


async def _deny_non_owner(request: web.Request, operation: str) -> web.Response | None:
    """Refuse anyone the owner gate does not admit on every consent endpoint.

    Async because the denial is AUDITED, and the audit is a synchronous disk write
    that goes through ``asyncio.to_thread`` so one refused request cannot stall
    the event loop. The owner PREDICATE itself is pure and stays inline.
    """
    if is_owner_dashboard_request(request):
        return None
    logger.warning(
        "refused %s: forwarding the ssh-agent socket into sessions is a dashboard "
        "owner action (app=%s)",
        operation,
        request.get("app"),
    )
    # An app token carries its human's id as ``user``, so the app is named in
    # the detail; the row would otherwise read as that person being refused.
    app = str(request.get("app") or "")
    detail = f"{operation}: non-owner caller refused"
    if app:
        detail += f" (app token {app})"
    await asyncio.to_thread(
        ssh_auth_sock_consent.audit_decision,
        caller=_caller(request),
        outcome="refused",
        detail=detail,
    )
    return _owner_denial_response(request, "dashboard owner required", _CODE_OWNER_REQUIRED)


def _consent_view() -> dict[str, object]:
    grant = ssh_auth_sock_consent.read_grant()
    harnesses = ssh_auth_sock_consent.forwarding_harnesses()
    return {
        "granted": grant is not None,
        "granted_at": (grant.granted_at or None) if grant is not None else None,
        "socket_present": ssh_auth_sock_consent.socket_present(),
        "forwarded_without_consent": ssh_auth_sock_consent.forwarded_without_consent(harnesses),
        "forwarded_harnesses": harnesses,
        "harness_labels": ssh_auth_sock_consent.harness_labels(),
        "configured_harnesses": ssh_auth_sock_consent.configured_harnesses(),
        "coder_agent_env": {
            "present": ssh_auth_sock_consent.coder_agent_env_present(),
            "granted": ssh_auth_sock_consent.coder_agent_env_granted(),
        },
    }


async def _change_named_grant(request: web.Request, allowed: bool) -> web.Response | None:
    """Apply the grant ``?grant=`` names, or ``None`` when the request names none.

    Called after the owner gate.
    """
    name = request.query.get("grant")
    if name is None:
        return None
    if name != ssh_auth_sock_consent.CODER_AGENT_ENV_FIELD:
        return web.json_response(
            {"error": "unknown grant", "code": _CODE_UNKNOWN_GRANT}, status=400
        )
    try:
        await asyncio.to_thread(
            ssh_auth_sock_consent.set_coder_agent_env, allowed, caller=_caller(request)
        )
    except OSError as exc:
        logger.warning("Coder variables consent write failed: %s", exc)
        await asyncio.to_thread(
            ssh_auth_sock_consent.audit_decision,
            caller=_caller(request),
            outcome="refused",
            detail=f"{name}: storage error ({exc.__class__.__name__})",
        )
        return web.json_response(
            {
                "error": "Could not save the change. The setting may have changed; "
                "check the setting and try again.",
                "code": _CODE_GRANT_WRITE_FAILED if allowed else _CODE_WITHDRAW_FAILED,
            },
            status=500,
        )
    return web.json_response({"granted": allowed})


async def api_ssh_agent_consent_get(request: web.Request) -> web.Response:
    """GET /api/ssh-agent/consent -- the grant and whether there is a socket to forward."""
    denied = await _deny_non_owner(request, f"{ssh_auth_sock_consent.AUDIT_EVENT}.read")
    if denied:
        return denied
    return web.json_response(await asyncio.to_thread(_consent_view))


async def api_ssh_agent_consent_post(request: web.Request) -> web.Response:
    """POST /api/ssh-agent/consent -- record the consent (owner or admitted teammate).

    Answers only after the keystone write landed: a 200 that the store did not
    keep would show "Allowed" while the next spawn still scrubs the socket.
    """
    denied = await _deny_non_owner(request, f"{ssh_auth_sock_consent.AUDIT_EVENT}.grant")
    if denied:
        return denied
    named = await _change_named_grant(request, True)
    if named is not None:
        return named
    granted_at = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    try:
        grant = await asyncio.to_thread(
            ssh_auth_sock_consent.record_grant, granted_at=granted_at, caller=_caller(request)
        )
    except OSError as exc:
        logger.warning("ssh-agent consent grant write failed: %s", exc)
        await asyncio.to_thread(
            ssh_auth_sock_consent.audit_decision,
            caller=_caller(request),
            outcome="refused",
            detail=f"grant: storage error ({exc.__class__.__name__})",
        )
        return web.json_response(
            {
                "error": "could not record the grant (a storage write failed); try again",
                "code": _CODE_GRANT_WRITE_FAILED,
            },
            status=500,
        )
    return web.json_response({"granted": True, "granted_at": grant.granted_at})


async def api_ssh_agent_consent_delete(request: web.Request) -> web.Response:
    """DELETE /api/ssh-agent/consent -- withdraw the grant.

    Answers ``{"granted": false}``, 200 even when nothing was recorded. A storage
    failure is a 500, never a 200: a withdrawal the store did not keep would tell
    the owner forwarding stopped while the next spawn still forwards.
    """
    denied = await _deny_non_owner(request, f"{ssh_auth_sock_consent.AUDIT_EVENT}.revoke")
    if denied:
        return denied
    named = await _change_named_grant(request, False)
    if named is not None:
        return named
    try:
        await asyncio.to_thread(ssh_auth_sock_consent.revoke, caller=_caller(request))
    except OSError as exc:
        logger.warning("ssh-agent consent withdraw failed: %s", exc)
        await asyncio.to_thread(
            ssh_auth_sock_consent.audit_decision,
            caller=_caller(request),
            outcome="refused",
            detail=f"withdraw: storage error ({exc.__class__.__name__})",
        )
        return web.json_response(
            {
                "error": (
                    "could not withdraw the grant (a storage write failed); "
                    "forwarding may still be allowed -- try again"
                ),
                "code": _CODE_WITHDRAW_FAILED,
            },
            status=500,
        )
    return web.json_response({"granted": False})
