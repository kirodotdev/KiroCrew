"""The creation wizard's existing owner-browser source list."""

import asyncio
import logging

from aiohttp import web

from kiro_crew.dashboard.app_token_refusal import app_token_refusal

from ._shared import _audit, require_owner_dashboard_request

logger = logging.getLogger(__name__)


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


async def owner_browser_refusal(request: web.Request, operation: str) -> web.Response | None:
    """Admit the machine owner's own dashboard session; refuse and audit everyone else.

    In order: the internal transport (the secret header or an agent-socket grant), an
    app token, a pane relayed for a capability holder, then every dashboard session
    that is not the owner's, a Shared Crew teammate's included.
    """
    from kiro_crew.dashboard.agent_ipc import GRANT_KEY as AGENT_IPC_GRANT_KEY
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if (
        request.get("internal_auth") is True
        or request.headers.get("X-Internal-Secret") is not None
        or request.get(AGENT_IPC_GRANT_KEY) is not None
    ):
        await _audit(request, operation, "denied", "internal_caller")
        return _error(403, "owner_only", "owner authorization required")
    claim = request.get("app")
    if isinstance(claim, str) and claim:
        await _audit(request, operation, "denied", "app_token")
        return app_token_refusal(
            "load memory from another Crew instance",
            "Use the machine owner’s own dashboard session.",
        )
    if relayed_by_pane(request):
        await _audit(request, operation, "denied", "relayed_pane")
        return _error(403, "owner_only", "owner authorization required")
    denial = await require_owner_dashboard_request(request, operation)
    if denial is not None:
        return denial
    if not is_host_owner_dashboard_request(request):
        await _audit(request, operation, "denied", "teammate")
        return _error(403, "owner_only", "owner authorization required")
    return None


async def api_memory_cloud_restore_instances(request: web.Request) -> web.Response:
    refused = await owner_browser_refusal(request, "memory.cloud_restore.list")
    if refused is not None:
        return refused
    from kiro_crew.memory_cloud_sync import control

    refusal = await asyncio.to_thread(control.refusal, audit_tool="memory_cloud_restore_launch")
    if refusal:
        reason = "unavailable" if refusal == control.UNREADABLE else refusal
        return web.json_response({"instances": [], "reason": reason})
    from kiro_crew.memory_cloud_sync import cloud, launch_sources

    try:
        instances, reason = await launch_sources.launch_sources()
    except cloud.CloudError:
        instances, reason = [], "cloud_unavailable"
    except Exception as exc:
        logger.warning("Launch source list failed (%s)", type(exc).__name__)
        instances, reason = [], "unavailable"
    return web.json_response({"instances": instances, "reason": reason})
