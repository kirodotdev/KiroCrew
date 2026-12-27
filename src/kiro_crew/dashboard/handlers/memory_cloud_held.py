"""The removals account memory sync holds on this Crew, and the owner's one answer to them."""

import asyncio
import logging

from aiohttp import web

from ._shared import _audit
from .launch_sources import owner_browser_refusal

logger = logging.getLogger(__name__)

OPERATION_READ = "memory.cloud_sync.held"
OPERATION_APPLY = "memory.cloud_sync.held.apply"


async def api_memory_cloud_sync_held(request: web.Request) -> web.Response:
    """GET /api/memory/cloud-sync/held: the held batch of this Crew, read from its sync state.

    ``removals`` is how many memories the Kiro account confirmed deleted that are kept
    on this machine because they were most of what it had sent
    (:mod:`kiro_crew.memory_cloud_sync.state`); ``unconfirmed`` how many more an erase
    intends to delete and the account has not confirmed, which the apply never deletes.
    ``batch`` is its id,
    for the apply, and ``source`` what held it. ``deletions`` are records the last pass
    kept in the account under the same bounds. Counts and that id only, never memory.
    The answer does not depend on sync being on. Only the machine owner's own
    dashboard session is served.
    """
    refused = await owner_browser_refusal(request, OPERATION_READ)
    if refused is not None:
        return refused
    from kiro_crew.memory_cloud_sync import service

    return web.json_response(await asyncio.to_thread(service.held))


async def api_memory_cloud_sync_held_apply(request: web.Request) -> web.Response:
    """POST /api/memory/cloud-sync/held/apply: delete the held removals on this machine.

    The owner confirms that the memories the account lists as deleted are to be deleted
    here too (:func:`kiro_crew.memory_cloud_sync.service.apply_held_removals`). Nothing
    is asked of the Kiro service. Only the machine owner's own dashboard session is
    served, and every outcome is audited. Members the account has not confirmed
    deleted are kept: the answer's ``unconfirmed`` says how many.

    Body: ``{batch}``, the id the read gave. When the held batch is another one by
    then (a member joined or left), nothing is deleted and the answer is 409
    ``held_changed`` with the batch as it is now.
    """
    refused = await owner_browser_refusal(request, OPERATION_APPLY)
    if refused is not None:
        return refused
    from kiro_crew.memory_cloud_sync import service

    try:
        body = await request.json()
    except ValueError:
        body = None
    batch = body.get("batch") if isinstance(body, dict) else None
    if not isinstance(batch, str) or not batch:
        return web.json_response(
            {"error": "batch must name the held removals.", "code": "invalid_body"}, status=400
        )
    try:
        applied = await service.apply_held_removals(batch)
    except service.HeldRemovalsChanged:
        await _audit(request, OPERATION_APPLY, "denied", "error=held_changed")
        now = await asyncio.to_thread(service.held)
        return web.json_response(
            {
                "error": "The held removals changed. Check the count and confirm again.",
                "code": "held_changed",
                "removals": now["removals"],
                "unconfirmed": now["unconfirmed"],
                "deletions": now["deletions"],
                "batch": now["batch"],
                "source": now["source"],
            },
            status=409,
        )
    except Exception as exc:  # noqa: BLE001 - the owner is told nothing more was deleted
        logger.warning("Held account removals could not be applied (%s)", type(exc).__name__)
        await _audit(request, OPERATION_APPLY, "denied", f"error={type(exc).__name__}")
        return web.json_response(
            {"error": "The held removals could not be applied.", "code": "held_apply_failed"},
            status=503,
        )
    now = await asyncio.to_thread(service.held)
    await _audit(
        request, OPERATION_APPLY, "success", f"applied={applied} unconfirmed={now['unconfirmed']}"
    )
    return web.json_response({"applied": applied, **now})
