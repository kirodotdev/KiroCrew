"""``POST /api/owner-actions/agent/request``: an app tool asks core for an owner action.

An app's agent tool that needs the owner's yes answers with an envelope
(``{"owner_action": {"kind", "args", "wait"?}}``, built by ``ctx.owner_actions.ask``). The
``kirocrew-core`` server, which forwarded the tool call, posts that envelope here with the
key its strict gate verified for the calling chat, and relays this route's answer to the
model as the tool's result. This route:

1. is MACHINE-only: the path is in ``_STRICT_INTERNAL_API_PATHS`` and the handler
   re-asserts ``internal_auth``;
2. takes the app from the declaration of the named tool, never from the body, so a tool
   asks only for its own app;
3. reads the asking chat from the attested session alone
   (:mod:`kiro_crew.owner_actions.callers`);
4. runs the request flow (:func:`kiro_crew.owner_actions.requests.handle`) and answers
   ``200`` with its outcome, whatever the state; a malformed call is ``400``.

``POST /api/owner-actions/perform`` ``{request_id}`` is the one step of an ``owner.action``
card: it answers only a step the card hook admitted (the owner's own press on that card in
the dashboard, ``change_card_middleware``), and is ``403 card_required`` otherwise. It runs
:func:`kiro_crew.owner_actions.cards.perform_card`.

Standing grants (``owner_actions.grants``), the owner's own dashboard session only:
``GET /api/owner-actions/grants?app=`` lists them; ``POST /api/owner-actions/grants``
``{app, kind, scope, days?, uses?}`` makes one and runs only as the step of an
``owner.grant`` card (``card_required``); ``POST /api/owner-actions/grants/revoke``
``{id}`` or ``{app, kind}`` ends them, from the settings page or a revoke card. Each change is
one ``owner_action.grant`` or ``owner_action.revoke`` audit row.

Body: ``{"tool": str, "request": {"kind": str, "args": object, "wait"?: bool},
"wait_secs": number}``. ``wait_secs`` is how long the tool may still wait; the route never
waits longer than the owner's tool approval timeout. Refusals before the flow: 403
``loopback_only``, 400 ``invalid_json``, 404 ``unknown_tool``, 403 ``app_not_enabled``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers.owner_action_answer import action_response

logger = logging.getLogger(__name__)

REQUEST_PATH = "/api/owner-actions/agent/request"
PERFORM_PATH = "/api/owner-actions/perform"
GRANTS_PATH = "/api/owner-actions/grants"
REVOKE_PATH = "/api/owner-actions/grants/revoke"
_MAX_BODY_BYTES = 16384
#: The tool approval timeout when the config cannot be read.
_DEFAULT_APPROVAL_SECS = 600.0
#: How long past ``wait_secs`` the flow may take to answer. Less than the slack the
#: relay's post adds to it (``mcp_tools.app_tools_owner_actions``), so the answer still
#: reaches the tool.
_REPLY_SLACK_SECS = 5.0


def _sent_by(sender: Any) -> str:
    """The ``sent_by= owner=`` words naming who sent the asking turn, ``""`` for none known."""
    if sender is None:
        return ""
    who = "".join(ch if ch.isprintable() and not ch.isspace() else "_" for ch in sender.caller)
    return f" sent_by={who[:128] or '-'} owner={'yes' if sender.host_owner else 'no'}"


#: The audit outcome of each request state: an action the owner (or a grant or mode for
#: them) allowed, one denied or refused, and one nobody decided (still asked, unanswered,
#: no owner present). A state not listed reads as undecided, never as granted.
_AUDIT_OUTCOMES = {
    "done": "granted",
    "approved": "granted",
    "declined": "denied",
    "refused": "denied",
    "asked": "no_decision",
    "owner_no_answer": "no_decision",
    "owner_absent": "no_decision",
}


def _audit(outcome: str, resource: str, error: str = "", sender: Any = None) -> None:
    """One ``owner_action.request`` row: the caller is the transport (``kirocrew-core``),
    and *sender* (``owner_actions.callers.turn_sender``) is who sent the asking turn."""
    resource += _sent_by(sender)
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="kirocrew-core",
            operation="owner_action.request",
            outcome=outcome,
            source="app_routes",
            resources=resource,
            error=error,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the request
        logger.debug("owner action audit failed", exc_info=True)


def _refuse(
    status: int, code: str, error: str, resource: str = "", sender: Any = None
) -> web.Response:
    _audit("denied", resource, code, sender)
    return web.json_response({"code": code, "error": error}, status=status)


def approval_wait_limit() -> float:
    """The owner's ``agent.tool_approval_timeout_secs``. Blocking."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        return float(KiroCrewConfig.load().agent.tool_approval_timeout_secs)
    except Exception:  # noqa: BLE001 - an unread config waits the default
        return _DEFAULT_APPROVAL_SECS


