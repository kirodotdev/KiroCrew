"""Close a launch's record: ``DELETE /api/cloud/launch/{id}`` and ``POST .../forget``.

``DELETE`` drops a failed launch's record when its card is closed; ``POST
/api/cloud/launch/{id}/forget`` forgets an app's host whose removal kept failing. Their
own module so ``handlers_cloud`` stays under the file-size target; they use that
module's guard, store and audit helpers.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Tuple, Union

from aiohttp import web

from kiro_crew.dashboard.handlers_cloud import (
    _astore,
    _audit,
    _guard,
    _in_executor,
    _lane_owner_refusal,
)

if TYPE_CHECKING:
    from kiro_crew.cloud.launch_job import LaunchJob, LaunchJobStore
    from kiro_crew.dashboard.state import DashboardState


def _not_found() -> web.Response:
    return web.json_response({"error": "not found", "code": "launch_job_not_found"}, status=404)


def _kept(
    job: "LaunchJob",
    operation: str,
    error: str,
    error_text: str = "this launch may have left a machine or a crew",
) -> web.Response:
    """``409 launch_job_kept``, with ``forget_allowed_at`` when the owner may forget it."""
    from kiro_crew.apps import hosts_sdk

    _audit(operation, "denied", request_id=job.id, error=error)
    if allowed_at := hosts_sdk.forget_allowed_at(job):
        return web.json_response(
            {"error": error_text, "code": "launch_job_kept", "forget_allowed_at": allowed_at},
            status=409,
        )
    return web.json_response({"error": error_text, "code": "launch_job_kept"}, status=409)


async def _owned_job(
    request: web.Request, operation: str
) -> Union[Tuple["LaunchJobStore", "LaunchJob"], web.Response]:
    """The owner gate, the record and its lane's owner check: (store, job) or a refusal."""
    denied = _guard(request, operation, posix_only=False)
    if denied is not None:
        return denied
    state: "DashboardState" = request.app["state"]
    store = await _astore(state)
    job = await _in_executor(store.get, request.match_info["id"])
    if job is None:
        return _not_found()
    if (refused := _lane_owner_refusal(request, job.provider_id, operation)) is not None:
        return refused
    return store, job


async def api_cloud_launch_delete(request: web.Request) -> web.Response:
    """DELETE /api/cloud/launch/{id} — remove a failed launch that left nothing behind.

    Only a record whose ``left_nothing`` holds is removed: one that may still name a
    billing machine or a registered crew is the crew list's evidence that the row is
    a cloud crew, so it is refused with ``409 launch_job_kept`` and the card is only
    hidden in the browser. An app's record is kept too: the app reads why its launch
    failed there (``ctx.hosts``), and only the sweep retires it. The refusal carries
    ``forget_allowed_at`` when the record is an app's host the owner may forget
    (:func:`api_cloud_launch_forget`). Not POSIX-gated: it removes one local file, and a
    lane that launches from Windows leaves failed records there too.
    """
    owned = await _owned_job(request, "launch_delete")
    if isinstance(owned, web.Response):
        return owned
    store, job = owned
    if not job.left_nothing:
        return _kept(job, "launch_delete", "record kept")
    if job.launched_by:
        return _kept(
            job, "launch_delete", "an app reads this record", "an app still reads this launch"
        )
    if not await _in_executor(store.delete, job.id):
        # Another close, or the next launch's own cleanup, removed it first.
        return _not_found()
    _audit("launch_delete", "success", request_id=job.id)
    return web.json_response({"deleted": job.id})


async def api_cloud_launch_forget(request: web.Request) -> web.Response:
    """POST /api/cloud/launch/{id}/forget — forget an app's host whose removal kept failing.

    Allowed once ``hosts_sdk.forget_allowed_at`` has passed, else ``409
    launch_job_kept`` with that time. The record goes although the host may still
    exist, one ``launch_forget`` row is written, and the answer names what may be left
    (``may_remain``) so the owner can check the cloud account by hand. Its own path so
    an app's page can declare it alone (``/api/cloud/launch/*/forget``) without
    declaring the launch, cancel or delete routes. Owner only, as every route here: the
    page passes on the owner's own session, and an app token (backend or agent) is
    refused, because an app that could forget its own host could launch past the
    owner's limit while the machines it lost track of keep billing.
    """
    from kiro_crew.apps import hosts_sdk

    owned = await _owned_job(request, "launch_forget")
    if isinstance(owned, web.Response):
        return owned
    store, job = owned
    allowed_at = hosts_sdk.forget_allowed_at(job)
    if not allowed_at or time.time() < allowed_at:
        return _kept(job, "launch_forget", "forget not allowed yet")
    if hosts_sdk.tearing_down(request.app["state"], job.id):
        # A teardown of this host is asking the lane right now: its outcome decides.
        return _kept(job, "launch_forget", "a removal of this host is running")
    names = hosts_sdk.may_remain(job)
    if not await _in_executor(store.delete, job.id):
        return _not_found()
    _audit(
        "launch_forget",
        "success",
        request_id=job.id,
        error=f"may remain: {names.get('stack') or names.get('tag') or job.id}",
    )
    return web.json_response({"deleted": job.id, "forgotten": True, "may_remain": names})
