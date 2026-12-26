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

``POST /api/hosts/attached`` ``{app, destination, port?, label?, acknowledged, page_app?}``
    Attach *destination* for *app* (installed, enabled, and holding ``permissions.hosts``
    with the owner's approval: else ``target_not_granted``), inside the app's
    ``max_attached_per_app``. Without ``acknowledged: true`` it answers 400
    ``not_acknowledged`` with what the page shows first: the remote user the owner's ssh
    configuration resolves (``ssh -G``, no connect) and one sentence on what a pod there can
    reach. Then one preflight run (``hosts_attach.preflight``); 201 with the host view and
    the preflight, which may read ``ok: false``.
``GET /api/hosts/attached``
    Every standing attached host, for every app.
``POST /api/hosts/attached/{job_id}/check`` ``{app}``
    The preflight again.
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

import asyncio
import logging
from typing import Any, Optional

from aiohttp import web

from kiro_crew.cloud.attach_engine import ATTACH_NOTICE
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
)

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

ATTACH_OPERATION = "hosts.attach"
LIST_OPERATION = "hosts.attach_list"
CHECK_OPERATION = "hosts.attach_check"
DETACH_OPERATION = "hosts.detach"

NOT_ACKNOWLEDGED = "not_acknowledged"
NOT_THIS_APP = "not_this_app"
TARGET_NOT_GRANTED = "target_not_granted"
UNKNOWN_APP = "unknown_app"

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


def _shown(destination: str) -> str:
    """The host part of a destination, for an audit row."""
    return destination.rsplit("@", 1)[-1][:255]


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


def _app_refusal(app: str) -> tuple[str, str]:
    """``(code, sentence)`` when *app* may not be given a host, else ``("", "")``. Blocking."""
    from kiro_crew.apps.hosts_sdk import grant_refusal
    from kiro_crew.apps.manager import get_app_manifest

    if not app or get_app_manifest(app) is None:
        return UNKNOWN_APP, "no app of that name is installed"
    refusal = grant_refusal(app)
    if refusal:
        return TARGET_NOT_GRANTED, f"the app may not use hosts ({refusal})"
    return "", ""


def _attach_lane_offered() -> bool:
    """Whether the attach lane is among the lanes apps are offered here. Blocking."""
    from kiro_crew.apps.hosts_sdk import offered_lanes
    from kiro_crew.cloud.attach_engine import ATTACH_REMOTE_PROVISIONER

    return any(row.id == ATTACH_REMOTE_PROVISIONER.id for row in offered_lanes())


async def api_hosts_attach(request: web.Request) -> web.Response:
    """POST /api/hosts/attached — attach a machine the owner has for an app."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import MAX_LABEL_CHARS, UNKNOWN_PROVIDER, host_view
    from kiro_crew.cloud import ssh_pod_transport as st
    from kiro_crew.platform.interfaces_pods import PodTransportError

    op = ATTACH_OPERATION
    refused = await _owner_refusal(request, op)
    if refused is not None:
        return refused
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None or body is None:
        _audit(request, op, "denied", request.path, "invalid_body")
        return err or web.json_response({"ok": False, "code": "invalid_body"}, status=400)
    app = _text(body, "app")
    page_app = _text(body, "page_app") or "-"
    label = _text(body, "label", MAX_LABEL_CHARS)
    resources = f"for={app or '-'} page={page_app}"
    try:
        dest = st.destination(body.get("destination"))
        number = st.port(body.get("port"))
    except st.DestinationRefused as exc:
        return _refuse(request, op, resources, exc.code, exc.detail, 400)
    resources += f" destination={_shown(dest)} port={number or 'config'}"
    code, sentence = await asyncio.to_thread(_app_refusal, app)
    if code:
        status = 400 if code == UNKNOWN_APP else 403
        return _refuse(request, op, resources, code, sentence, status)
    if not await asyncio.to_thread(_attach_lane_offered):
        # The SDK's own decision and code for a lane not offered, before ssh or a record.
        return _refuse(
            request, op, resources, UNKNOWN_PROVIDER, "no attach lane is offered here", 400
        )
    try:
        seen = await asyncio.to_thread(st.read_config, dest, number)
    except PodTransportError as exc:
        return _refuse(request, op, resources, "ssh_config_unreadable", str(exc), 400)
    try:
        # Every later call names this account (``st.pin``): one it cannot name is refused
        # here, before a record is made.
        st.pin(seen.hostname, seen.user)
    except st.DestinationRefused as exc:
        return _refuse(request, op, resources, exc.code, exc.detail, 400)
    facts = {
        "user": seen.user,
        "hostname": seen.hostname,
        "resolved_port": seen.port,
        "host_key_checked": seen.host_key_checked,
        "via_proxy": seen.via_proxy,
        "page_app": page_app,
    }
    notice = ATTACH_NOTICE.format(user=seen.user or "the ssh user")
    if body.get("acknowledged") is not True:
        _audit(request, op, "denied", resources + f" user={seen.user}", NOT_ACKNOWLEDGED)
        return web.json_response(
            {
                "ok": False,
                "code": NOT_ACKNOWLEDGED,
                "error": "show the owner what attaching means, then send acknowledged: true",
                "remote_user": seen.user,
                "hostname": seen.hostname,
                "host_key_checked": seen.host_key_checked,
                "via_proxy": seen.via_proxy,
                "notice": notice,
            },
            status=400,
        )
    state = request.app["state"]
    try:
        job = await ha.create(
            state, app=app, destination=dest, port=number, label=label, facts=facts
        )
    except ha.AttachRefused as exc:
        return _refuse(request, op, resources, exc.code, exc.detail, 409)
    preflight = await ha.preflight(job)
    job = await ha.update_facts(
        state, job.id, {**ha.preflight_facts(preflight), "acknowledged": True}
    )
    _audit(
        request,
        op,
        "allowed",
        f"job={job.id} {resources} acknowledged=yes user={seen.user} preflight={preflight['ok']}",
    )
    return web.json_response(
        {
            "ok": True,
            "job_id": job.id,
            "host": await asyncio.to_thread(host_view, job),
            "preflight": preflight,
            "remote_user": seen.user,
            "notice": notice,
        },
        status=201,
    )


async def _jobs(request: web.Request) -> list:
    from kiro_crew.dashboard import handlers_cloud as hc

    store = await hc._astore(request.app["state"])
    return list(await asyncio.to_thread(store.list))


async def api_hosts_attached_list(request: web.Request) -> web.Response:
    """GET /api/hosts/attached — every standing attached host, for every app."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import host_view

    refused = await _owner_refusal(request, LIST_OPERATION)
    if refused is not None:
        return refused
    standing = ha.attached_jobs(await _jobs(request))
    views = [{**host_view(j), "app": j.launched_by} for j in standing]
    _audit(request, LIST_OPERATION, "allowed", f"count={len(views)}")
    return web.json_response({"ok": True, "hosts": views})


