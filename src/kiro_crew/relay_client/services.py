"""Service requests: what the relay itself sends this Crew on behalf of a named source.

A service request is a ``request`` frame that carries a ``service`` field. Only the
relay sets that field, and only on a frame it sends for one of its own doors (Slack's
is the first), never for a person. The caller ``user`` on such a frame is a display
spelling (``svc:<source>:...``) that a real person's id can also take, so the field,
never the spelling, is what marks the frame.

The relay sends a source's frames only on a connection whose ``hello`` offered the
feature word ``svc.<source>`` and whose ``ready`` agreed it. This client offers a
source only when the Crew's settings ask for it (``RelaySettings.services``), and
serves a service frame only when:

- its source was agreed on this connection,
- it carries no access token (a person's credential never rides a service frame),
- a handler for the source is registered here.

A frame without the field never reaches this module: it goes to the dashboard as
before. A service frame never reaches the dashboard: a refusal is answered here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable, Dict, Optional

from kiro_crew.relay_client.ingress import Headers
from kiro_crew.relay_client.protocol import SERVICE_SOURCE_RE
from kiro_crew.relay_client.token_source import HostCredential

logger = logging.getLogger(__name__)

#: The feature word prefix a source is offered and agreed under.
SERVICE_FEATURE_PREFIX = "svc."
#: The most body bytes a service request may carry. The relay's Slack door reads at
#: most this much from Slack, so a larger body never came from it.
SERVICE_BODY_MAX_BYTES = 256 * 1024


#: Each serving connection's host credential, the newest connection last.
_host_credentials: Dict[object, HostCredential] = {}


def note_host_credential(conn: object, credential: Optional[HostCredential]) -> None:
    """Record serving *conn*'s host credential, or drop it with ``None`` once *conn* ends."""
    if credential is None:
        _host_credentials.pop(conn, None)
    else:
        _host_credentials[conn] = credential


def host_credential() -> Optional[HostCredential]:
    """The newest serving connection's host credential, for calls a source answers through.

    A source's answers go to the relay's own door for it (Slack's ``/api/``), on
    the host token, so a Crew that holds a source's events needs no token of the
    source's own. ``None`` while no connection serves: before the first ``ready``,
    between a lost connection and the next one's ``ready``, and after a stop.
    """
    return [None, *_host_credentials.values()][-1]


def service_feature(source: str) -> str:
    """The feature word *source* is offered under in ``hello``."""
    return f"{SERVICE_FEATURE_PREFIX}{source}"


@dataclass(frozen=True)
class ServiceRequest:
    """One service request, read whole."""

    source: str
    method: str
    path: str
    #: The relay's display spelling of the caller; checked by the handler, never trusted alone.
    user: str
    body: bytes


#: A source's handler: answers with an HTTP status, quickly. Work that takes longer
#: than the relay waits (about 2 s for Slack) runs after the answer.
ServiceHandler = Callable[[ServiceRequest], Awaitable[int]]

_handlers: Dict[str, ServiceHandler] = {}


def register_service_handler(source: str, handler: ServiceHandler) -> None:
    """Serve *source*'s requests with *handler*, replacing any earlier one."""
    if not SERVICE_SOURCE_RE.match(source):
        raise ValueError(f"not a service source name: {source!r}")
    _handlers[source] = handler


def unregister_service_handler(source: str, handler: Optional[ServiceHandler] = None) -> None:
    """Stop serving *source*; with *handler*, only when it is still the registered one."""
    if handler is None or _handlers.get(source) is handler:
        _handlers.pop(source, None)


def service_handler(source: str) -> Optional[ServiceHandler]:
    return _handlers.get(source)


class ServiceAnswer:
    """A service request's answer: a status and no body (an ``IngressResponse``)."""

    headers: Headers = ()

    def __init__(self, status: int) -> None:
        self.status = status

    async def iter_body(self, chunk_size: int) -> AsyncIterator[bytes]:
        return
        yield b""  # pragma: no cover - makes this an async generator

    async def aclose(self) -> None:
        return None


async def read_capped(body: Optional[AsyncIterator[bytes]], limit: int) -> Optional[bytes]:
    """The whole of *body*, or ``None`` once it passes *limit* bytes."""
    if body is None:
        return b""
    pieces = []
    size = 0
    async for piece in body:
        size += len(piece)
        if size > limit:
            return None
        pieces.append(piece)
    return b"".join(pieces)


async def answer_service_request(
    *,
    source: str,
    agreed: bool,
    access_token: Optional[str],
    method: str,
    path: str,
    user: str,
    body: Optional[AsyncIterator[bytes]],
) -> ServiceAnswer:
    """Serve one service frame, or refuse it; never hands it to the dashboard."""
    if not agreed or access_token is not None:
        # Not agreed: the relay should never have sent it. A token: a person's
        # credential on a frame that claims to be the relay's own. Either way the
        # frame is not what it says, so it is refused rather than guessed at.
        logger.warning(
            "refused a relayed service request for %r (%s)",
            source,
            "not agreed on this connection" if not agreed else "it carried an access token",
        )
        return ServiceAnswer(403)
    handler = service_handler(source)
    if handler is None:
        # Agreed but not served yet (the Crew is still starting): the relay asks
        # the source to send it again.
        return ServiceAnswer(503)
    whole = await read_capped(body, SERVICE_BODY_MAX_BYTES)
    if whole is None:
        return ServiceAnswer(413)
    status = await handler(ServiceRequest(source, method, path, user, whole))
    return ServiceAnswer(status)