def _tool_app(name: str) -> tuple[str, bool]:
    """``(app, enabled)`` of the app declaring tool *name*, ``("", False)`` for none. Blocking."""
    from kiro_crew.apps import app_agent_tools
    from kiro_crew.apps.manager import is_app_enabled

    tool = app_agent_tools.declared_tool(name)
    if tool is None:
        return "", False
    return tool.app, is_app_enabled(tool.app)


async def api_owner_action_request(request: web.Request) -> web.Response:
    """POST /api/owner-actions/agent/request -- see the module docstring."""
    from kiro_crew.dashboard.handlers._shared import read_bounded_json
    from kiro_crew.owner_actions import callers, requests

    if request.get("internal_auth") is not True:
        return _refuse(403, "loopback_only", "internal-secret authentication required")
    started = asyncio.get_running_loop().time()
    # The asking chat and who sent its turn, for every row from here on.
    chat = await callers.asking_chat(request)
    sender = callers.turn_sender(request.app["state"], chat)
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None or not isinstance(body, dict):
        return _refuse(400, "invalid_json", "body must be {tool, request, wait_secs}", "", sender)
    name, ask = body.get("tool"), body.get("request")
    wait = body.get("wait_secs", 0)
    if (
        not isinstance(name, str)
        or not isinstance(ask, dict)
        or not isinstance(ask.get("kind"), str)
        or isinstance(wait, bool)
        or not isinstance(wait, (int, float))
    ):
        return _refuse(400, "invalid_json", "body must be {tool, request, wait_secs}", "", sender)
    app, enabled = await asyncio.to_thread(_tool_app, name)
    if not app:
        return _refuse(404, "unknown_tool", f"no installed app declares {name!r}", name, sender)
    resource = f"{app}:{name} kind={ask['kind'][:64]}"
    if not enabled:
        return _refuse(403, "app_not_enabled", f"app {app!r} is not enabled", resource, sender)
    act = float(wait)
    waits = ask.get("wait", True) is not False
    if not waits:
        wait = 0
    wait = min(float(wait), await asyncio.to_thread(approval_wait_limit))
    requests.ensure_carriers()
    # nosemgrep: python.django.security.injection.ssrf.ssrf-injection-requests.ssrf-injection-requests - `requests` is owner_actions.requests, no outbound HTTP
    answer = await requests.handle(
        request.app["state"],
        app=app,
        tool=name,
        kind=ask["kind"],
        args=ask.get("args") or {},
        chat=chat,
        wait_secs=max(0.0, wait),
        act_secs=act,
        turn_by=sender,
        waits=waits,
        # Every step before the question shares what the tool still listens for.
        deadline=started + max(0.0, act) + _REPLY_SLACK_SECS,
    )
    _audit(
        _AUDIT_OUTCOMES.get(answer["state"], "no_decision"),
        f"{resource} chat={chat.kind} state={answer['state']}",
        str(answer.get("code") or ""),
        sender,
    )
    return web.json_response(answer)


async def api_owner_action_perform(request: web.Request) -> web.Response:
    """POST /api/owner-actions/perform -- the owner's press on an ``owner.action`` card."""
    from kiro_crew.change_card_owner_action import OUTCOME, STAGED_ONLY
    from kiro_crew.dashboard.change_cards import card_store_for
    from kiro_crew.dashboard.handlers.change_cards import HEADER_CARD_ID, is_admitted_card_step
    from kiro_crew.owner_actions import cards
    from kiro_crew.owner_actions.model import Answerer
    from kiro_crew.owner_actions.request_kinds import shown

    if not is_admitted_card_step(request):
        return web.json_response(
            {"code": cards.CARD_REQUIRED, "error": "only the owner's press on its card runs this"},
            status=403,
        )
    state = request.app["state"]
    card = card_store_for(state).get(request.headers.get(HEADER_CARD_ID, ""))
    if not isinstance(card, dict):
        return web.json_response({"code": cards.CARD_REQUIRED, "error": "no such card"}, status=403)
    by = Answerer.of_request(request)
    # The card's summary, which the asking chat's next turn reads, names who pressed: the
    # press names them once it is admitted (``cards.perform_card``).
    status, body = await cards.perform_card(state, card, await _typed_secret(request, card), by=by)
    answer = body.get("owner_action") if isinstance(body, dict) else None
    done = isinstance(answer, dict) and answer.get("state") == "done"
    result = answer.get("result") if isinstance(answer, dict) else None
    params = card.get("params")
    cutover = isinstance(params, dict) and params.get("kind") == "gateway.cutover"
    if done and cutover and isinstance(result, dict) and result.get(STAGED_ONLY) is True:
        # The card's own status says only applied; its summary names the manual restart.
        # Only core's cutover stages a checkout: any other kind's result is app data.
        staged = {STAGED_ONLY: True, "manual_restart": shown(result.get("manual_restart"))}
        card_store_for(state).add_result_data(str(card.get("id") or ""), OUTCOME, staged)
    return action_response(status, body)


