"""What every ``/api/v1`` handler shares: errors, body validation and the route table.

The route table is the single description of the API. :func:`register` adds its
routes to the router and :mod:`~kiro_crew.kirocrew_server.api_openapi` renders the
same rows as the OpenAPI document, so the published contract cannot drift from
what the server answers. A request body is validated by the very JSON Schema the
document publishes (:func:`validate`, a strict subset: ``object`` with
``required`` and no extra keys (or ``additionalProperties: true`` for a document
another reader checks), ``string`` with lengths, ``enum`` and
``pattern``, ``integer`` with bounds, ``boolean``, ``array`` of one item shape).

Errors are always ``{"error": {"code", "message"}}`` with a stable ``code`` a
program branches on and a ``message`` a person reads. A refusal the caller can
answer (a share that needs confirming) adds its facts to ``error`` under names of
its own (:attr:`ApiError.detail`). Every HTTP route of the server, the runner
protocol's included, answers a refusal through :func:`error_response`.

A list that can grow pages the one way (:func:`read_page`, :func:`paged`): the
caller sends ``limit`` and the previous answer's ``next_cursor`` as ``cursor``, and
each answer carries ``next_cursor``, ``null`` on the last page. A cursor is opaque
to the caller.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping, Optional, Sequence, TypeVar

from aiohttp import web

from kiro_crew.kirocrew_server.context import (
    AUTH_KIND_KEY,
    MEMBER_KEY,
    ServerContext,
    context_of,
)
from kiro_crew.kirocrew_server.store import Member, StoreError, is_busy
from kiro_crew.stream_capped_read import read_capped

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
#: The largest JSON body an API call reads.
MAX_BODY_BYTES = 64 * 1024

#: Who may call a route.
ACCESS_PUBLIC = "public"
ACCESS_MEMBER = "member"
ACCESS_ADMIN = "admin"

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

_STATUS_FOR_STORE_CODE = {
    "not_found": 404,
    "last_admin": 409,
    "registration_refused": 403,
    "account_exists": 409,
    "already_set_up": 409,
    "token_limit": 409,
    "pool_in_use": 409,
    "too_many_tokens": 409,
    "desktop_limit": 409,
    "static_pool": 409,
    "desktop_pool": 409,
    "group_in_use": 409,
    "too_many_groups": 409,
}
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# What a string marked ``x-multiline`` (prose, such as a prompt or a reply) may not
# hold: control characters other than tab, line feed and carriage return.
_PROSE_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ApiError(Exception):
    """An answer other than success: raised by a handler, rendered by the middleware."""

    def __init__(
        self, status: int, code: str, message: str, detail: Optional[Mapping[str, Any]] = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        #: More of the refusal for a program to act on; never ``code`` or ``message``.
        self.detail = dict(detail or {})


def error_response(
    status: int, code: str, message: str, detail: Optional[Mapping[str, Any]] = None
) -> web.Response:
    """The one refusal body every route of the server answers.

    ``code`` is beside ``error`` as well as in it, where every Kiro Crew refusal has it.
    """
    error = {**(detail or {}), "code": code, "message": message}
    return web.json_response(
        {"error": error, "code": code}, status=status, headers={"Cache-Control": "no-store"}
    )


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"No such {what}.")


def from_store_error(exc: StoreError) -> ApiError:
    status = _STATUS_FOR_STORE_CODE.get(exc.code, 400)
    return ApiError(status, exc.code, str(exc))


def no_content() -> web.Response:
    """A success with nothing to say: what a ``DELETE`` answers unless its body informs."""
    return web.Response(status=204, headers={"Cache-Control": "no-store"})


def json_ok(payload: Any, *, created: bool = False) -> web.Response:
    """A success answer: 200, or 201 for a call that made a record."""
    headers = {"Cache-Control": "no-store"}
    if created:
        return web.json_response(payload, status=201, headers=headers)
    return web.json_response(payload, headers=headers)


# -- request helpers -------------------------------------------------------------------


def ctx_of(request: web.Request) -> ServerContext:
    return context_of(request.app)


def member_of(request: web.Request) -> Member:
    """The signed-in member; the sign-in middleware guarantees one on member routes."""
    member = request.get(MEMBER_KEY)
    if not isinstance(member, Member):
        raise ApiError(401, "unauthenticated", "Sign in first.")
    return member


def auth_kind_of(request: web.Request) -> str:
    return str(request.get(AUTH_KIND_KEY) or "")


async def call(ctx: ServerContext, method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a store method (or ``ctx.audit``) through :meth:`Store.call`, mapping its refusals.

    The method runs inline on the event loop (the store's module docstring says why).
    """
    try:
        return await ctx.store.call(method, *args, **kwargs)
    except StoreError as exc:
        raise from_store_error(exc) from None


