"""Delete this Crew's memory from the Kiro account: the machine owner's own request."""

import logging

from aiohttp import web

from ._shared import _audit
from .launch_sources import owner_browser_refusal

logger = logging.getLogger(__name__)

OPERATION = "memory.cloud_sync.erase"


async def api_memory_cloud_sync_erase(request: web.Request) -> web.Response:
    """POST /api/memory/cloud-sync/erase: one bounded step of the erase.

    The caller repeats the request while the answer's ``state`` is ``more``
    (:func:`kiro_crew.memory_cloud_sync.erase.erase_step`). Only the machine owner's
    own dashboard session is served. The Crew this one was added to presents that
    session over its connection when its owner removes this Crew from its list.
    """
    refused = await owner_browser_refusal(request, OPERATION)
    if refused is not None:
        return refused
    from kiro_crew.memory_cloud_sync import cloud, erase

    try:
        answer = await erase.erase_step()
    except Exception as exc:  # noqa: BLE001 - the owner is told nothing was deleted
        logger.warning("Account memory erase failed (%s)", type(exc).__name__)
        answer = {
            "state": erase.STOPPED,
            "deleted": 0,
            "remaining": 0,
            "reason": cloud.KIND_UNAVAILABLE,
        }
    await _audit(
        request,
        OPERATION,
        "denied" if answer["state"] == erase.STOPPED else "success",
        f"state={answer['state']} deleted={answer['deleted']} reason={answer['reason']}",
    )
    return web.json_response(answer)
