"""``DELETE /api/cloud/launch/{id}``: drop a failed launch's record when its card is closed.

Its own module so ``handlers_cloud`` stays under the file-size target; it uses that
module's guard, store and audit helpers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew.dashboard.handlers_cloud import (
    _astore,
    _audit,
    _guard,
    _in_executor,
    _lane_owner_refusal,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


async def api_cloud_launch_delete(request: web.Request) -> web.Response:
    """DELETE /api/cloud/launch/{id} — remove a failed launch that left nothing behind.

    Only a record whose ``left_nothing`` holds is removed: one that may still name a
    billing machine or a registered crew is the crew list's evidence that the row is
    a cloud crew, so it is refused with ``409 launch_job_kept`` and the card is only
    hidden in the browser. Not POSIX-gated: it removes one local file, and a lane
    that launches from Windows leaves failed records there too.
    """
    denied = _guard(request, "launch_delete", posix_only=False)
    if denied is not None:
        return denied
    state: "DashboardState" = request.app["state"]
    store = await _astore(state)
    job = await _in_executor(store.get, request.match_info["id"])
    if job is None:
        return web.json_response({"error": "not found", "code": "launch_job_not_found"}, status=404)
    if (refused := _lane_owner_refusal(request, job.provider_id, "launch_delete")) is not None:
        return refused
    if not job.left_nothing:
        _audit("launch_delete", "denied", request_id=job.id, error="record kept")
        return web.json_response(
            {"error": "this launch may have left a machine or a crew", "code": "launch_job_kept"},
            status=409,
        )
    if not await _in_executor(store.delete, job.id):
        # Another close, or the next launch's own cleanup, removed it first.
        return web.json_response({"error": "not found", "code": "launch_job_not_found"}, status=404)
    _audit("launch_delete", "success", request_id=job.id)
    return web.json_response({"deleted": job.id})
