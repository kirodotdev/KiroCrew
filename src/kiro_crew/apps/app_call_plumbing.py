"""What every gateway call an app makes with a sign-in it never sees has in common.

``apps/kiro_calls.py`` (Kiro BFF operations) and ``apps/connection_calls.py``
(Connection tools) differ in the upstream they reach and the credential they spend.
Everything an app's request meets before and after that is the same, and lives here
once:

* :class:`AppCallError`, the refusal both raise, rendered as the gateway's error
  contract by :func:`error_response` (``Retry-After: 1`` on a 429);
* the bounds on an app's input (:data:`MAX_REQUEST_BYTES`, :data:`MAX_INPUT_DEPTH`):
  :func:`read_body` reads a request until it ends and refuses past the size,
  :func:`parse_json_object` and :func:`check_json_object` admit only a plain JSON
  object within both bounds;
* the per-app in-flight gate (:data:`MAX_IN_FLIGHT`, :func:`enter`, :func:`leave`)
  over a count each family keeps for its own calls.

Each family raises its own subclass, so a caller can tell a Kiro call's refusal from a
Connection call's. Nothing here names an app, an upstream or a credential.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aiohttp import web

#: Largest JSON input read from a caller.
MAX_REQUEST_BYTES = 1024 * 1024
#: Deepest nesting of a JSON input.
MAX_INPUT_DEPTH = 32
#: Calls of one app, of one family, that may run at once.
MAX_IN_FLIGHT = 8
#: The size of one read of a request body.
READ_CHUNK = 64 * 1024


class AppCallError(Exception):
    """A call that did not succeed. ``code`` and ``status`` are the route's error body.

    ``upstream`` carries the upstream's own status, error type and message when the
    upstream answered an error. Nothing here holds a credential.
    """

    def __init__(
        self, status: int, code: str, message: str, *, upstream: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.upstream = upstream

    def body(self) -> dict[str, Any]:
        """``{"error": <message>, "code": <code>, "upstream": <upstream error or None>}``."""
        return {"error": self.message, "code": self.code, "upstream": self.upstream}


def _depth_ok(value: Any, depth: int = 0) -> bool:
    if depth > MAX_INPUT_DEPTH:
        return False
    if isinstance(value, dict):
        return all(_depth_ok(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return all(_depth_ok(v, depth + 1) for v in value)
    return True


def check_json_object(payload: Any, error: type[AppCallError]) -> dict[str, Any]:
    """*payload* when it is a plain JSON object within both bounds; else *error*."""
    if not isinstance(payload, dict):
        raise error(400, "invalid_json", "The input must be a JSON object.")
    if not _depth_ok(payload):
        raise error(413, "body_too_large", "The input is nested too deep.")
    try:
        size = len(json.dumps(payload, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise error(400, "invalid_json", "The input must be plain JSON.") from None
    if size > MAX_REQUEST_BYTES:
        raise error(413, "body_too_large", "The input is too large.")
    return payload


def parse_json_value(raw: bytes, error: type[AppCallError]) -> Any:
    """The JSON value of a request body; ``None`` when it is empty or holds ``null``. Raises *error*."""
    if len(raw) > MAX_REQUEST_BYTES:
        raise error(413, "body_too_large", "The input is too large.")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except RecursionError:
        raise error(413, "body_too_large", "The input is nested too deep.") from None
    except ValueError:
        raise error(400, "invalid_json", "The input must be a JSON object.") from None


def parse_json_object(raw: bytes, error: type[AppCallError]) -> dict[str, Any]:
    """A request body as a JSON object within both bounds; an empty body is ``{}``.

    Only an empty body is ``{}``: a body that holds JSON ``null`` is not an object and is
    refused like any other non-object.
    """
    if not raw:
        return {}
    return check_json_object(parse_json_value(raw, error), error)


async def read_body(request: Any, error: type[AppCallError]) -> bytes:
    """The whole body of *request*, read until it ends; past the size it is refused."""
    declared = getattr(request, "content_length", None)
    if isinstance(declared, int) and declared > MAX_REQUEST_BYTES:
        raise error(413, "body_too_large", "The input is too large.")
    raw = bytearray()
    while chunk := await request.content.read(READ_CHUNK):
        raw += chunk
        if len(raw) > MAX_REQUEST_BYTES:
            raise error(413, "body_too_large", "The input is too large.")
    return bytes(raw)


def error_response(exc: AppCallError) -> web.Response:
    """*exc* as the gateway's error contract, with ``Retry-After: 1`` on a 429."""
    from aiohttp import web  # noqa: PLC0415 - this module stays aiohttp-free to import

    return web.json_response(
        {"error": exc.message, "code": exc.code, "upstream": exc.upstream},
        status=exc.status,
        headers={"Retry-After": "1"} if exc.status == 429 else None,
    )


def enter(counts: dict[str, int], app: str) -> bool:
    """Count one more running call of *app* in *counts*; False when it is at the cap."""
    if counts.get(app, 0) >= MAX_IN_FLIGHT:
        return False
    counts[app] = counts.get(app, 0) + 1
    return True


def leave(counts: dict[str, int], app: str) -> None:
    """Count one call of *app* in *counts* as ended."""
    left = counts.get(app, 1) - 1
    if left > 0:
        counts[app] = left
    else:
        counts.pop(app, None)


__all__ = [
    "MAX_INPUT_DEPTH",
    "MAX_IN_FLIGHT",
    "MAX_REQUEST_BYTES",
    "READ_CHUNK",
    "AppCallError",
    "check_json_object",
    "enter",
    "error_response",
    "leave",
    "parse_json_object",
    "parse_json_value",
    "read_body",
]
