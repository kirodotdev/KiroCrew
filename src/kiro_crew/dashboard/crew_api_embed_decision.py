"""``POST /v1/crew/approvals/{approval_id}/decision``: the embed credential answers an
approval of its own conversation with ``allow`` or ``deny``.

It takes the embed credential only (``crew_api_embed``), in the
``X-Crew-Embed-Credential`` header, from the embed page or its confirm window on this
gateway's own origin, on this machine. Token auth lets such a request through with no bearer
(``token_auth_paths``); every other caller meets the token gate first:

* an app credential: 403 ``approval_requires_first_party``, by its row in
  ``crew_api_scopes`` (an app could otherwise approve its own tool calls);
* the owner's or a teammate's session, and an internal caller such as a Bot's tools:
  403 ``approval_requires_first_party``; the owner answers on
  ``POST /v1/crew/owner/approvals/{approval_id}/decision``;
* no credential, or one that is not an embed credential now: 401 ``invalid_token``;
  one whose grant was revoked, paused or ran out, or whose installed App is turned
  off: 401 ``token_revoked``.

An ``allow`` on an approval whose arguments were cut (``arguments.truncated``) is 403
``approval_requires_dashboard``: the embed page cannot show the whole input it would
allow. ``deny`` still works.

An approval of another conversation reads 404 ``not_found``, as one nobody raised
does. The answer goes through the Owner route's own path
(``crew_api_approvals.answer``): the first answer wins and a later one gets 409
``approval_already_resolved``. It is recorded as the owner's, ``via: embed``. No
quota is spent and no quota header is sent. Token auth does not judge the request, so
every refusal here writes its own ``denied`` audit row.
"""

from __future__ import annotations

import asyncio
from typing import Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_embed as embed
from kiro_crew.dashboard.crew_api_approvals import answer
from kiro_crew.dashboard.crew_api_conversations import Caller
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    contract_error,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_public_approvals import _approval as public_view
from kiro_crew.dashboard.crew_api_public_approvals import _turn_of
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.shared_crew.identity import publish_actor

PATH: Final = "/v1/crew/approvals/{approval_id}/decision"
OPERATION: Final = "crew_api.approvals.embed_decide"
_BODY_MAX: Final = 1024
_FIRST_PARTY_ONLY = (
    "this endpoint takes only the embed credential; the owner answers on "
    "POST /v1/crew/owner/approvals/{approval_id}/decision"
)


def _carries_other_credential(request: web.Request) -> bool:
    """Whether token auth judged the request as someone: a bearer, a session, an
    internal caller. Such a request is never the embed page's."""
    return (
        "Authorization" in request.headers
        or "X-Internal-Secret" in request.headers
        or bool(request.get("user"))
        or request.get(CREDENTIAL_KEY) is not None
    )


async def api_embed_decision(request: web.Request) -> web.Response:
    """Answer one approval of the embed credential's conversation."""
    request_id = request_id_for(request)
    approval_id = request.match_info["approval_id"]
    binding: embed.Binding | None = None

    def respond(status: int, code: str, message: str) -> web.Response:
        return contract_error(status, code, message, request_id)

    async def error(status: int, code: str, message: str) -> web.Response:
        # Token auth let the request through unjudged, so its refusal is audited here.
        resources = f"approval={approval_id}"
        return await embed.refused(OPERATION, binding, resources, status, code, message, respond)

    # An app credential was refused by its row in token auth already; this is for the
    # owner, a teammate and an internal caller, and for an app should that change.
    if _carries_other_credential(request):
        return await error(403, "approval_requires_first_party", _FIRST_PARTY_ONLY)
    if not embed.from_this_machine(request) or not embed.same_origin(request, required=True):
        return await error(
            403, "approval_requires_first_party", "only the embed page on this machine answers"
        )
    binding = request.app[embed.STORE_KEY].verify(embed.presented(request))
    if binding is None:
        return await error(401, "invalid_token", "sign in again on the embed page.")
    works = await embed.grant_works(binding.grant_id)
    if works is embed.UNREADABLE:
        return await error(503, "instance_unavailable", "the grant record cannot be read")
    if not works:
        return await error(401, "token_revoked", "the app's grant no longer works.")
    if request.content_type != "application/json" or (
        request.content_length is None or request.content_length > _BODY_MAX
    ):
        return await error(400, "invalid_request", "the body must be JSON of a known length")
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or set(body) != {"decision"}:
        return await error(400, "invalid_request", 'the body must be {"decision": ...}')
    if body["decision"] not in ("allow", "deny"):
        return await error(400, "invalid_request", "decision must be allow or deny")
    found = await embed.app_turn_approval(request, approval_id, binding.grant_id)
    if isinstance(found, web.Response):
        return await error(503, "instance_unavailable", "the approval records cannot be read")
    if found is None or found[1] != binding.conversation_id:
        return await error(404, "not_found", "no such approval")
    allow = body["decision"] == "allow"
    # Only a pending record: an ended one's input was cut by its ending, and answer()
    # gives it the 409 that says it is already resolved.
    if allow and found[2]["state"] == "pending" and embed._arguments(found[2])["truncated"]:
        return await error(
            403,
            "approval_requires_dashboard",
            "this tool's input is too long to show here; allow it on the dashboard. "
            "Deny works here",
        )
    # Token auth let this request through without judging it, so nobody is published on
    # it yet. The credential proved the host owner signed it in: publish the owner, so
    # the decision record and its audit row name the person who answered.
    request["user"] = binding.principal
    request["app"] = ""
    await publish_actor(request, trust=None, serve_peer=None)
    from kiro_crew.dashboard import local_authorization as la

    # Built off the loop: it reads the gateway's signing key.
    store = await asyncio.to_thread(la.gateway_local_authorization)
    grant_id = binding.grant_id
    refusal, record = await answer(
        request,
        approval_id,
        allow,
        principal=binding.principal,
        operation=OPERATION,
        via="embed",
        # The in-memory stop a pause or revoke writes as it lands, read with no await
        # before the answer. An App turned off is seen by grant_works above only.
        still_allowed=lambda: not store.stopped_in_memory(grant_id),
    )
    if refusal is not None:
        # answer() audits a refusal of a record it read; with no record it wrote none.
        return respond(*refusal) if record else await error(*refusal)
    # The credential stands for the owner, so the owner's reading of the Approval.
    view = public_view(record, _turn_of(record) or "", binding.conversation_id, Caller(None))
    return web.json_response(
        view, headers={REQUEST_ID_HEADER: request_id, VERSION_HEADER: CREW_API_VERSION}
    )
