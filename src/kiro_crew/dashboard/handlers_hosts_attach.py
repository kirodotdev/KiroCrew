"""The owner's routes that attach a machine they already have for an app, and detach it.

Attaching lets code run on any machine the owner's ssh reaches, so these routes answer the
machine owner's own dashboard session alone: the shared owner gate
(``require_owner_dashboard_request``, with these paths among the teammate owner-only
routes), then ``is_host_owner_dashboard_request``. An app token, an app backend, an
internal caller and a Shared Crew teammate are refused 403. There is no MCP tool and no
command line.

An app's page may call them, with the owner's session, through exact or one-segment
``permissions.api`` entries it declares and the owner approved: ``=/api/hosts/attached``
(attach, list), ``/api/hosts/attached/*/check`` and ``/api/hosts/attached/*/detach``. No
route's path ends in a host id, so no entry has to be a trailing ``*``. Page code runs in
the owner's session, so the gateway cannot tell an approved page's request from the
owner's own: the entry is an in-page guardrail, as for the live-target cutover.

``POST /api/hosts/attached`` ``{app, destination, port?, label?, acknowledged, notice_id?, page_app?}``
    Attach *destination* for *app* (installed, enabled, and holding ``permissions.hosts``
    with the owner's approval: else ``target_not_granted``), inside the app's
    ``max_attached_per_app``. Without ``acknowledged: true`` it answers 400
    ``not_acknowledged`` with what the page shows first: the remote user the owner's ssh
    configuration resolves (``ssh -G``, no connect) and one sentence on what a pod there can
    reach (while pods sign in with the key saved for them, the sentence says a pod there
    receives it), with that sentence's ``notice_id`` and ``notice_params`` so the page can
    show it in the owner's language. A page that sends that ``remote_user`` and ``hostname``
    back with ``acknowledged: true`` confirms that account alone: one the configuration
    resolves otherwise by then is answered ``not_acknowledged`` again. Then one preflight
    run (``hosts_attach.preflight``); 201 with the host view and the preflight, which may read ``ok: false``. The pods' key counts as
    acknowledged only when ``notice_id`` names that sentence (``owner_actions.kinds_hosts``).
``GET /api/hosts/attached``
    Every standing attached host, for every app, and the ids of launch records that cannot
    be read (``unreadable``), any of which may be one.
``POST /api/hosts/attached/{job_id}/check`` ``{app, acknowledged?, notice_id?}``
    The preflight again; with ``acknowledged: true`` and the key sentence's ``notice_id``,
    the owner's acknowledgment of the pods' key for this host too.
``POST /api/hosts/attached/{job_id}/detach`` ``{app, clean?}``
    Detach (``hosts_attach.detach``): never deletes, stops or changes the machine.

A per-host call names the app the host is for (*app*) and is refused ``not_this_app`` for a
host attached for another; *page_app* names the calling page, as it claims. Both are page
data, so both are guardrails, and the audit row names them: one Security Event Log row per
call (``hosts.attach``, ``hosts.attach_list``, ``hosts.attach_check``, ``hosts.detach``),
naming the job, the target app, the page app, the destination's host part and port
(``config`` when the owner's ssh configuration picks it) and, for an attach, the
acknowledgement and the remote user.
"""

from __future__ import annotations

import logging
from typing import Optional

from aiohttp import web

from kiro_crew.cloud.attach_engine import ATTACH_NOTICE
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.handlers.owner_action_answer import action_response
from kiro_crew.owner_actions import kinds_hosts as _kinds
from kiro_crew.owner_actions.model import Actor

logger = logging.getLogger(__name__)

ATTACHED_PATH = "/api/hosts/attached"
CHECK_PATH = ATTACHED_PATH + "/{job_id}/check"
DETACH_PATH = ATTACHED_PATH + "/{job_id}/detach"
#: The ``permissions.api`` entries a page declares to reach these routes, and nothing else.
PAGE_ENTRIES = (
    "=" + ATTACHED_PATH,
    ATTACHED_PATH + "/*/check",
    ATTACHED_PATH + "/*/detach",
)

ATTACH_OPERATION = _kinds.ATTACH_OPERATION
LIST_OPERATION = "hosts.attach_list"
CHECK_OPERATION = _kinds.CHECK_OPERATION
DETACH_OPERATION = _kinds.DETACH_OPERATION

# The codes and the app check live with the action (``owner_actions.kinds_hosts``); these
# names stay for the callers that read them here.
NOT_ACKNOWLEDGED = _kinds.NOT_ACKNOWLEDGED
NOT_THIS_APP = _kinds.NOT_THIS_APP
TARGET_NOT_GRANTED = _kinds.TARGET_NOT_GRANTED
UNKNOWN_APP = _kinds.UNKNOWN_APP
_app_refusal = _kinds.app_refusal

