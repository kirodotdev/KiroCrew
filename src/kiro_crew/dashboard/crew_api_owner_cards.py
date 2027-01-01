"""The Owner routes of change cards: ``GET /v1/crew/owner/cards`` and a card's decision.

A Bot proposes a change (its goal, model, approval mode, capabilities, memory, a
page) as a change card, and today only the owner's dashboard can answer it: the
browser sends each step of the card's plan to the settings route it names, and
``change_card_middleware`` verifies and records the step. A gateway started with
``--headless`` has no dashboard, so nobody could answer.

* ``GET /v1/crew/owner/cards`` serves the SAME handler as ``GET /api/cards/pending``,
  so its body is that route's body: the cards that wait, and those finished in the
  last 24 hours, each with its kind, preview, plan and undo plan.
* ``POST /v1/crew/owner/cards/{card_id}/decision`` takes ``{"decision": "apply" |
  "undo" | "dismiss"}`` and an optional ``revision``. ``apply`` and ``undo`` run the
  card's own plan, step by step, through the route each step names and through
  ``change_card_middleware``, so a step is checked and recorded exactly as a
  browser's is: the plan match, the re-read and compare before the first write
  (``409 changed_since_preview``, ``changed_since_apply`` for an undo), the
  checkpoint before the write, the undo plan made from the write's result. No HTTP
  request is made and no browser credential is minted: each step is a request made
  in this process from the caller's own verified request, carrying the identity
  token auth already proved. ``dismiss`` declines a card that waits (the Bot is
  told) and hides a finished one, through the dashboard's own handlers.

A plan step that needs a value only a person types (a secret's value) or a sign-in
the browser polls for cannot run here: such a card answers ``422
capability_unavailable`` before any step runs, and the dashboard still answers it.

Who may call: the machine owner alone. :func:`owner_route` refuses an app credential
``403 owner_only`` and :func:`_host_owner_twin` refuses a Shared Crew teammate, both
before a card is read. Every step writes an SEL row naming the real caller, the card
and its kind, and marks a card that loosens trust (``risk`` ``widen`` or
``code_exec``, or ``widen`` set).
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.crew_api_owner_goals import _host_owner_twin

# The card modules load on first use, as the /api card routes do (``mcp_routes._deferred``):
# this module is imported at gateway boot with the route table.
if TYPE_CHECKING:
    from types import ModuleType

logger = logging.getLogger(__name__)

LIST_OPERATION = "crew_api.owner_cards.list"
DECIDE_OPERATION = "crew_api.owner_cards.decide"

DECISION_APPLY = "apply"
DECISION_UNDO = "undo"
DECISION_DISMISS = "dismiss"
_DECISIONS = (DECISION_APPLY, DECISION_UNDO, DECISION_DISMISS)
_BODY_FIELDS = frozenset({"decision", "revision"})
_BODY_MAX = 4096

#: Request headers a step does not inherit from the decision request: its own body
#: sets the first two, a card step carries only its own card headers, and a channel
#: press token (``change_card_press_token``) is spent on the decision request.
_DROPPED_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "transfer-encoding",
        "idempotency-key",
        "x-card-press",
        "x-card-id",
        "x-card-revision",
        "x-card-op",
        "x-card-step",
        "x-session-key",
    }
)
#: The session key the dashboard's own card step sends (``website/src/api/cards.ts``):
#: a page with no chat to name. Routes read it as no chat (``agent_detail.py``).
_STEP_SESSION_KEY = "dashboard:ui"


def _card_routes() -> "ModuleType":
    from kiro_crew.dashboard.handlers import change_cards

    return change_cards


def _store(request: web.Request) -> Any:
    from kiro_crew.dashboard.change_cards import card_store_for

    return card_store_for(request.app["state"])


def _refused(
    request: web.Request, status: int, code: str, message: str, param: str = ""
) -> web.Response:
    response = contract_error(status, code, message, request_id_for(request))
    if param and isinstance(response.body, (bytes, bytearray)):
        body = json.loads(response.body)
        body["error"]["param"] = param
        response.body = json.dumps(body).encode()
    return response


def _widens(card: dict[str, Any], op: str) -> bool:
    from kiro_crew.change_card_catalog import RISK_CODE_EXEC, RISK_WIDEN

    if op == DECISION_UNDO:
        # An undo puts back whatever was there before the card, and the card's own
        # rating describes the apply, not that inverse (a mixed change rated normal can
        # restore an auto-approval). Every undo is marked; over-marking a row is safe.
        return True
    if op == DECISION_APPLY:
        return bool(card.get("widen")) or card.get("risk") in (RISK_WIDEN, RISK_CODE_EXEC)
    return False


def _audit_step(
    request: web.Request,
    card: dict[str, Any],
    op: str,
    method: str,
    path: str,
    status: int,
    *,
    outcome: str | None = None,
) -> None:
    # The marker and the request id go before the route: SEL clips ``resources``,
    # and a long Bot key in the path must not push them off the end. The id pairs
    # a ``requested`` row with the outcome row the same request writes after it.
    widen = " trust_widen" if _widens(card, op) else ""
    resources = (
        f"/v1/crew/owner/cards/{card.get('id') or ''} {card.get('kind')} {op}{widen}"
        f" {request_id_for(request)} {method} {path}"
    )
    from kiro_crew.dashboard.server import audit_actor

    ok = 200 <= status < 300
    # The label the enclosing Owner route's own row uses: the relayed person for a
    # relay-delivered request, with the proxy suffix for a forwarded one.
    _card_routes()._audit(
        audit_actor(request, str(request.get("user") or "unknown")),
        f"cards.{op}",
        outcome or ("ok" if ok else "error"),
        "" if outcome or ok else f"status={status}",
        resources=resources,
    )


def _needs_a_person(steps: list[dict[str, Any]]) -> bool:
    """Whether a step needs a value a person types, or a sign-in the browser polls for."""
    return any(
        step.get("repeat") or any(f.get("source") == "user" for f in step.get("fill") or [])
        for step in steps
    )


def _filled(
    step: dict[str, Any], evidence: list[dict[str, Any]]
) -> tuple[str, dict[str, Any] | None]:
    """*step*'s path and body with its ``step`` fills taken from the recorded *evidence*.

    The same values ``match_step`` holds the request to, so a filled step matches its
    plan by construction (the browser fills from the same responses, ``runPlan.ts``).
    """
    from kiro_crew import change_card_catalog as catalog

    path = str(step["path"])
    body = step.get("body")
    out = dict(body) if isinstance(body, dict) else None
    for fill in step.get("fill") or []:
        idx = int(fill["step"])
        source = evidence[idx] if idx < len(evidence) else {}
        value = source.get(fill["key"])
        if catalog.is_path_fill(fill):
            path = path.replace(
                catalog.placeholder(fill),
                urllib.parse.quote(value if isinstance(value, str) else "", safe=""),
            )
        elif out is not None:
            out[fill["field"]] = value
    return path, out


def _encodable(name: str, value: str) -> bool:
    """Whether a header the caller sent can be written into a step's request.

    aiohttp reads a header byte it cannot decode as a surrogate escape, and a clone
    writes its headers as strict UTF-8, so such a header is left off the step: no card
    route reads a header other than the card headers and the session key set below.
    """
    try:
        name.encode("utf-8")
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


async def _sub_request(
    template: web.Request,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    extra_headers: dict[str, str],
) -> web.Request:
    """A request for one step, made from *template*: the caller's verified request.

    It keeps everything token auth set on the caller's request (who they are, which
    app claim they hold) and nothing else: its own method, path, body and headers.
    """
    headers = {
        k: v
        for k, v in template.headers.items()
        if k.lower() not in _DROPPED_HEADERS and _encodable(k, v)
    }
    raw = b"" if body is None else json.dumps(body).encode()
    if body is not None:
        headers["Content-Type"] = "application/json"
    headers["Content-Length"] = str(len(raw))
    headers["X-Session-Key"] = _STEP_SESSION_KEY
    headers.update(extra_headers)
    from kiro_crew.dashboard.origin import trusted_front_peer

    sub = template.clone(
        method=method, rel_url=path, headers=headers, **trusted_front_peer(template)
    )
    _card_routes()._replay_payload(sub, raw)
    match = await template.app.router.resolve(sub)
    match.add_app(template.app)
    match.freeze()
    sub._match_info = match  # noqa: SLF001 - aiohttp keeps no public setter
    return sub


async def _run_plan(
    request: web.Request, template: web.Request, card_id: str, op: str, revision: object
) -> web.StreamResponse:
    from kiro_crew.config.loader_document import PendingEditBlocksSave
    from kiro_crew.dashboard.change_cards import CardError

    card_routes = _card_routes()
    store = _store(request)
    rec = store.get(card_id)
    # The card's state is judged before anything else, as a press's first step is:
    # an operation already finished answers the card, any other state its refusal.
    admitted = store.admission(rec, revision=revision, op=op)
    if admitted is None:
        return web.json_response(store.public(rec))
    if rec.get("inflight"):
        raise CardError(409, "card_busy", "another step of this card is running")
    steps, first = admitted
    if first >= len(steps):
        # Every step is recorded and the run that made the last one is still settling
        # the card (an undo checks the removal took): it answers when it is done.
        raise CardError(409, "card_busy", "this card is finishing a run; read it again")
    if _needs_a_person(steps):
        return _refused(
            request,
            422,
            "capability_unavailable",
            "this card needs a value or a sign-in only the dashboard can take",
        )
    # A run that stopped part way goes on from the step the card expects next.
    for index in range(first, len(steps)):
        step = steps[index]
        method = str(step["method"]).upper()
        path, body = _filled(step, store.step_evidence(rec, op))
        sub = await _sub_request(
            template,
            method,
            path,
            body,
            {
                card_routes.HEADER_CARD_ID: card_id,
                card_routes.HEADER_CARD_REVISION: str(revision),
                card_routes.HEADER_CARD_OP: op,
                card_routes.HEADER_CARD_STEP: str(index),
            },
        )
        # The workflow routes' own readiness gate, which runs in the middleware chain.
        # The relay's route boundary (kiro_relay.limits): a relayed owner cannot reach
        # through a card the local credential, vault and instance routes it refuses,
        # and neither can the owner on the trusted-front port.
        from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
        from kiro_crew.dashboard.kiro_relay.limits import remote_route_limit
        from kiro_crew.dashboard.origin import is_trusted_front_request
        from kiro_crew.dashboard.server import workflow_not_ready

        if _lts_gate_closed(request.app):
            # The LTS gate checked the decision once; a sign-out mid-plan closes it
            # for every later step, as it would for a dashboard press of that step.
            _audit_step(request, rec, op, method, sub.path, 403)
            return _refused(
                request, 403, "lts_gate_closed", "Kiro Crew is locked until you sign in to Kiro."
            )
        remote = published_relay_caller(request) is not None or is_trusted_front_request(request)
        if remote and remote_route_limit(sub.path):
            _audit_step(request, rec, op, method, sub.path, 422)
            return _refused(
                request,
                422,
                "capability_unavailable",
                "this card changes a local credential; answer it on this machine",
            )
        refused = workflow_not_ready(request.app["state"], sub.path)
        if refused is not None:
            _audit_step(request, rec, op, method, sub.path, refused.status)
            return refused
        if card_routes.route_key(sub) is None:
            # Every plan step names a hooked route (``HOOKED_ROUTES``), so a step that
            # does not is never run unverified.
            logger.warning("card %s step %d names no hooked route", card_id, index)
            _audit_step(request, rec, op, method, sub.path, 500)
            return _refused(request, 500, "internal_error", "this card's plan cannot run here")
        previous_error = rec.get("error")
        try:
            resp = await card_routes.change_card_middleware(sub, sub.match_info.handler)
        except PendingEditBlocksSave:
            # The middleware has already settled the interrupted step for review.
            _audit_step(request, rec, op, method, sub.path, 409)
            return _refused(
                request, 409, "file_pending_review", "a pending file edit needs owner review"
            )
        except web.HTTPException as exc:
            # A route that raises its answer is recorded like one that returns it.
            _audit_step(request, rec, op, method, sub.path, exc.status)
            return exc
        except asyncio.CancelledError:
            # A gateway stopping mid-step: the hook settles the card as interrupted;
            # the step it may have written is still recorded before the cancel goes on.
            _audit_step(request, rec, op, method, sub.path, 499)
            raise
        except Exception:
            # The hook has already settled the card for review; the step is
            # recorded, and the caller gets the contract error with no detail.
            logger.warning("card %s step %d raised", card_id, index, exc_info=True)
            _audit_step(request, rec, op, method, sub.path, 500)
            return _refused(request, 500, "internal_error", "this step failed; read the card")
        rec = _reread(store, card_id, rec)
        error = rec.get("error")
        # A route's 2xx can still leave the hook recording an incomplete undo.
        # Only an error recorded by this step overrides its HTTP success.
        if (
            200 <= resp.status < 300
            and isinstance(error, dict)
            and error is not previous_error
            and error.get("op") == op
            and error.get("step") == index
        ):
            _audit_step(request, rec, op, method, sub.path, 409)
            return _refused(request, 409, error["code"], error["message"])
        if resp.status < 400:
            data = card_routes._response_json(resp)
            if isinstance(data, dict) and data.get("card_replay") is True:
                # Another run already made this write: nothing ran here, so no step row.
                break
        _audit_step(request, rec, op, method, sub.path, resp.status)
        if resp.status >= 400:
            return resp
    return web.json_response(store.public(_reread(store, card_id, rec)))


def _lts_gate_closed(app: web.Application) -> bool:
    """Whether the LTS gate is closed now, read as its middleware reads it."""
    from kiro_crew.dashboard.lts_gate_middleware import (
        LOGIN_WATCH_APP_KEY,
        login_screen_required,
    )

    watch = app.get(LOGIN_WATCH_APP_KEY)
    if watch is not None:
        watch.sync()
    return login_screen_required(app)


def _reread(store: Any, card_id: str, rec: dict[str, Any]) -> dict[str, Any]:
    """The card as the store holds it now, or *rec* once a capacity sweep has dropped it.

    The hook settles the record in place, so a finished card that a concurrent
    proposal evicted mid-run still carries this run's outcome for the audit row
    and the answer.
    """
    from kiro_crew.dashboard.change_cards import CardError

    try:
        current: dict[str, Any] = store.get(card_id)
        return current
    except CardError as exc:
        if exc.status != 404:
            raise
        return rec


async def _dismiss(
    request: web.Request, template: web.Request, card_id: str, revision: object
) -> web.StreamResponse:
    """Decline a card that waits, or hide a finished one: the dashboard's own handlers."""
    from kiro_crew.dashboard.change_cards import STATUS_PENDING, CardError

    card_routes = _card_routes()
    rec = _store(request).get(card_id)
    path = f"/api/cards/{urllib.parse.quote(card_id, safe='')}"
    # As the dashboard's own dismiss: only a card that waits is declined; a failed
    # one is finished, so it is hidden and keeps its outcome.
    pending = rec["status"] == STATUS_PENDING
    if not pending and revision != rec["revision"]:
        # The dashboard's dismiss reads no revision: a card revised and finished
        # since the caller saw it is not hidden on that older word.
        raise CardError(409, "stale_revision", "the card changed since it was shown")
    step_path = f"{path}/cancel" if pending else f"{path}/dismiss"
    body = {"revision": revision} if pending else None
    sub = await _sub_request(template, "POST", step_path, body, {})
    # The owner's decision is recorded before anything acts on it. The outcome row
    # after carries the same request id; a requested row with none was cut off
    # (a shutdown, a dropped task): read the card for what it holds.
    _audit_step(request, rec, DECISION_DISMISS, "POST", sub.path, 0, outcome="requested")
    if pending:
        resp = await card_routes.api_cards_cancel(sub)
    else:
        resp = await card_routes.api_cards_dismiss(sub)
    _audit_step(request, rec, DECISION_DISMISS, "POST", sub.path, resp.status)
    return resp


