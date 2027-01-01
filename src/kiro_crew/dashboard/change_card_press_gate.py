"""The token-auth arm for a channel press of a change card.

A request that carries :data:`~kiro_crew.dashboard.change_card_press_token.PRESS_HEADER`
is decided here alone, before any cookie, bearer or secret arm (``token_auth``): a
press token is never combined with another credential, and a request that carries
one is refused unless every check below holds.

* It came straight from this machine (``origin.is_direct_local_request``: loopback
  TCP, no forwarding header, not the SSM or entry listener), and not over the agent
  socket: the gateway sends a press to its own listener (``change_card_channel_press``).
* It carries no ``X-Internal-Secret``: the agent's own credential is never a press.
* It is ``POST /v1/crew/owner/cards/{card_id}/decision`` for the card its
  ``X-Card-Id`` names: the one route a press may reach.
* Its token is one this process minted for its card headers, method, path and body
  (:func:`~kiro_crew.dashboard.change_card_press_token.check`), and is spent.

A verified press is then the machine owner, published as the dashboard's cookie arm
publishes the owner (``request["user"]``, ``request["app"] == ""``), with the grant
under :data:`REQUEST_KEY`. The decision route's own owner gate, the card hook and
every middleware after this one judge it as they judge the owner's own press.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import change_card_press_token as press_token

logger = logging.getLogger(__name__)

#: Request key holding the verified :class:`~change_card_press_token.PressGrant`.
REQUEST_KEY = "card_press"
#: The one route a press reaches.
DECISION_ROUTE = "/v1/crew/owner/cards/{card_id}/decision"
#: SEL operation of every press row.
OPERATION = "change_card.channel_press"
#: The largest body a press carries (a decision is two small fields).
_BODY_MAX = 4096

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def carries_press(request: web.Request) -> bool:
    """Whether *request* presents a press token, which only :func:`admit` decides."""
    return press_token.PRESS_HEADER in request.headers


def _from_loopback(request: web.Request) -> bool:
    """Whether *request* came straight from this machine over loopback TCP."""
    from kiro_crew.dashboard.agent_ipc import request_on_agent_socket
    from kiro_crew.dashboard.origin import is_direct_local_request

    return not request_on_agent_socket(request) and is_direct_local_request(request)


def _audit(request: web.Request, outcome: str, error: str = "", *, presser: str = "") -> None:
    resources = f"{request.method} {request.path}" + (f" presser={presser}" if presser else "")
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=request.remote or "unknown",
            operation=OPERATION,
            outcome=outcome,
            source="token_auth",
            resources=resources,
            error=error,
        )
    except Exception:  # an audit failure must not change the answer
        logger.debug("change card press audit failed", exc_info=True)


def _refused(request: web.Request, why: str) -> web.Response:
    from kiro_crew.dashboard.origin import mark_audit_claimed

    _audit(request, "denied", why)
    mark_audit_claimed(request)
    return web.json_response(
        {"error": "this press was not accepted", "code": "card_press_refused"}, status=403
    )


async def _body(request: web.Request) -> bytes | None:
    """The body, left readable for the handler; ``None`` over the cap."""
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload

    length = request.content_length
    if length is not None and length > _BODY_MAX:
        return None
    parts: list[bytes] = []
    size = 0
    # The raw payload, as the card hook reads it: ``request.content`` is cached on
    # first access, and a body read here must still reach the route's own clone.
    async for chunk in request._payload.iter_chunked(2**12):  # noqa: SLF001
        size += len(chunk)
        if size > _BODY_MAX:
            return None
        parts.append(chunk)
    raw = b"".join(parts)
    _replay_payload(request, raw)
    return raw


def _route(request: web.Request) -> str:
    try:
        return str(request.match_info.route.resource.canonical)  # type: ignore[union-attr]
    except AttributeError:
        return ""


def _int(value: str) -> int | None:
    """A header's whole number, or ``None``: ASCII digits only, at most nine.

    ``str.isdigit`` alone also admits a superscript or another script's digit, which
    ``int`` either refuses (``"²"``) or reads as a number the header never spelled.
    """
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else None


async def admit(
    request: web.Request,
    handler: Handler,
    *,
    publish: Callable[[web.Request], Awaitable[Any]],
) -> web.StreamResponse:
    """Run *handler* for a verified press as the owner; refuse anything else."""
    if "X-Internal-Secret" in request.headers:
        return _refused(request, "a press never carries the internal secret")
    if not _from_loopback(request):
        return _refused(request, "not from this machine's loopback")
    card_id = request.headers.get("X-Card-Id", "")
    if (
        request.method != "POST"
        or _route(request) != DECISION_ROUTE
        or request.match_info.get("card_id") != card_id
    ):
        return _refused(request, "a press reaches its own card's decision only")
    revision = _int(request.headers.get("X-Card-Revision", ""))
    step = _int(request.headers.get("X-Card-Step", ""))
    if revision is None or step is None:
        return _refused(request, "malformed card headers")
    body = await _body(request)
    if body is None:
        return _refused(request, "body too large")
    grant = press_token.check(
        request.headers.get(press_token.PRESS_HEADER, ""),
        card_id=card_id,
        revision=revision,
        op=request.headers.get("X-Card-Op", ""),
        step=step,
        method=request.method,
        path=request.path_qs,
        body=body,
    )
    if grant is None:
        return _refused(request, "token did not verify")
    owner_id = str(getattr(request.app["state"], "owner_id", "") or "")
    request["user"] = owner_id or "local-app"
    request["app"] = ""
    request["auth_token"] = ""
    request["is_dashboard_user"] = True
    request["auth_from_query_token"] = False
    request[REQUEST_KEY] = grant
    _audit(request, "allowed", presser=grant.presser)
    await publish(request)
    return await handler(request)