async def _own_host(request: web.Request, op: str) -> tuple[Any, dict, Any]:
    """``(job, body, None)`` for a standing host attached for the body's ``app``, else a refusal."""
    from kiro_crew.apps import hosts_attach as ha

    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None or body is None:
        _audit(request, op, "denied", request.path, "invalid_body")
        return None, {}, err or web.json_response({"ok": False, "code": "invalid_body"}, status=400)
    job_id = request.match_info.get("job_id", "")
    app = _text(body, "app")
    page_app = _text(body, "page_app") or "-"
    resources = f"job={job_id[:32]} for={app or '-'} page={page_app}"
    job = ha.find(await _jobs(request), job_id)
    if job is None or job.removed_at:
        return None, body, _refuse(request, op, resources, "unknown_host", "no such host", 404)
    if job.launched_by != app:
        # A page names the app the host is for; a host attached for another is not its.
        return (
            None,
            body,
            _refuse(
                request, op, resources, NOT_THIS_APP, "the host is attached for another app", 403
            ),
        )
    return job, body, None


async def api_hosts_attached_check(request: web.Request) -> web.Response:
    """POST /api/hosts/attached/{job_id}/check — the preflight again."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import host_view

    refused = await _owner_refusal(request, CHECK_OPERATION)
    if refused is not None:
        return refused
    job, body, refused = await _own_host(request, CHECK_OPERATION)
    if refused is not None:
        return refused
    preflight = await ha.preflight(job)
    job = await ha.update_facts(request.app["state"], job.id, ha.preflight_facts(preflight))
    _audit(
        request,
        CHECK_OPERATION,
        "allowed",
        f"job={job.id} for={job.launched_by} preflight={preflight['ok']}",
    )
    return web.json_response(
        {"ok": True, "host": await asyncio.to_thread(host_view, job), "preflight": preflight}
    )


async def api_hosts_attached_detach(request: web.Request) -> web.Response:
    """POST /api/hosts/attached/{job_id}/detach — ``{app, clean?}``."""
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps.hosts_sdk import AppHostRefused

    refused = await _owner_refusal(request, DETACH_OPERATION)
    if refused is not None:
        return refused
    job, body, refused = await _own_host(request, DETACH_OPERATION)
    if refused is not None:
        return refused
    clean = body.get("clean", False)
    if not isinstance(clean, bool):
        return _refuse(
            request, DETACH_OPERATION, f"job={job.id}", "invalid_argument", "clean is a bool", 400
        )
    try:
        _updated, info = await ha.detach(request.app["state"], job, clean=clean)
    except AppHostRefused as exc:
        return _refuse(request, DETACH_OPERATION, f"job={job.id}", exc.code, exc.detail, 409)
    _audit(
        request,
        DETACH_OPERATION,
        "allowed",
        f"job={job.id} for={job.launched_by} page={_text(body, 'page_app') or '-'} "
        f"clean={clean} cleaned={info['cleaned']} left={len(info['pods_left'])}",
    )
    return web.json_response({"ok": True, **info})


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
