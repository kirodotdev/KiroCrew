"""``POST /v1/crew/bots``: an installed App makes a Bot from one of its own templates.

The App is the one whose grant the credential belongs to: a grant of kind ``installed``
(:mod:`kiro_crew.dashboard.local_authorization_installed`), whose App name token auth
read from the grant's record (``LocalCredential.app``), never from the token or a name
the program chose. A template is one of that App's own agents, the agent files its
manifest ships (``app_members_agent.is_own_agent``). The owner agreed to both at
install: the trust prompt lists ``permissions.members`` (the App may make Bots of its
own), the ``bots:create`` line of ``permissions.crewApi``, and the App's agents. So no
second card is raised here, and nothing here can grant more than that: the Bot is made
by ``ctx.members.create`` (:class:`kiro_crew.apps.app_members_sdk.AppMembersSDK`), whose
add refuses any approval or tool setting the Bot's own file does not already hold.

Any other caller is refused: a credential of another kind is 403
``entitlement_required`` naming ``bots.create``, and the machine owner's own session is
422 ``capability_unavailable``, since the owner makes Bots in the dashboard. Everything
sits behind the ``installed_app_crew_api`` feature preview: while it is off the handler
reads nothing, and answers an installed App's credential 403 ``grant_paused`` and any
other caller 404.

The request names the template and the Bot's name. It cannot carry prompt text, a
model or tools: any other field is 400 ``unsupported_parameter``. The Bot that is made joins the grant's Bot range
(``local_authorization._installed_bots``), and the answer is its ``Bot`` row, as
``GET /v1/crew/bots`` lists it. ``Idempotency-Key`` is not read: a retry of a create
that went through is 409 ``name_taken``, and makes no second Bot.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    contract_error,
    request_id_for,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.local_authorization import LocalCredential

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/bots"
ROUTE_KEY: Final = ("POST", PATH)
#: The route's action name in ``route_access`` and on its audit rows.
OPERATION: Final = "crew_api.bots.create"
SCOPE: Final = "bots:create"
ENTITLEMENT: Final = "bots.create"
#: The largest body read: a Bot name and a template name, both short.
BODY_MAX: Final = 16 * 1024
_FIELDS: Final = frozenset({"template", "name"})

#: ``AppMemberRefused`` codes, each with the answer the contract gives it.
_REFUSALS: Final[dict[str, tuple[int, str, str]]] = {
    # Only an installed App's credential is told these two: token auth's own answer for
    # the grant they pause.
    "preview_off": (403, "grant_paused", "the App's grant is paused"),
    "not_enabled": (403, "grant_paused", "the App's grant is paused"),
    "not_own_agent": (404, "not_found", "no such template"),
    "invalid_name": (400, "invalid_request", "name is not a valid Bot name"),
    "name_taken": (409, "name_taken", "another Bot has this name"),
    "name_is_an_agent": (409, "name_taken", "an agent has this name"),
    "not_declared": (403, "entitlement_required", "the App does not declare members"),
    "not_approved": (403, "entitlement_required", "the owner has not approved members"),
    "reserved_name": (403, "entitlement_required", "this App may not make Bots"),
    "too_many_members": (422, "capability_unavailable", "the App has too many Bots"),
    "agent_uncarried": (422, "capability_unavailable", "the template cannot be given to a Bot"),
    "harness_unsupported": (422, "capability_unavailable", "the template cannot be given"),
}


def _refusal(code: str, request_id: str) -> web.Response:
    status, error, message = _REFUSALS.get(
        code, (503, "instance_unavailable", "the Bot could not be made now")
    )
    # A 403 for the entitlement names it, as token auth's does.
    extra = {"entitlement": ENTITLEMENT} if error == "entitlement_required" else None
    return contract_error(status, error, message, request_id, extra=extra)


class _BadRequest(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _audit(request: web.Request, error: str) -> None:
    """The denial row of a caller refused here; ``ctx.members`` audits the create itself."""
    from kiro_crew.dashboard.crew_api_owner import denied_row

    denied_row(request, functools.partial(_write_row, request, error))


def _write_row(request: web.Request, error: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=OPERATION,
            outcome="denied",
            source="crew-api",
            resources=PATH,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit row must never change the outcome
        logger.warning("No audit row written for a refused %s", OPERATION)


def _not_installed(request: web.Request, request_id: str) -> web.Response:
    """The 403 of a credential that is not an installed App's: only such a grant holds
    the entitlement, and only an installed App has templates."""
    _audit(request, "not_installed")
    return contract_error(
        403,
        "entitlement_required",
        f"needs {ENTITLEMENT}",
        request_id,
        extra={"entitlement": ENTITLEMENT},
    )


NAME_MAX = 80


def _text(body: dict[str, Any], key: str) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or not value:
        raise _BadRequest(400, "invalid_request", f"{key} must be a non-empty string")
    return value


def _fields(raw: bytes) -> dict[str, str]:
    """The body's fields, each checked for type before any use, or 400."""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:  # nested too deep
        raise _BadRequest(400, "invalid_request", "the body must be a JSON object") from exc
    if not isinstance(body, dict):
        raise _BadRequest(400, "invalid_request", "the body must be a JSON object")
    extra = sorted(set(body) - _FIELDS)
    if extra:
        # A prompt, a model or tools would be a Bot the owner never saw at install.
        raise _BadRequest(400, "unsupported_parameter", f"{extra[0]} is not supported")
    name = _text(body, "name")
    if len(name) > NAME_MAX:
        # CreateBotRequest's own limit, so a request the clients can build is the
        # request this route takes.
        raise _BadRequest(400, "invalid_request", f"name is longer than {NAME_MAX} characters")
    return {"template": _text(body, "template"), "name": name}


