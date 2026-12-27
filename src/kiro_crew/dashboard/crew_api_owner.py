"""Crew API Owner tier: ``/v1/crew/owner/*`` routes over the dashboard's own handlers.

Each Owner route serves the SAME handler as its ``/api/*`` twin, so a success body is
the twin's body byte for byte. What :func:`owner_route` adds is the Owner tier's
contract:

* Owner only. Every caller, an app token included, must pass
  :func:`require_owner_dashboard_request`, the gate the ``/api/*`` handlers use, which
  refuses an app token ``403 owner_only`` and writes the denial to the SEL trail. An
  Owner route is therefore never wider than its twin.
* A request id. The caller's ``X-Request-Id`` is kept when it is ``req_``-shaped;
  otherwise the gateway makes one. It is returned in the ``X-Request-Id`` header and in
  every error body.
* The ``Crew-API-Version`` response header.
* For a Public route that serves an app, two more judgements of the app's credential
  (:func:`crew_api_auth.route_refusal_now`), since the owner may take something away
  while the request is open: once the request's body is read, before the handler changes
  anything, and before a read's answer or a change's 4xx leaves (:func:`judged_answer`).
  A change the handler made is answered as made. What the route needs beyond its row is
  asked with the answer (:data:`crew_api_scopes.LAST_CHECK_KEY`). The same judgement is
  left on the request (:data:`crew_api_scopes.JUDGE_AGAIN_KEY`) for a change that waits
  below the handler, as a keyed one does for its key (``crew_api_idempotency.run_once``).
  A list of the grant's Bots is read again after the judgement, until it and the grant
  read the same (:func:`_access_now`).
* The contract error body ``{"error": {"type", "code", "message", "param",
  "request_id"}}`` in place of the dashboard's flat ``{"error": "...", "code": "..."}``.

The error body, request id and version header come from :mod:`crew_api_errors`, which
token auth also uses for a ``/v1/crew/`` refusal. A refusal another middleware answers (the
Bot prune gate) never reaches the route, so it keeps the dashboard's own shape, except on
the routes ``crew_api_errors.answers_refusals_in_contract_shape`` names.
"""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import Awaitable, Callable

from aiohttp import web

from kiro_crew.dashboard import local_authorization
from kiro_crew.dashboard.crew_api_auth import (
    app_owner_only_routes,
    crew_api_bearer,
    mark_judged,
    only_reads,
    refused_again,
    route_refusal_now,
    says_refused,
)
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    OWNER_PATH_PREFIX,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    contract_error,
)
from kiro_crew.dashboard.crew_api_errors import default_code as _default_code
from kiro_crew.dashboard.crew_api_errors import (
    request_id_for,
)
from kiro_crew.dashboard.crew_api_scopes import (
    CREDENTIAL_KEY,
    JUDGE_AGAIN_KEY,
    LAST_CHECK_KEY,
    require_scope,
)
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

__all__ = [
    "APP_SHELL",
    "OWNER_PATH_PREFIX",
    "app_route",
    "contract_error",
    "denied_row",
    "judged_answer",
    "owner_route",
    "request_id_for",
]

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

#: The reads whose answer is the grant's own Bots: a Bot the owner takes away changes the
#: answer and refuses nothing, so :func:`owner_route` reads them again after the judgement.
_BOT_LISTS = frozenset(
    {("GET", "/v1/models"), ("GET", "/v1/crew/capabilities"), ("GET", "/v1/crew/bots")}
)

#: The attribute that marks a handler served through :func:`owner_route` or
#: :func:`app_route`: an app's request to it is judged again before its answer leaves.
APP_SHELL = "crew_api_app_shell"
#: The ``denied`` rows an :func:`app_route` handler wrote, held until its answer stands.
_DENIED_ROWS = "crew_api_denied_rows"

# Headers of the handler's error response that the contract body replaces.
_BODY_HEADERS = frozenset({"content-type", "content-length", "content-encoding"})


