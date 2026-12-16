"""The Owner read of an artifact's versions: ``GET /v1/crew/owner/artifacts/{artifact_id}/versions``.

It wraps the dashboard's own read the way ``GET /v1/crew/owner/bots`` wraps
``GET /api/members``: the route serves the SAME handler as its twin,
``GET /api/artifacts/{slug}/versions``, so a success body is the twin's body byte for
byte: every version number of an artifact of any kind, in one answer. The Public
``/v1/crew/artifacts/{artifact_id}/versions`` serves only the contract's kinds, paged.
The path's ``artifact_id`` is handed to the twin as its ``slug``. The dashboard's
version list reads it behind the ``crew_api_data`` feature preview.

Who may call: the machine owner alone. :func:`owner_route` refuses an app credential
``403 owner_only``, and the route then asks :func:`_host_owner_refusal`, so a Shared
Crew teammate, whom the dashboard's owner gate lets through, is ``403 owner_only`` too.
Nothing here is wider than what the owner's dashboard already reads from the twin.
"""

from __future__ import annotations

import functools
from typing import Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.handlers.artifacts import api_artifact_versions

VERSIONS_PATH: Final = "/v1/crew/owner/artifacts/{artifact_id}/versions"
VERSIONS_OPERATION: Final = "crew_api.owner_artifacts.versions.list"


def _host_owner_twin(handler: Handler, operation: str) -> Handler:
    """*handler*, served to the machine owner alone, with ``artifact_id`` as its ``slug``."""

    @functools.wraps(handler)
    async def _served(request: web.Request) -> web.StreamResponse:
        if (denied := await _host_owner_refusal(request, operation)) is not None:
            return denied
        request.match_info["slug"] = request.match_info["artifact_id"]
        return await handler(request)

    return _served


api_owner_artifact_versions = owner_route(
    _host_owner_twin(api_artifact_versions, VERSIONS_OPERATION), VERSIONS_OPERATION
)