async def api_owner_card_decision(request: web.Request) -> web.StreamResponse:
    """``POST /v1/crew/owner/cards/{card_id}/decision``: apply, undo or dismiss one card."""
    from kiro_crew.dashboard.origin import trusted_front_peer

    # Made before the body is read: aiohttp clones only a request whose body is unread.
    template = request.clone(**trusted_front_peer(request))
    if request.content_length is not None and request.content_length > _BODY_MAX:
        return _refused(request, 400, "invalid_request", "the body is too large")
    raw = bytearray()
    while len(raw) <= _BODY_MAX:
        chunk = await request.content.read(_BODY_MAX + 1 - len(raw))
        if not chunk:
            break
        raw.extend(chunk)
    if len(raw) > _BODY_MAX:
        return _refused(request, 400, "invalid_request", "the body is too large")
    try:
        body = json.loads(raw.decode(request.charset or "utf-8"))
    except (ValueError, LookupError, RecursionError):
        # LookupError: a Content-Type charset Python does not know.
        body = None
    if not isinstance(body, dict):
        return _refused(request, 400, "invalid_request", "the body must be a JSON object")
    unknown = sorted(set(body) - _BODY_FIELDS)
    if unknown:
        return _refused(
            request, 400, "invalid_request", f"unknown field {unknown[0]}", param=unknown[0]
        )
    decision = body.get("decision")
    if decision not in _DECISIONS:
        return _refused(
            request,
            400,
            "invalid_request",
            "decision must be apply, undo or dismiss",
            param="decision",
        )
    revision = body.get("revision")
    # null is read as left out (an SDK sends an unset optional field as null): the
    # card's own revision is used either way.
    if revision is not None and (type(revision) is not int or revision < 0):
        return _refused(
            request, 400, "invalid_request", "revision must be a whole number", param="revision"
        )
    from kiro_crew.dashboard.change_cards import CardError

    card_routes = _card_routes()
    card_id = request.match_info["card_id"]
    try:
        await card_routes._settle(request)
        rec = _store(request).get(card_id)
    except CardError as exc:
        return card_routes._refusal(exc)
    # The revision the caller saw, or the card's own: either way ``begin_step`` and
    # ``cancel`` hold the request to it.
    revision = rec["revision"] if revision is None else revision
    try:
        if decision == DECISION_DISMISS:
            return await _dismiss(request, template, card_id, revision)
        return await _run_plan(request, template, card_id, decision, revision)
    except CardError as exc:
        return card_routes._refusal(exc)


def owner_cards_route(handler: Handler, operation: str) -> Handler:
    """*handler* as an Owner route for the machine owner alone; a write is audited."""
    return owner_route(_host_owner_twin(handler, operation), operation)


def owner_cards_list_route() -> Handler:
    """The Owner twin of ``GET /api/cards/pending``, bound by the binder its twin uses."""
    from kiro_crew.dashboard.server import _deferred

    return owner_cards_route(_deferred("change_cards", "api_cards_pending"), LIST_OPERATION)