async def _typed_secret(request: web.Request, card: dict[str, Any]) -> str:
    """The value the owner typed into the card of a secret kind, else ``""``.

    The card hook has already matched the body against the card's step, its typed field
    included. The value is handed to the action and is never logged or kept.
    """
    import json

    from kiro_crew.owner_actions.request_kinds import REQUEST_KINDS

    params = card.get("params")
    kind = params.get("kind") if isinstance(params, dict) else None
    spec = REQUEST_KINDS.get(kind) if isinstance(kind, str) else None
    if spec is None or not spec.secret:
        return ""
    if (request.content_length or 0) > _MAX_BODY_BYTES:
        return ""
    # The card hook read the body already (``request.json()``), so it is the cached bytes.
    raw = await request.read()
    try:
        body = json.loads(raw.decode("utf-8")) if 0 < len(raw) <= _MAX_BODY_BYTES else None
    except (UnicodeDecodeError, ValueError):
        body = None
    if not isinstance(body, dict):
        return ""
    value = body.get(spec.secret)
    return value if isinstance(value, str) else ""


def _grant_audit(request: web.Request, operation: str, outcome: str, resource: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resource,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the request
        logger.debug("owner action grant audit failed", exc_info=True)


async def _owner_refusal(request: web.Request, operation: str) -> web.Response | None:
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    if request.get("app") or request.get("internal_auth") is True:
        return web.json_response(
            {"code": "owner_only", "error": "the owner's own dashboard only"}, status=403
        )
    return await require_owner_dashboard_request(request, operation)


async def api_owner_action_grants(request: web.Request) -> web.Response:
    """GET /api/owner-actions/grants?app= -- the standing grants, for one app or all."""
    from kiro_crew.owner_actions import grants

    refused = await _owner_refusal(request, "owner_action.grants")
    if refused is not None:
        return refused
    app = request.query.get("app", "")
    live = await asyncio.to_thread(grants.store_for(request.app["state"]).live)
    rows = [grants.public(g) for g in live if not app or g.get("app") == app]
    return web.json_response({"grants": rows})


async def api_owner_action_grant(request: web.Request) -> web.Response:
    """POST /api/owner-actions/grants -- make one grant; only as an admitted card step."""
    from kiro_crew.dashboard.handlers._shared import read_bounded_json
    from kiro_crew.dashboard.handlers.change_cards import is_admitted_card_step
    from kiro_crew.owner_actions import cards, grants

    if not is_admitted_card_step(request):
        return web.json_response(
            {"code": cards.CARD_REQUIRED, "error": "a grant is made only by its card"},
            status=403,
        )
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None or not isinstance(body, dict) or not isinstance(body.get("app"), str):
        return web.json_response({"code": "invalid_json", "error": "invalid body"}, status=400)
    try:
        scope = grants.clean_scope(str(body.get("kind")), body.get("scope"))
        days, uses = grants.clean_terms(body.get("days"), body.get("uses"))
    except grants.GrantError as exc:
        return web.json_response({"code": exc.code, "error": exc.error}, status=400)
    store = grants.store_for(request.app["state"])
    async with store.lock:
        made = await asyncio.to_thread(store.add, body["app"], body["kind"], scope, days, uses)
    _grant_audit(
        request,
        "owner_action.grant",
        "success",
        f"grant={made['id']} app={made['app']} kind={made['kind']} days={days} uses={uses}",
    )
    return web.json_response({"ok": True, "grant": grants.public(made)})


async def api_owner_action_revoke(request: web.Request) -> web.Response:
    """POST /api/owner-actions/grants/revoke ``{id}`` or ``{app, kind}`` -- end grants."""
    from kiro_crew.dashboard.handlers._shared import read_bounded_json
    from kiro_crew.dashboard.handlers.change_cards import is_admitted_card_step
    from kiro_crew.owner_actions import grants

    if not is_admitted_card_step(request):
        refused = await _owner_refusal(request, "owner_action.revoke")
        if refused is not None:
            return refused
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None or not isinstance(body, dict):
        return web.json_response({"code": "invalid_json", "error": "invalid body"}, status=400)
    grant_id, app, kind = (str(body.get(k) or "") for k in ("id", "app", "kind"))
    if not grant_id and not (app and kind):
        return web.json_response(
            {"code": "invalid_json", "error": "name a grant id, or an app and a kind"}, status=400
        )
    store = grants.store_for(request.app["state"])
    async with store.lock:
        gone = await asyncio.to_thread(store.revoke, grant_id=grant_id, app=app, kind=kind)
    _grant_audit(
        request,
        "owner_action.revoke",
        "success",
        f"grant={grant_id or '-'} app={app or '-'} kind={kind or '-'} revoked={gone}",
    )
    return web.json_response({"ok": True, "revoked": gone})


__all__ = [
    "GRANTS_PATH",
    "REVOKE_PATH",
    "api_owner_action_grant",
    "api_owner_action_grants",
    "api_owner_action_revoke",
    "PERFORM_PATH",
    "REQUEST_PATH",
    "api_owner_action_perform",
    "api_owner_action_request",
    "approval_wait_limit",
]
