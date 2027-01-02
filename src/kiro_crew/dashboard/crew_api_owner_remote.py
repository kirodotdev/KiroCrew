"""The owner's own credential for a program on another machine: grant kind ``owner_remote``.

The owner makes it on this machine (``POST /v1/crew/owner/grants``), and it is stored,
traded for a 5-minute token, paused and revoked as an entry grant is
(:mod:`kiro_crew.dashboard.local_authorization_entry`). Its token is honoured on the
entry port alone. It is the owner's, never an app's, but it is not the machine owner:
it reaches the routes of :data:`ROUTES` that its scopes name and nothing else.

:data:`ROUTES` is an allowlist, written out by hand. A route that is not in it, a route
added later included, is refused ``403 owner_only``. It is not read from
``crew_api_scopes.ROUTES``, whose scope names cover more than this credential may do.
Never add a route that makes or changes a grant or a token, runs a terminal, shows a
secret or changes a setting; ``test_crew_api_owner_remote.py`` pins the list.

Token auth (``crew_api_auth.judge_app_credential``) publishes the caller as
``owner-remote:<grant id>`` in both ``request["user"]`` and ``request["app"]``, so every
owner check refuses it unless that check asks :func:`admitted`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_scopes import Refusal, route_key

if TYPE_CHECKING:
    from kiro_crew.dashboard.deferred_approvals import YesHolds

#: What ``request["user"]``, ``request["app"]`` and the ``source`` of a Bot this
#: credential makes hold, followed by the grant id. The ``:`` keeps it from being an
#: installed App's name.
PREFIX: Final = "owner-remote:"
#: Where token auth keeps the verified credential of a request it let in.
REMOTE_KEY: Final = "crew_api_owner_remote"

_BOTS: Final = "/v1/crew/owner/bots"
_BOT: Final = _BOTS + "/{slug}"
_APPROVALS: Final = "/v1/crew/owner/approvals"

#: Scope -> the routes it opens, each ``(METHOD, canonical path)``.
ROUTES: Final[Mapping[str, frozenset[tuple[str, str]]]] = MappingProxyType(
    {
        "responses:write": frozenset(
            {
                ("POST", "/v1/responses"),
                ("GET", "/v1/responses/{response_id}"),
                ("GET", "/v1/responses/{response_id}/input_items"),
                ("POST", "/v1/responses/{response_id}/cancel"),
                ("GET", "/v1/models"),
            }
        ),
        "approvals:answer": frozenset(
            {
                ("GET", _APPROVALS),
                ("GET", _APPROVALS + "/{approval_id}"),
                ("POST", _APPROVALS + "/{approval_id}/decision"),
            }
        ),
        "bots:manage": frozenset({("GET", _BOT), ("PUT", _BOT), ("PATCH", _BOT), ("DELETE", _BOT)}),
        "owner:read": frozenset(
            {
                ("GET", _BOTS),
                ("GET", _BOT),
                ("GET", _BOT + "/goals"),
                ("GET", "/v1/crew/info"),
            }
        ),
        "bots:restart": frozenset({("POST", _BOT + "/restart"), ("GET", _BOT + "/health")}),
    }
)
SCOPES: Final = tuple(ROUTES)
LISTED: Final = frozenset(key for keys in ROUTES.values() for key in keys)
#: Scopes given only together with ``bots:manage``: they reach only the Bots the credential
#: made, and without it there are none.
NEEDS_MANAGE: Final = frozenset({"bots:restart"})

#: The Bot fields this credential may set. Every other field, one added later included,
#: is refused: a field may run a command, add a tool or name a folder.
BOT_FIELDS: Final = frozenset({"display_name", "description", "model", "approval_mode"})
#: The one approval mode it may give a Bot: every tool call that needs a yes asks for it.
BOT_APPROVAL_MODE: Final = "normal"


def refusal_for(key: tuple[str, str], scopes: Collection[str]) -> Refusal | None:
    """Why a credential holding *scopes* may not call the route *key*, or ``None``."""
    needed = [scope for scope, routes in ROUTES.items() if key in routes]
    if not needed:
        return Refusal(
            "owner_only", "this credential may not call this endpoint", "owner-remote-unlisted"
        )
    if not set(needed) & set(scopes):
        names = " or ".join(needed)
        return Refusal("insufficient_scope", f"needs the scope {names}", "insufficient_scope")
    return None


def admitted(request: web.Request) -> Any | None:
    """The verified ``owner_remote`` credential token auth let *request* in with, or ``None``.

    Asked again against the list, by the path pattern alone: an Owner route may hand its
    twin a clone of the request under another method. Anything but such a credential under
    the key admits nobody."""
    # Deferred: that module's package imports this one.
    from kiro_crew.dashboard import local_authorization as la

    credential = request.get(REMOTE_KEY)
    if not isinstance(credential, la.LocalCredential) or credential.kind != la.KIND_OWNER_REMOTE:
        return None
    pattern = route_key(request)[1]
    held = (key for scope in credential.scopes for key in ROUTES.get(scope, ()))
    return credential if any(pattern == path for _method, path in held) else None


def stopped(credential: Any, grants: Any) -> bool:
    """Whether *credential*'s grant has ended, or the owner paused, revoked or renewed it since
    this credential's token was made. Reads no file, so a check and the step it guards can
    run with no await between them: *grants* is the gateway's store, which the caller made
    in a thread before (``local_authorization.gateway_local_authorization`` reads files)."""
    ended = credential.expires_at <= grants._clock()
    return ended or grants.stopped_in_memory(credential.grant_id, credential.renewals)


def yes_holds(credential: Any, grants: Any) -> YesHolds:
    """What a yes *credential* gave holds on, asked when it is used later: the grant still
    works, unrenewed. By the record, which another process may have changed, then from
    memory (:func:`stopped`)."""
    from kiro_crew.dashboard.deferred_approvals import YesHolds

    def now() -> bool:
        return not stopped(credential, grants)

    return YesHolds(lambda: grants.works_now(credential.grant_id) and now(), now)


def turn_standing(credential: Any, grants: Any) -> Callable[[], bool] | None:
    """``None`` when a turn *credential* started may not run on now, else a check that
    answers from memory alone whether it still may. Raises what reading the record raises.

    A renewal ends the credential, not the turn, which runs to the grant's new end
    (``crew_api_responses._stop_when_expired``). So the grant is asked here, not the
    credential's own end and renewals, as :func:`stopped` asks them."""
    grant_id = credential.grant_id

    def now() -> bool:
        given = grants.given_in_memory(grant_id)
        ends = 0.0 if given is None else given[0]
        return ends > grants._clock() and not grants.stopped_in_memory(grant_id)

    return now if grants.active_now(grant_id) and now() else None


