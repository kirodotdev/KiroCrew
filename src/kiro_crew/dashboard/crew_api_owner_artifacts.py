"""The Owner reads of the artifact library: the list, an artifact's versions and its comments.

``GET /v1/crew/owner/artifacts``, ``GET /v1/crew/owner/artifacts/{artifact_id}/versions``
and ``GET /v1/crew/owner/artifacts/{artifact_id}/comments`` wrap the dashboard's own
reads the way ``GET /v1/crew/owner/bots`` wraps ``GET /api/members``: each route serves
the SAME handler as its twin (``GET /api/artifacts``,
``GET /api/artifacts/{slug}/versions``, ``GET /api/artifacts/{slug}/comments``), with
the request's own query string, so a success body is the twin's body byte for byte:
artifacts of every kind, unpaged, and comments with the same redaction and the same
fetch-on-view of a published artifact's provider comments. The Public
``/v1/crew/artifacts`` routes serve only the contract's kinds, paged. A path's
``artifact_id`` is handed to the twin as its ``slug``. The dashboard reads them behind
the ``crew_api_data`` feature preview.

Who may call: the machine owner alone. :func:`owner_route` refuses an app credential
``403 owner_only``, and the route then asks :func:`_host_owner_refusal`, so a Shared
Crew teammate, whom the dashboard's owner gate lets through, is ``403 owner_only`` too.
Nothing here is wider than what the owner's dashboard already reads from the twins.
"""

from __future__ import annotations

import functools
from typing import Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.handlers.artifacts import (
    api_artifact_comments,
    api_artifact_versions,
    api_artifacts_list,
)

LIST_PATH: Final = "/v1/crew/owner/artifacts"
LIST_OPERATION: Final = "crew_api.owner_artifacts.list"
VERSIONS_PATH: Final = "/v1/crew/owner/artifacts/{artifact_id}/versions"
VERSIONS_OPERATION: Final = "crew_api.owner_artifacts.versions.list"
COMMENTS_PATH: Final = "/v1/crew/owner/artifacts/{artifact_id}/comments"
COMMENTS_OPERATION: Final = "crew_api.owner_artifacts.comments.list"


def _host_owner_twin(handler: Handler, operation: str) -> Handler:
    """*handler*, served to the machine owner alone, with any ``artifact_id`` as its ``slug``."""

    @functools.wraps(handler)
    async def _served(request: web.Request) -> web.StreamResponse:
        if (denied := await _host_owner_refusal(request, operation)) is not None:
            return denied
        if "artifact_id" in request.match_info:
            request.match_info["slug"] = request.match_info["artifact_id"]
        return await handler(request)

    return _served


def _owner_twin(handler: Handler, operation: str) -> Handler:
    return owner_route(_host_owner_twin(handler, operation), operation)


api_owner_artifacts_list = _owner_twin(api_artifacts_list, LIST_OPERATION)
api_owner_artifact_versions = _owner_twin(api_artifact_versions, VERSIONS_OPERATION)
api_owner_artifact_comments = _owner_twin(api_artifact_comments, COMMENTS_OPERATION)
