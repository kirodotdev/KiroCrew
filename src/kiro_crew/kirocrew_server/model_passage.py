"""One model request passed on: what the session host and the server do alike.

A harness's request goes from its lease to the runner's session host, from there to
the server, and from the server to the provider. Each step reads the request whole (so
the host can send it again to a server that is just restarting), sends it on with the
headers :func:`onward` keeps, and streams the answer back as it comes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Iterable, Mapping, Optional

import aiohttp
from aiohttp import web

logger = logging.getLogger(__name__)

#: The largest request passed on. The providers take at most 32 MB.
MAX_BODY_BYTES = 64 << 20
#: A model may think for long before its next word.
TIMEOUT = aiohttp.ClientTimeout(total=None, connect=30, sock_connect=30, sock_read=900)
#: Headers that describe one connection, or that the next step writes itself.
_OWN_TO_A_STEP = frozenset(
    {
        "connection",
        "content-length",
        "cookie",
        "forwarded",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "set-cookie",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


class TooLarge(Exception):
    """The request is over :data:`MAX_BODY_BYTES`."""


def session() -> aiohttp.ClientSession:
    """A client for this: many streams at once, each answer's bytes left as they are."""
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=0),
        timeout=TIMEOUT,
        auto_decompress=False,
        trust_env=True,
        cookie_jar=aiohttp.DummyCookieJar(),
    )


async def body_of(request: web.BaseRequest) -> bytes:
    out = bytearray()
    async for chunk in request.content.iter_any():
        out += chunk
        if len(out) > MAX_BODY_BYTES:
            raise TooLarge()
    return bytes(out)


def onward(headers: Mapping[str, str], drop: Iterable[str] = ()) -> dict[str, str]:
    """``headers`` as the next step gets them, without those in ``drop``."""
    gone = {*_OWN_TO_A_STEP, *drop}
    return {k: v for k, v in headers.items() if k.lower() not in gone and not _forwarded(k)}


def _forwarded(name: str) -> bool:
    return name.lower().startswith("x-forwarded-")


async def answer(request: web.BaseRequest, came: aiohttp.ClientResponse) -> web.StreamResponse:
    """Stream ``came`` back as the answer to ``request``.

    One that breaks off part way has the connection it goes to broken off too, so the
    harness never takes what came for the whole.
    """
    out = web.StreamResponse(status=came.status, headers=onward(came.headers))
    if came.content_length is not None and request.method != "HEAD":
        out.content_length = came.content_length
    await out.prepare(request)
    try:
        if request.method != "HEAD":
            async for chunk in came.content.iter_any():
                await out.write(chunk)
        await out.write_eof()
    except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as exc:
        logger.info("model answer: broke off (%s)", type(exc).__name__)
        if request.transport is not None:
            request.transport.abort()
    return out


def refusal(status: int, message: str, *, kind: Optional[str] = None) -> web.Response:
    """An error in the shape each harness's provider gives one."""
    sort = kind or ("authentication_error" if status == 401 else "permission_error")
    return web.json_response(
        {
            "type": "error",
            "error": {"type": sort, "message": message},
            "code": sort,
            "__type": "AccessDeniedException" if status in (401, 403) else "ServiceException",
            "message": message,
        },
        status=status,
        headers={"Cache-Control": "no-store"},
    )


__all__ = [
    "MAX_BODY_BYTES",
    "TIMEOUT",
    "TooLarge",
    "answer",
    "body_of",
    "onward",
    "refusal",
    "session",
]
