"""One error shape for the chat routes that change something, whatever layer refuses.

Those of :data:`_ROUTES`: make a chat, send to one, stop, continue, close and reopen one, and
take back or run a message that waits in one. A middleware can refuse each before its handler
runs, in the dashboard's flat shape or in plain text, which a client of the Crew API cannot
read. This one rewrites such an answer into the contract's error body. Who is refused, the
status and the headers stay as they are.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for

logger = logging.getLogger(__name__)

#: The covered routes, as they are registered.
_ROUTES: Final = frozenset(
    {
        ("POST", "/v1/crew/chats"),
        ("POST", "/v1/crew/chats/{chat_id}/messages"),
        ("POST", "/v1/crew/chats/{chat_id}/close"),
        ("POST", "/v1/crew/chats/{chat_id}/reopen"),
        ("POST", "/v1/crew/chats/{chat_id}/cancel"),
        ("POST", "/v1/crew/chats/{chat_id}/continue"),
        ("DELETE", "/v1/crew/chats/{chat_id}/queue/{message_id}"),
        ("POST", "/v1/crew/chats/{chat_id}/queue/{message_id}/run"),
    }
)
#: Headers of the first answer that the contract's body replaces.
_BODY_HEADERS: Final = frozenset({"content-type", "content-length", "content-encoding"})


def _is_covered(request: web.Request) -> bool:
    """Whether the router chose a covered route. It does so before any middleware runs, so
    this never reads the path itself and cannot take a spelling the router does not."""
    resource = getattr(getattr(request.match_info, "route", None), "resource", None)
    return (request.method, getattr(resource, "canonical", None)) in _ROUTES


def _names_another_origin(request: web.Request) -> bool:
    """Whether the ``Host`` is an app's or a relayed Crew's web origin, not this API's."""
    from kiro_crew.apps.app_web_origin import parse_app_host

    host = request.headers.get("Host", "")
    if parse_app_host(host) is not None:
        return True
    # The relay router's own cheap test, so its module is imported only for a ``kcr-`` name.
    if not host.lower().startswith("kcr-"):
        return False
    from kiro_crew.relay_viewer.browser_origin import parse_relay_host

    # ``False`` is a malformed name the router refuses itself; ``None`` it leaves to the
    # dashboard's ``Host`` check, like any other name.
    return parse_relay_host(host) is not None


@web.middleware
async def contract_refusals_middleware(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    """On the covered routes, any error of an inner layer in the contract's shape.

    Outer to every layer that can refuse, the deny-audit boundary included, so each keeps
    its own audit row. An error already in that shape goes on as it is, and so does every
    other route.
    """
    if not _is_covered(request) or _names_another_origin(request):
        return await handler(request)
    # Not at the top: the owner module imports the handlers, which a chain may not have yet.
    from kiro_crew.dashboard.crew_api_owner import _as_contract_error

    response: web.StreamResponse
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        response = exc
    except ConnectionResetError:
        raise  # the caller left: there is no one to answer
    except Exception:
        logger.exception("a Crew API chat route raised")
        return contract_error(
            500, "internal_error", "the gateway could not answer", request_id_for(request)
        )
    if response.status < 400:
        return response
    if response.status == 403 and response.content_type != "application/json":
        # The ``Host`` barrier and the CSRF check answer in plain text, with no code.
        shaped = contract_error(
            403,
            "origin_not_allowed",
            "the Host or Origin header is not allowed",
            request_id_for(request),
            {k: v for k, v in response.headers.items() if k.lower() not in _BODY_HEADERS},
        )
    else:
        shaped = _as_contract_error(response, request_id_for(request))
    if shaped is not response:
        shaped.cookies.update(response.cookies)
    return shaped