def _as_contract_error(response: web.StreamResponse, request_id: str) -> web.Response:
    """Rewrite a handler's flat error response into the contract shape."""
    raw = getattr(response, "body", None)
    parsed: object = None
    if isinstance(raw, (bytes, bytearray)):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
    fields = parsed if isinstance(parsed, dict) else {}
    if isinstance(fields.get("error"), dict) and isinstance(response, web.Response):
        # Already in the contract shape (``contract_error``): its code and extra
        # fields are the handler's own.
        return response
    code = fields.get("code")
    message = fields.get("error")
    code = code if isinstance(code, str) else ""
    message = message if isinstance(message, str) else ""
    status = response.status
    kept = {k: v for k, v in response.headers.items() if k.lower() not in _BODY_HEADERS}
    return contract_error(
        status,
        code or _default_code(status),
        message or (response.reason or ""),
        request_id,
        headers=kept,
    )


class _BodyRefused(Exception):
    """An app's request whose credential stopped being good while its body arrived."""

    def __init__(self, response: web.Response) -> None:
        super().__init__(response.status)
        self.response = response


def _judge_once_read(request: web.Request, key: tuple[str, str]) -> None:
    """Judge the app's credential again each time the handler has read the whole body, whose
    pace the app sets. ``read`` is what ``text`` and ``json`` read by, so no handler can
    act on a body that was not judged; one it refuses unread is still refused unread. A
    token that ran out while the body came refuses a change and not a read, as nothing
    but time took it away and a read is answered by :func:`judged_answer`'s rule."""
    read = request.read

    async def read_then_judge() -> bytes:
        body = await read()
        denied = await route_refusal_now(request, key, expired_ok=only_reads(key))
        if denied is not None:
            raise _BodyRefused(denied)
        return body

    # In the instance's own dict: aiohttp warns of any other attribute set on a request.
    request.__dict__["read"] = read_then_judge


async def judged_answer(
    request: web.Request, key: tuple[str, str], answer: web.StreamResponse
) -> web.StreamResponse:
    """*answer* of an app's request on route *key*, or the refusal the request gets now.

    Everything a read answers is judged, its failures too: they tell what exists. Of a
    route that changes something only a 4xx is: it did nothing, so a refusal hides no
    change. Its 2xx is answered as made, and its 5xx, a fixed sentence, may stand for a
    change that was made. A stream judged its own writes. The token's own expiry refuses
    nothing here: the work is done. What the route needs beyond its row, a Bot or a switch
    of the grant, is asked last, by the call the handler left on the request
    (:data:`crew_api_scopes.LAST_CHECK_KEY`)."""
    if (
        answer.prepared
        or says_refused(answer)
        or not (only_reads(key) or 400 <= answer.status < 500)
    ):
        return answer
    # The judgement's own row is written as it refuses, and replaces the handler's held ones.
    held = request.pop(_DENIED_ROWS, None)
    try:
        denied = await route_refusal_now(request, key, expired_ok=True)
        last_check = request.get(LAST_CHECK_KEY)
        if denied is None and last_check is not None:
            denied = await last_check()
    finally:
        if held is not None:
            request[_DENIED_ROWS] = held
    if denied is not None and held is not None:
        held.clear()
    # Judged: a shell around a handler that judged its own answer does not judge it again.
    return mark_judged(answer if denied is None else denied)


async def _access_now(request: web.Request) -> object:
    """What the owner gives the app of *request* now. The grant's status, scopes and Bots
    are of one read of its record, the last one here. Equal before and after a list was
    read and judged, both were of that one state of the grant. ``None`` when the
    record cannot be read: what the list may name is then unknown."""

    def read() -> object:
        store = local_authorization.gateway_local_authorization()
        found = store.verify(crew_api_bearer(request) or "", expired_ok=True)
        try:
            return found, store.grant(request[CREDENTIAL_KEY].grant_id)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    return await asyncio.to_thread(read)


def _same_answer(one: web.StreamResponse, other: web.StreamResponse) -> bool:
    """Whether two answers of one Bot list are alike, but for whether a Bot is busy: that
    changes with every turn, and is no access."""

    def told(answer: web.StreamResponse) -> object:
        body = getattr(answer, "body", None)
        parsed = json.loads(body) if isinstance(body, bytes) else body
        rows = parsed.get("data") if isinstance(parsed, dict) else None
        for row in rows if isinstance(rows, list) else []:
            row.pop("status", None)
        return answer.status, parsed

    return told(one) == told(other)