_MAX_BODY_BYTES = 4096


def _audit(
    request: web.Request, operation: str, outcome: str, resources: str, error: str = ""
) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the answer
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


def _refuse(
    request: web.Request, operation: str, resources: str, code: str, error: str, status: int
) -> web.Response:
    _audit(request, operation, "denied", resources, code)
    return web.json_response({"ok": False, "code": code, "error": error}, status=status)


async def _owner_refusal(request: web.Request, operation: str) -> Optional[web.Response]:
    """``None`` for the machine owner's own dashboard session, else the 403."""
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    if request.get("app"):
        return _refuse(
            request, operation, request.path, "app_token", "the owner's session only", 403
        )
    refused = await require_owner_dashboard_request(request, operation)
    if refused is not None:
        return refused
    if not is_host_owner_dashboard_request(request):
        return _refuse(request, operation, request.path, "not_owner", "the owner only", 403)
    return None


def _text(body: dict, key: str, limit: int = 128) -> str:
    value = body.get(key, "")
    return value.strip() if isinstance(value, str) and len(value) <= limit else ""


async def _body(request: web.Request, op: str) -> tuple[dict, Optional[web.Response]]:
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None or body is None:
        _audit(request, op, "denied", request.path, "invalid_body")
        return {}, err or web.json_response({"ok": False, "code": "invalid_body"}, status=400)
    return body, None


async def _performed(request: web.Request, kind: str, args: dict) -> web.Response:
    """Run owner action *kind* as the owner's own click on the page."""
    from kiro_crew.owner_actions.executor import perform

    actor = Actor.on_page(request, page_app=_text(args, "page_app"))
    status, answer = await perform(request.app["state"], kind, args, actor)
    return action_response(status, answer)


async def api_hosts_attach(request: web.Request) -> web.Response:
    """POST /api/hosts/attached — attach a machine the owner has for an app."""
    refused = await _owner_refusal(request, ATTACH_OPERATION)
    if refused is not None:
        return refused
    body, err = await _body(request, ATTACH_OPERATION)
    if err is not None:
        return err
    return await _performed(request, "host.attach", body)


async def _jobs(request: web.Request) -> list:
    return await _kinds.launch_jobs(request.app["state"])


async def api_hosts_attached_list(request: web.Request) -> web.Response:
    """GET /api/hosts/attached — every standing attached host, for every app."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import host_view

    refused = await _owner_refusal(request, LIST_OPERATION)
    if refused is not None:
        return refused
    jobs, unreadable = await _kinds.launch_snapshot(request.app["state"])
    views = [{**host_view(j), "app": j.launched_by} for j in ha.attached_jobs(jobs)]
    _audit(request, LIST_OPERATION, "allowed", f"count={len(views)} unreadable={len(unreadable)}")
    # A record that cannot be read may be an attached host: named, so none looks gone.
    return web.json_response({"ok": True, "hosts": views, "unreadable": unreadable})


async def _per_host(request: web.Request, op: str, kind: str) -> web.Response:
    refused = await _owner_refusal(request, op)
    if refused is not None:
        return refused
    body, err = await _body(request, op)
    if err is not None:
        return err
    return await _performed(request, kind, {**body, "job_id": request.match_info.get("job_id", "")})


async def api_hosts_attached_check(request: web.Request) -> web.Response:
    """POST /api/hosts/attached/{job_id}/check — the preflight again."""
    return await _per_host(request, CHECK_OPERATION, "host.check")


async def api_hosts_attached_detach(request: web.Request) -> web.Response:
    """POST /api/hosts/attached/{job_id}/detach — ``{app, clean?}``."""
    return await _per_host(request, DETACH_OPERATION, "host.detach")


def register(app: web.Application) -> None:
    app.router.add_post(ATTACHED_PATH, api_hosts_attach)
    app.router.add_get(ATTACHED_PATH, api_hosts_attached_list)
    app.router.add_post(CHECK_PATH, api_hosts_attached_check)
    app.router.add_post(DETACH_PATH, api_hosts_attached_detach)


__all__ = [
    "ATTACHED_PATH",
    "ATTACH_NOTICE",
    "CHECK_PATH",
    "DETACH_PATH",
    "NOT_ACKNOWLEDGED",
    "NOT_THIS_APP",
    "PAGE_ENTRIES",
    "TARGET_NOT_GRANTED",
    "UNKNOWN_APP",
    "api_hosts_attach",
    "api_hosts_attached_check",
    "api_hosts_attached_detach",
    "api_hosts_attached_list",
    "register",
]
