"""Ask a connected Crew to delete its own memory from the Kiro account.

``POST /api/instances/{id}/memory-erase`` is what Remove calls when the owner chose
to delete the Crew's memory from the account. This gateway deletes nothing itself
and holds no credential of the other machine's Kiro sign-in: it asks the Crew, over
the connection it already has, for one step of the Crew's own erase
(``POST /api/memory/cloud-sync/erase`` there), and passes the answer on. The
browser repeats the request while the answer's ``state`` is ``more``.

Every outcome is a 200 with a ``state``. A Crew that could not be asked answers
``stopped`` with a ``reason`` of this module, and nothing was deleted by that step.
The Crew's reply is another machine's text: only the fields named here are read,
and each is checked before it is passed on.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.handlers_instances_gate import (
    _audit,
    _guard,
    _manager_unavailable_response,
    _registry,
)
from kiro_crew.instances.ssh_tunnel_manager import ProxyRequestError

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.handlers_instances")

PEER_PATH = "/api/memory/cloud-sync/erase"
#: Seconds one step may take: a step's paced deletes, with room for a slow account.
STEP_TIMEOUT_SECS = 110.0
#: Bytes of the Crew's reply that are read. A real one is a few dozen.
REPLY_MAX_BYTES = 4096
#: The most a count of the Crew's reply is taken as.
COUNT_MAX = 10_000_000

#: The Crew did not answer over the connection.
REASON_UNREACHABLE = "unreachable"
#: The Crew runs a version that has no erase.
REASON_UNSUPPORTED = "unsupported"
#: The Crew answered something this gateway cannot read as an erase answer.
REASON_UNAVAILABLE = "unavailable"

_STATES = frozenset(("done", "more", "stopped"))
#: The reasons of a Crew's own answer that are passed on by name.
_PEER_REASONS = frozenset(
    (
        "sync_forbidden",
        "shared_crew",
        "sign_in",
        "account_unverified",
        "disabled",
        "forbidden",
        "throttled",
        "local",
    )
)


def _stopped(reason: str) -> dict[str, Any]:
    return {"state": "stopped", "deleted": 0, "remaining": 0, "reason": reason}


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return min(max(value, 0), COUNT_MAX)


def shape_answer(body: bytes) -> dict[str, Any]:
    """The Crew's reply as this route passes it on; ``stopped`` for one it cannot read."""
    try:
        raw = json.loads(body)
    except ValueError:
        return _stopped(REASON_UNAVAILABLE)
    state = raw.get("state") if isinstance(raw, dict) else None
    if not isinstance(state, str) or state not in _STATES:
        return _stopped(REASON_UNAVAILABLE)
    reason = raw.get("reason")
    if state != "stopped":
        reason = ""
    elif not isinstance(reason, str) or reason not in _PEER_REASONS:
        reason = REASON_UNAVAILABLE
    return {
        "state": state,
        "deleted": _count(raw.get("deleted")),
        "remaining": _count(raw.get("remaining")),
        "reason": reason,
    }


async def _ask(mgr: Any, instance_id: str) -> dict[str, Any]:
    from kiro_crew.dashboard.upstream_read import read_capped_response

    async with mgr.proxy_request(
        instance_id, "POST", PEER_PATH, data=b"{}", content_type="application/json"
    ) as resp:
        if resp.status in (404, 405):
            return _stopped(REASON_UNSUPPORTED)
        if resp.status != 200:
            return _stopped(REASON_UNAVAILABLE)
        body = await read_capped_response(resp, REPLY_MAX_BYTES)
    if len(body) > REPLY_MAX_BYTES:
        return _stopped(REASON_UNAVAILABLE)
    return shape_answer(body)


async def api_instances_memory_erase(request: web.Request) -> web.Response:
    """POST /api/instances/{id}/memory-erase: one step of a connected Crew's own erase."""
    from kiro_crew.dashboard.handlers.launch_sources import owner_browser_refusal

    # The machine owner's own browser session, and nobody that session is lent to.
    refused = await owner_browser_refusal(request, "instances.memory_erase")
    if refused is not None:
        return refused
    denied = await _guard(request, "memory_erase")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    instance_id = request.match_info["id"]
    if await asyncio.to_thread(_registry(state).get, instance_id) is None:
        _audit("memory_erase", "denied", request_id=instance_id, error="not found")
        return web.json_response({"error": "not found", "code": "instance_not_found"}, status=404)
    mgr = getattr(state, "instances_manager", None)
    if mgr is None:
        _audit("memory_erase", "denied", request_id=instance_id, error="manager unavailable")
        return _manager_unavailable_response()
    try:
        answer = await asyncio.wait_for(_ask(mgr, instance_id), timeout=STEP_TIMEOUT_SECS)
    except ProxyRequestError as exc:
        logger.info("Memory erase on %s could not be asked (%s)", instance_id, exc.code)
        answer = _stopped(REASON_UNREACHABLE)
    except asyncio.TimeoutError:
        answer = _stopped(REASON_UNREACHABLE)
    except Exception as exc:  # noqa: BLE001 - a reply cut short is a Crew that did not answer
        logger.info("Memory erase on %s was interrupted (%s)", instance_id, type(exc).__name__)
        answer = _stopped(REASON_UNREACHABLE)
    _audit(
        "memory_erase",
        "denied" if answer["state"] == "stopped" else "success",
        request_id=instance_id,
        error=answer["reason"],
    )
    return web.json_response(answer)