def owner_route(
    handler: Handler,
    operation: str,
    *,
    app_route: tuple[str, str] | None = None,
) -> Handler:
    """Serve *handler* as an Owner route (see the module docstring).

    *app_route* is given by a Public route that also serves an app: its own key in
    ``crew_api_scopes.ROUTES``. A request that carries a verified app credential is
    then judged by that row (``require_scope``) in place of the owner gate, and again as
    the module docstring says. A handler that sends a stream judges its own writes.
    Without *app_route* the owner gate judges every caller, and refuses an app credential.

    A handler that takes its body part by part (``request.multipart``) calls
    ``route_refusal_now`` itself once it has it all.
    """

    async def _handled(request: web.Request) -> web.StreamResponse:
        try:
            return await handler(request)
        except _BodyRefused as refused:
            return refused.response
        except web.HTTPException as exc:
            return contract_error(
                exc.status, _default_code(exc.status), exc.reason, request_id_for(request)
            )

    @functools.wraps(handler)
    async def _owner(request: web.Request) -> web.StreamResponse:
        request_id = request_id_for(request)
        response: web.StreamResponse
        denied: web.Response | None
        judged_by = app_route if request.get(CREDENTIAL_KEY) is not None else None
        if judged_by is not None:
            denied = require_scope(request, judged_by, app_owner_only_routes())
        else:
            denied = await require_owner_dashboard_request(request, operation)
        if denied is not None:
            response = _as_contract_error(denied, request_id)
        else:
            if judged_by is not None:
                _judge_once_read(request, judged_by)
                request[JUDGE_AGAIN_KEY] = functools.partial(route_refusal_now, request, judged_by)
            given = await _access_now(request) if judged_by in _BOT_LISTS else None
            response = await _handled(request)
            if judged_by is not None:
                read = response
                response = await judged_answer(request, judged_by, read)
                # The same list and grant before and after the judgement: as it was judged.
                while judged_by in _BOT_LISTS and response is read:
                    again = await _handled(request)
                    before, given = given, await _access_now(request)
                    if given is None:
                        response = await refused_again(
                            request, 503, "instance_unavailable", "the grant is unavailable"
                        )
                        break
                    if given == before and _same_answer(again, read):
                        break
                    read = again
                    response = await judged_answer(request, judged_by, read)
            if response.status >= 400:
                response = _as_contract_error(response, request_id)
        response.headers[REQUEST_ID_HEADER] = request_id
        response.headers[VERSION_HEADER] = CREW_API_VERSION
        return response

    setattr(_owner, APP_SHELL, True)
    return _owner


def denied_row(request: web.Request, write: Callable[[], None]) -> None:
    """Write the ``denied`` row of a refusal *request*'s handler answers, by *write*.
    Under :func:`app_route` it is held until the request ends, and dropped when a
    judgement of the credential refuses it (:func:`judged_answer`), whose own row stands:
    a request writes at most one ``denied`` row."""
    held = request.get(_DENIED_ROWS)
    if held is None:
        write()
    else:
        held.append(write)


def app_route(handler: Handler, key: tuple[str, str]) -> Handler:
    """Serve *handler*, a route *key* that judges its callers itself, as
    :func:`owner_route` serves an app on a Public route: an app credential is judged
    again once the body is read and before the answer leaves (:func:`judged_answer`), and
    the rows of :func:`denied_row` are written as the request ends, on every exit."""

    @functools.wraps(handler)
    async def _app(request: web.Request) -> web.StreamResponse:
        if request.get(CREDENTIAL_KEY) is None:
            return await handler(request)
        held: list[Callable[[], None]] = []
        request[_DENIED_ROWS] = held
        _judge_once_read(request, key)
        request[JUDGE_AGAIN_KEY] = functools.partial(route_refusal_now, request, key)
        try:
            try:
                made = await handler(request)
            except _BodyRefused as refused:
                held.clear()
                made = refused.response
            except web.HTTPException as exc:
                made = contract_error(
                    exc.status, _default_code(exc.status), exc.reason, request_id_for(request)
                )
            response = await judged_answer(request, key, made)
        finally:
            # On every exit, an unexpected error's too: at most one row, the one that stands.
            request.pop(_DENIED_ROWS, None)
            for write in held:
                write()
        response.headers[REQUEST_ID_HEADER] = request_id_for(request)
        response.headers[VERSION_HEADER] = CREW_API_VERSION
        return response

    setattr(_app, APP_SHELL, True)
    return _app