async def _read_body(request: web.Request) -> dict[str, str]:
    from kiro_crew.dashboard.handlers._shared import read_capped_body

    # The cap holds with or without a Content-Length: a chunked body is read only
    # until it passes BODY_MAX.
    try:
        raw = await read_capped_body(request, BODY_MAX)
    except web.RequestPayloadError as exc:  # such as a body that is not its Content-Encoding
        raise _BadRequest(400, "invalid_request", "the body could not be read") from exc
    if raw is None:
        raise _BadRequest(413, "payload_too_large", "the body is too large")
    return _fields(raw)


def _bot_row(name: str, member_id: str, app: str) -> dict[str, Any]:
    """The new Bot's ``Bot`` row, as ``GET /v1/crew/bots`` builds it. File IO.

    Read from one roster snapshot, and only while the name is still the Bot this
    create made for *app*: a Bot the owner made under that name meanwhile is not it
    (KeyError)."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import crew_api_bots, local_authorization

    cfg = KiroCrewConfig.load()
    agent = cfg.agents.get(name)
    if (
        agent is None
        or getattr(agent, "member_id", "") != member_id
        or getattr(agent, "source", "") != app
    ):
        raise KeyError(name)
    row, _thread, _member = crew_api_bots._row(
        cfg, name, local_authorization.bot_identities(cfg).get(name)
    )
    return row


def _app_refusal(app: str, template: str) -> str:
    """Why *app* may not make a Bot from *template* now, or ``""``. File IO; fails closed.

    The conditions the credential does not carry: the feature preview, the App's members
    grant (declared, approved, turned on) and that *template* is still its own agent."""
    from kiro_crew import edition_locks
    from kiro_crew.apps.app_members_agent import is_own_agent
    from kiro_crew.apps.app_members_sdk import NOT_OWN_AGENT, grant_refusal
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME

    if not edition_locks.preview_on(PREVIEW_NAME):
        return "preview_off"
    return grant_refusal(app) or ("" if is_own_agent(app, template) else NOT_OWN_AGENT)


async def _refused_now(
    request: web.Request,
    request_id: str,
    admitted: LocalCredential,
    template: str,
) -> web.Response | None:
    """The refusal this create gets as everything stands now, or ``None``.

    Asked before the Bot is made and again after, so no condition of the first can be
    missing from the second. Token auth judges the credential (signature, expiry, grant,
    install, scope, entitlement, pause); it must still be *admitted*'s grant and App; and
    :func:`_app_refusal` judges the rest off the event loop. What cannot be judged is
    refused 503."""
    from kiro_crew.dashboard.crew_api_auth import recheck_app_credential
    from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
    from kiro_crew.dashboard.local_authorization import KIND_INSTALLED

    if (refused := await recheck_app_credential(request)) is not None:
        return refused
    fresh = request[CREDENTIAL_KEY]
    if fresh.grant_id != admitted.grant_id:
        return contract_error(401, "invalid_token", "The access token is not valid.", request_id)
    if fresh.kind != KIND_INSTALLED or fresh.app != admitted.app:
        return _not_installed(request, request_id)
    return await _app_refused_now(request, request_id, admitted.app, template)


async def _app_refused_now(
    request: web.Request, request_id: str, app: str, template: str
) -> web.Response | None:
    """:func:`_app_refusal` as an answer, or ``None``."""
    try:
        code = await asyncio.to_thread(_app_refusal, app, template)
    except Exception:  # noqa: BLE001 - what cannot be judged is not allowed
        logger.warning("Crew API: a create of a Bot could not be judged")
        code = "unjudged"
    if code:
        _audit(request, code)
        return _refusal(code, request_id)
    return None


async def _make(
    request: web.Request, request_id: str, credential: LocalCredential, fields: dict[str, str]
) -> web.StreamResponse:
    """Make the Bot, judge everything once more, and answer it or delete it again.

    One unit: the caller runs it to completion, so a cancelled handler (a gateway that
    stops) cannot leave between the write and the check that may take it back."""
    from kiro_crew.apps.app_members_sdk import AppMemberRefused, AppMembersSDK
    from kiro_crew.dashboard.crew_api_owner import denied_row, judged_answer
    from kiro_crew.dashboard.crew_api_scopes import LAST_CHECK_KEY

    members = AppMembersSDK(
        credential.app, request.app, on_denied=functools.partial(denied_row, request)
    )
    try:
        member = await members.create(fields["name"], agent=fields["template"])
    except AppMemberRefused as exc:
        # It waited for the config lock, and a taken name tells of another Bot.
        request[LAST_CHECK_KEY] = functools.partial(
            _app_refused_now, request, request_id, credential.app, fields["template"]
        )
        return await judged_answer(request, ROUTE_KEY, _refusal(exc.code, request_id))
    except Exception:  # noqa: BLE001 - answered in the contract's error body
        logger.exception("Crew API: a Bot could not be made")
        return contract_error(500, "internal_error", "the Bot could not be made", request_id)
    row: dict[str, Any] | None = None
    try:
        row = await asyncio.to_thread(_bot_row, member.name, member.member_id, credential.app)
    except Exception:  # noqa: BLE001 - the Bot is made; only its row could not be read
        # The owner removed it meanwhile, or the roster could not be read: no row that
        # is not the Bot as GET /v1/crew/bots lists it.
        logger.warning("Crew API: a new Bot's row could not be read")
    # The make waits for the config lock, and neither a revoke nor an App update takes
    # it: judge everything once more, last before the answer, and delete the Bot again
    # (by its member id) when any of it went meanwhile.
    # Its refusal carries its own one row.
    refused = await _refused_now(request, request_id, credential, fields["template"])
    if refused is not None:
        await members._undo_create(member)
        return refused
    if row is None:
        return contract_error(
            503, "instance_unavailable", "the Bot was made but could not be read", request_id
        )
    return web.json_response(row, status=201)


async def _answer(request: web.Request, request_id: str) -> web.StreamResponse:
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.crew_api_auth import app_owner_only_routes
    from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, require_scope
    from kiro_crew.dashboard.local_authorization import KIND_INSTALLED

    credential = request.get(CREDENTIAL_KEY)
    if not await asyncio.to_thread(edition_locks.preview_on, PREVIEW_NAME):
        _audit(request, "preview_off")
        if credential is not None and credential.kind == KIND_INSTALLED:
            # Turned off since token auth admitted it.
            return _refusal("preview_off", request_id)
        return contract_error(404, "not_found", "not found", request_id)
    # With this route's own key: an app credential is judged by its row again.
    if (denied := require_scope(request, ROUTE_KEY, app_owner_only_routes())) is not None:
        _audit(request, "scope")
        return denied
    if credential is None:
        # A first-party session: no App, so no template. The owner makes Bots in the
        # dashboard.
        _audit(request, "no_app")
        return contract_error(
            422,
            "capability_unavailable",
            "only an installed App makes a Bot from a template",
            request_id,
        )
    if credential.kind != KIND_INSTALLED or not credential.app:
        return _not_installed(request, request_id)
    try:
        fields = await _read_body(request)
    except _BadRequest as bad:
        _audit(request, bad.code)
        return contract_error(bad.status, bad.code, bad.message, request_id)
    # The body read is paced by the client: the App may have been turned off, or lost
    # the scope or entitlement, meanwhile. Judge the request as it is now.
    if (
        refused := await _refused_now(request, request_id, credential, fields["template"])
    ) is not None:
        return refused
    return await run_to_completion(_make(request, request_id, credential, fields))


async def api_bot_create(request: web.Request) -> web.StreamResponse:
    """Make a Bot from a template of the installed App the credential belongs to."""
    request_id = request_id_for(request)
    response = await _answer(request, request_id)
    response.headers[REQUEST_ID_HEADER] = request_id
    response.headers[VERSION_HEADER] = CREW_API_VERSION
    return response


__all__ = [
    "BODY_MAX",
    "ENTITLEMENT",
    "OPERATION",
    "PATH",
    "ROUTE_KEY",
    "SCOPE",
    "api_bot_create",
]