async def stopped_meanwhile(request: web.Request) -> bool:
    """Whether *request* came with such a credential and :func:`stopped` says it ended. Asked
    once the body is in: the caller decides how long that takes."""
    if (credential := admitted(request)) is None:
        return False
    from kiro_crew.dashboard import local_authorization as la

    return stopped(credential, await asyncio.to_thread(la.gateway_local_authorization))


def source_of(credential: Any) -> str:
    """The ``source`` a Bot *credential* makes is recorded with: how it is known later as
    the one that made it, as an installed App's Bots are known by the App's name."""
    return PREFIX + str(credential.grant_id)


def bot_fields_refusal(body: Mapping[str, Any], *, creating: bool) -> tuple[int, str, str] | None:
    """Why this credential may not send *body* for a Bot: ``(status, message, field)``."""
    if extra := sorted(set(body) - BOT_FIELDS):
        return 403, f"this credential may not set {extra[0]}", str(extra[0])
    if creating and "approval_mode" not in body:
        # Left out, the Bot would open in the effective default, which approves by itself.
        return 400, f"approval_mode is required and must be {BOT_APPROVAL_MODE}", "approval_mode"
    if "approval_mode" in body and body["approval_mode"] != BOT_APPROVAL_MODE:
        return 403, f"approval_mode must be {BOT_APPROVAL_MODE}", "approval_mode"
    return None