async def read_body(request: web.Request, schema: Mapping[str, Any]) -> dict[str, Any]:
    """The request's JSON body, validated against ``schema``; ``{}`` when it has none."""
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        raise ApiError(413, "body_too_large", "The request body is too large.")
    raw = await read_capped(request.content, MAX_BODY_BYTES)
    if len(raw) > MAX_BODY_BYTES:
        raise ApiError(413, "body_too_large", "The request body is too large.")
    if not raw.strip():
        data: Any = {}
    else:
        if request.content_type != "application/json":
            raise ApiError(415, "unsupported_media_type", "Send the body as application/json.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "invalid_json", "The body is not valid JSON.") from None
    return validate(data, schema, "body")


def query_int(request: web.Request, name: str, default: int, low: int, high: int) -> int:
    raw = request.query.get(name)
    if raw is None or raw == "":
        return default
    if not raw.isdigit() or not low <= int(raw) <= high:
        raise ApiError(
            400, "invalid_request", f"{name} must be a whole number from {low} to {high}."
        )
    return int(raw)


def query_text(request: web.Request, name: str, limit: int = 128) -> str:
    value = request.query.get(name, "").strip()
    if len(value) > limit or _CONTROL_RE.search(value):
        raise ApiError(400, "invalid_request", f"{name} must be at most {limit} characters.")
    return value


# -- paging ----------------------------------------------------------------------------

#: The page size a list answers when the caller names none, and the most it answers.
DEFAULT_PAGE = 100
MAX_PAGE = 500
#: The query parameters of every paged list, as a route row documents them.
PAGE_QUERY: tuple[tuple[str, str, str], ...] = (
    ("limit", "integer", f"1-{MAX_PAGE}, default {DEFAULT_PAGE}"),
    ("cursor", "string", "The previous page's next_cursor"),
)
_MAX_CURSOR_CHARS = 512

T = TypeVar("T")
SortKey = tuple[Any, ...]


@dataclass(frozen=True)
class Page:
    """What a paged list was asked for: how many, and after which item's sort key."""

    limit: int
    after: Optional[SortKey]


def encode_cursor(key: SortKey) -> str:
    """An opaque cursor naming the item with sort key ``key``."""
    raw = json.dumps(list(key), separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(text: str) -> SortKey:
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        value = json.loads(raw.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        value = None
    if not isinstance(value, list) or not value:
        raise ApiError(400, "invalid_cursor", "cursor is not one this server answered.")
    if not all(isinstance(v, (str, int, float)) and not isinstance(v, bool) for v in value):
        raise ApiError(400, "invalid_cursor", "cursor is not one this server answered.")
    return tuple(value)


def read_page(request: web.Request, default: int = DEFAULT_PAGE) -> Page:
    """The ``limit`` and ``cursor`` a paged list was called with."""
    limit = query_int(request, "limit", default, 1, MAX_PAGE)
    cursor = query_text(request, "cursor", _MAX_CURSOR_CHARS)
    return Page(limit, _decode_cursor(cursor) if cursor else None)


def paged(
    items: Sequence[T],
    key: Callable[[T], SortKey],
    page: Page,
    *,
    descending: bool = False,
) -> tuple[list[T], Optional[str]]:
    """One page of ``items`` and the cursor of the next, or ``None`` on the last.

    ``items`` may come in any order: they are ordered by ``key`` (largest first with
    ``descending``), which must be unique per item, so a cursor names a place in the
    list that survives items being added or removed before it.
    """
    ordered = sorted(items, key=key, reverse=descending)
    if page.after is not None:
        after = page.after
        try:
            ordered = [i for i in ordered if (key(i) < after if descending else key(i) > after)]
        except TypeError:
            raise ApiError(400, "invalid_cursor", "cursor is not one for this list.") from None
    out = ordered[: page.limit]
    more = len(ordered) > page.limit
    return out, (encode_cursor(key(out[-1])) if more and out else None)


# -- validation ------------------------------------------------------------------------


def _invalid(where: str, message: str) -> ApiError:
    return ApiError(400, "invalid_request", f"{where} {message}.")


def validate(value: Any, schema: Mapping[str, Any], where: str) -> Any:
    """``value`` checked against ``schema``; strings marked ``x-trim`` come back trimmed.

    A string marked ``x-multiline`` may hold tabs and line breaks.
    """
    kind = schema.get("type")
    if isinstance(kind, list):
        # OpenAPI 3.1 spells a field that may be null as ``[<type>, "null"]``.
        others = [k for k in kind if k != "null"]
        if len(others) != 1:
            raise ValueError(f"unsupported schema type {kind!r}")  # a bug in a route table row
        if value is None and "null" in kind:
            return None
        return validate(value, {**schema, "type": others[0]}, where)
    if kind == "object":
        if not isinstance(value, dict):
            raise _invalid(where, "must be an object")
        if schema.get("additionalProperties") is True:
            # A free-form document, checked by the reader it is handed to.
            return value
        each = schema.get("additionalProperties")
        if isinstance(each, Mapping):
            # A map: any key, each value checked against one schema.
            if "maxProperties" in schema and len(value) > schema["maxProperties"]:
                raise _invalid(where, f"holds at most {schema['maxProperties']} entries")
            return {k: validate(v, each, f"{where}.{k}") for k, v in value.items()}
        props: Mapping[str, Any] = schema.get("properties", {})
        unknown = sorted(set(value) - set(props))
        if unknown:
            raise _invalid(where, f"has unknown fields: {', '.join(unknown)}")
        missing = [k for k in schema.get("required", ()) if k not in value]
        if missing:
            raise _invalid(where, f"is missing: {', '.join(missing)}")
        return {k: validate(v, props[k], f"{k}") for k, v in value.items()}
    if kind == "string":
        if not isinstance(value, str):
            raise _invalid(where, "must be a string")
        if schema.get("x-trim"):
            value = value.strip()
        if (_PROSE_CONTROL_RE if schema.get("x-multiline") else _CONTROL_RE).search(value):
            raise _invalid(where, "must not contain control characters")
        if len(value) < schema.get("minLength", 0):
            raise _invalid(where, f"must be at least {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise _invalid(where, f"must be at most {schema['maxLength']} characters")
        if "enum" in schema and value not in schema["enum"]:
            raise _invalid(where, f"must be one of {', '.join(schema['enum'])}")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise _invalid(where, "is not in the expected form")
        return value
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise _invalid(where, "must be a whole number")
        low, high = schema.get("minimum"), schema.get("maximum")
        if (low is not None and value < low) or (high is not None and value > high):
            raise _invalid(where, f"must be from {low} to {high}")
        return value
    if kind == "boolean":
        if not isinstance(value, bool):
            raise _invalid(where, "must be true or false")
        return value
    if kind == "array":
        if not isinstance(value, list):
            raise _invalid(where, "must be a list")
        if len(value) < schema.get("minItems", 0):
            raise _invalid(where, f"needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise _invalid(where, f"holds at most {schema['maxItems']} items")
        return [validate(v, schema["items"], f"{where}[{i}]") for i, v in enumerate(value)]
    raise ValueError(f"unsupported schema type {kind!r}")  # a bug in a route table row


# -- the route table -------------------------------------------------------------------


@dataclass(frozen=True)
class Route:
    """One API operation: what the router serves and what the document says."""

    method: str
    path: str
    handler: Handler
    operation_id: str
    summary: str
    access: str = ACCESS_MEMBER
    tag: str = "account"
    body: Optional[Mapping[str, Any]] = None
    response: Optional[Mapping[str, Any]] = None
    status: int = 200
    query: tuple[tuple[str, str, str], ...] = ()
    #: OpenAPI parameters beyond the path's and ``query`` (a header).
    parameters: tuple[Mapping[str, Any], ...] = ()
    #: Only a browser session may call it, never an API token.
    session_only: bool = False
    description: str = ""
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def full_path(self) -> str:
        return API_PREFIX + self.path


ROUTE_KEY = "kirocrew_server_route"


def register(app: web.Application, routes: list[Route]) -> None:
    """Add every row to ``app``'s router, each wrapped to enforce its own access."""
    for route in routes:
        app.router.add_route(route.method, route.full_path, _guarded(route))


def _guarded(route: Route) -> Handler:
    async def handler(request: web.Request) -> web.StreamResponse:
        request[ROUTE_KEY] = route
        if route.access != ACCESS_PUBLIC:
            member = member_of(request)
            if route.access == ACCESS_ADMIN and not member.is_admin:
                raise ApiError(403, "forbidden", "Only an admin may do this.")
            if route.session_only and auth_kind_of(request) != "session":
                raise ApiError(
                    403, "session_required", "Sign in with a browser to do this, not a token."
                )
        return await route.handler(request)

    handler.__name__ = route.operation_id
    return handler


@web.middleware
async def api_errors(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Render every failure under ``/api/v1`` as the uniform error body."""
    if not request.path.startswith(API_PREFIX + "/") and request.path != API_PREFIX:
        return await handler(request)
    try:
        return await handler(request)
    except ApiError as exc:
        return error_response(exc.status, exc.code, exc.message, exc.detail)
    except web.HTTPException as exc:
        if exc.status < 400:
            raise
        code = {
            404: "not_found",
            405: "method_not_allowed",
            413: "body_too_large",
        }.get(exc.status, "http_error")
        return error_response(exc.status, code, exc.reason)
    except Exception as exc:  # noqa: BLE001 - every failure answers the uniform body
        if is_busy(exc):
            return error_response(503, "busy", "The server is busy. Try again.")
        logger.exception("Kiro Crew Server api: %s %s failed", request.method, request.path)
        return error_response(500, "internal_error", "Something went wrong on the server.")
