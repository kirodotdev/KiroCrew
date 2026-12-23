"""What account memory sync held back on this Crew, and the owner's one answer to it."""

import asyncio
import logging

from aiohttp import web

from ._shared import _audit
from .launch_sources import owner_browser_refusal

logger = logging.getLogger(__name__)

OPERATION_READ = "memory.cloud_sync.held"
OPERATION_APPLY = "memory.cloud_sync.held.apply"


async def api_memory_cloud_sync_held(request: web.Request) -> web.Response:
    """GET /api/memory/cloud-sync/held: the counts the last pass held back.

    ``removals`` are memories the Kiro account lists as deleted that the pass kept on
    this machine because they were most of what it had sent; ``deletions`` are records
    it kept in the account for the same reason (:mod:`kiro_crew.memory_cloud_sync.engine`).
    Counts only, never memory. Only the machine owner's own dashboard session is served.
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
    served, and every outcome is audited.
    """
    refused = await owner_browser_refusal(request, OPERATION_APPLY)
    if refused is not None:
        return refused
    from kiro_crew.memory_cloud_sync import service

    try:
        applied = await service.apply_held_removals()
    except Exception as exc:  # noqa: BLE001 - the owner is told nothing more was deleted
        logger.warning("Held account removals could not be applied (%s)", type(exc).__name__)
        await _audit(request, OPERATION_APPLY, "denied", f"error={type(exc).__name__}")
        return web.json_response(
            {"error": "The held removals could not be applied.", "code": "held_apply_failed"},
            status=503,
        )
    await _audit(request, OPERATION_APPLY, "success", f"applied={applied}")
    return web.json_response({"applied": applied, **await asyncio.to_thread(service.held)})
