"""The owner's side of local authorization: list the waiting grant requests, read one,
answer one, list the grants and revoke one.

Handlers for ``GET /v1/crew/owner/grant-requests``,
``GET /v1/crew/owner/grant-requests/{request_id}``,
``POST /v1/crew/owner/grant-requests/{request_id}/decision``,
``GET /v1/crew/owner/grants`` and ``DELETE /v1/crew/owner/grants/{grant_id}``. They are served only through
:func:`kiro_crew.dashboard.crew_api_owner.owner_route`, which supplies the Crew API
error shape and the ordinary owner gate. Every handler additionally requires the host
owner: a Shared Crew teammate may use the dashboard but cannot grant or revoke a local
credential, or read the machine's application requests.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Coroutine
from contextvars import copy_context
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.dashboard import crew_api_owner_remote
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_revoke_asked as revoke_asked
from kiro_crew.dashboard.crew_api_auth import request_limit
from kiro_crew.dashboard.crew_api_chat_names import SCOPE, TITLES_FIELD
from kiro_crew.dashboard.crew_api_memory_terms import SWITCH as MEMORY_GLOBAL_FIELD
from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
from kiro_crew.executors import crew_revoke_pool_off_loop

logger = logging.getLogger(__name__)


def _grant_request(view: dict[str, Any]) -> dict[str, Any]:
    """A stored request in the contract's ``GrantRequest`` shape."""
    return {
        "id": view["request_id"],
        "object": "grant_request",
        "namespace": view["namespace"],
        "status": view["status"],
        "client_id": view["client_id"],
        "client_name": view["client_name"],
        # A program on this machine reported the name and id; nothing verified them.
        "verified": False,
        "redirect_uri": view["redirect_uri"],
        "user_code": view["user_code"],
        "requested_scopes": view["requested_scopes"],
        "requested_bots": view["requested_bots"],
        "requested_entitlements": view["requested_entitlements"],
        # The folders the app asks its conversations may work in; none are given by default.
        "requested_workspace_roots": view["requested_workspace_roots"],
        # What a requested scope means, for the scopes the owner must be told about.
        "scope_notices": view["scope_notices"],
        "created_at": view["created_at"],
        "expires_at": view["expires_at"],
        "decided_at": view["decided_at"],
        "decided_by": view["decided_by"],
        "grant_id": view["grant_id"],
        # Present only on an approved request: what the owner gave, which may be fewer.
        **({"granted_scopes": view["granted_scopes"]} if "granted_scopes" in view else {}),
        # Present only on an approved request: the Bots the owner gave, which may be none.
        **({"granted_bots": view["granted_bots"]} if "granted_bots" in view else {}),
        # Present only on an approved request: the entitlements the owner gave.
        **(
            {"granted_entitlements": view["granted_entitlements"]}
            if "granted_entitlements" in view
            else {}
        ),
        # Present only on an approved request: the work folders the owner gave.
        **(
            {"granted_workspace_roots": view["granted_workspace_roots"]}
            if "granted_workspace_roots" in view
            else {}
        ),
        # Present only on an approved request: the memory setting given with bots:chat,
        # null when that scope was not given.
        **({"granted_memory": view["granted_memory"]} if "granted_memory" in view else {}),
        # Present only on an approved request: whether chat rows carry titles, null when
        # the chat list scope was not given.
        **(
            {f"granted_{TITLES_FIELD}": view["granted_chat_titles"]}
            if "granted_chat_titles" in view
            else {}
        ),
        # Present only on an approved request: whether the Global memory switch is on.
        **(
            {f"granted_{MEMORY_GLOBAL_FIELD}": view["granted_memory_global"]}
            if "granted_memory_global" in view
            else {}
        ),
    }


async def _existing_bots() -> dict[str, str | None]:
    """The Bots this Kiro Crew has and which Bot each is (its member id), from a
    confirmed config read, without a fallback roster."""
    config = await asyncio.to_thread(KiroCrewConfig.load)
    if config.degraded_sections & {DEGRADED_WHOLE_CONFIG, "agents"}:
        raise ValueError("the Bot roster is degraded")
    return la.bot_identities(config)


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


# shortcut: a decision must fit in 4 KiB, so the owner may need a shorter Bot list;
# raise this limit when decisions need to carry every requested Bot at once.
_BODY_MAX = 4 * 1024

_UNAVAILABLE = (503, "instance_unavailable", "local authorization is unavailable")
_REVOKE_NOT_STORED = (
    503,
    "instance_unavailable",
    "the revoke is not confirmed as stored: the app is refused until this gateway restarts, "
    "so revoke it again",
)


async def _json_body(request: web.Request) -> tuple[Any, web.Response | None]:
    """The body as JSON, capped on the bytes received, so a chunked body is read too.
    ``(None, None)`` for one that is not JSON: the caller's shape check refuses it."""
    # Deferred: the handlers package imports this module's routes.
    from kiro_crew.dashboard.handlers._shared import read_capped_body

    raw = await read_capped_body(request, _BODY_MAX)
    if raw is None:
        return None, _error(400, "invalid_request", "the body is too large")
    try:
        return json.loads(raw), None
    except (ValueError, RecursionError):  # RecursionError: JSON nested too deep
        return None, None


#: The contract's ``GrantStatus`` values and its ``Limit`` parameter.
_GRANT_STATUSES = ("active", "throttled", "paused", "revoked")
_LIMIT_DEFAULT = 20
_LIMIT_MAX = 100


async def _host_owner_refusal(request: web.Request, operation: str) -> web.Response | None:
    if is_host_owner_dashboard_request(request) or crew_api_owner_remote.admitted(request):
        return None
    caller = str(request.get("user") or "unknown")

    def audit() -> None:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="non_owner_block",
        )

    try:
        await asyncio.to_thread(audit)
    except Exception:
        logger.warning("Local consent host-owner denial audit failed")
    return _error(403, "owner_only", "host owner authorization required")


async def _with_samples(app: web.Application, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* with ``sample_titles`` on each pending request that asks for the chat list
    scope: what the owner gives the app, shown before they give it."""
    wanted = [r for r in rows if r["status"] == "pending" and SCOPE in r["requested_scopes"]]
    if wanted:
        # Imported here: the chat list imports this module's owner check.
        from kiro_crew.dashboard.crew_api_chats import sample_titles

        samples = await sample_titles(app)
        for row in wanted:
            row["sample_titles"] = list(samples)
    return rows


async def list_grant_requests(request: web.Request) -> web.Response:
    """The requests waiting for the host owner's consent, oldest first."""
    if (denied := await _host_owner_refusal(request, "crew_api.grant_requests.list")) is not None:
        return denied
    try:
        waiting = await asyncio.to_thread(lambda: la.gateway_local_authorization().pending())
    except (OSError, ValueError, KeyError, TypeError):
        return _error(*_UNAVAILABLE)
    data = sorted((_grant_request(v) for v in waiting), key=lambda r: r["created_at"])
    data = await _with_samples(request.app, data)
    return web.json_response(
        {
            "object": "list",
            "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": False,
        }
    )


async def get_grant_request(request: web.Request) -> web.Response:
    """One request, answered or not, for as long as the record keeps it."""
    if (denied := await _host_owner_refusal(request, "crew_api.grant_requests.get")) is not None:
        return denied
    request_id = request.match_info["request_id"]
    try:
        view = await asyncio.to_thread(lambda: la.gateway_local_authorization().request(request_id))
    except la.UnknownRequest:
        return _error(404, "not_found", "no such grant request, or it has expired")
    except (OSError, ValueError, KeyError, TypeError):
        return _error(*_UNAVAILABLE)
    (row,) = await _with_samples(request.app, [_grant_request(view)])
    return web.json_response(row)


def _grant(view: dict[str, Any]) -> dict[str, Any]:
    """A stored grant in the contract's ``Grant`` shape, with what this store keeps."""
    return {
        "id": view["grant_id"],
        "object": "grant",
        # ``local`` (local authorization) or ``installed`` (an App the owner turned on),
        # both made by this gateway.
        "kind": view["kind"],
        "namespace": view["namespace"],
        "client_id": view["client_id"],
        # As the app reported them, or for an installed App its name and its manifest's;
        # nothing verified a local grant's name or id.
        "app": {"name": view["client_name"], "icon_url": None},
        "scopes": view["scopes"],
        "entitlements": view["entitlements"],
        "bots": view["bots"],
        # The folders the owner gave a local grant's conversations to work in.
        "workspace_roots": view["workspace_roots"],
        # The memory setting of its conversations with a Bot; null without bots:chat.
        "memory": view["memory"],
        # Whether its chat rows carry titles; null without the chat list scope.
        TITLES_FIELD: view["chat_titles"],
        # The Global memory switch, which recall needs with memory:read; off by default.
        # A view without the key (an older record's) reads as off.
        MEMORY_GLOBAL_FIELD: view.get("memory_global") is True,
        "status": view["status"],
        # Who paused it and when, null unless it is paused.
        "pause": view["pause"],
        # Its requests a minute: REQUESTS_PER_MINUTE, or fewer when the owner lowered it.
        # A view without the key reads as never lowered.
        la.RATE_LIMIT: request_limit(view.get(la.RATE_LIMIT)),
        "created_at": view["created_at"],
        "expires_at": view["expires_at"],
    }


async def list_grants(request: web.Request) -> web.Response:
    """The grants that work now, oldest first. A revoked grant is not listed; without
    ``status`` the active and the paused ones are, and so is an expired ``owner_remote``
    one, which the owner can still renew."""
    if (denied := await _host_owner_refusal(request, "crew_api.grants.list")) is not None:
        return denied
    query = request.query
    wanted = query.get("status")
    raw_limit = query.get("limit", str(_LIMIT_DEFAULT))
    if wanted is not None and wanted not in _GRANT_STATUSES:
        return _error(400, "invalid_request", "status must be active, throttled, paused or revoked")
    if len(raw_limit) > len(str(_LIMIT_MAX)) or not (
        raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= _LIMIT_MAX
    ):
        return _error(400, "invalid_request", f"limit must be 1 to {_LIMIT_MAX}")
    try:
        views = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().grants(renewable=wanted is None)
        )
    except (OSError, ValueError, KeyError, TypeError):
        return _error(*_UNAVAILABLE)
    # A local grant is active, paused or gone: throttled and revoked match nothing.
    rows = [_grant(v) for v in views if wanted is None or v["status"] == wanted]
    if "after" in query:
        ids = [r["id"] for r in rows]
        if query["after"] not in ids:
            return _error(400, "invalid_request", "after names no grant in this list")
        rows = rows[ids.index(query["after"]) + 1 :]
    limit = int(raw_limit)
    data = rows[:limit]
    return web.json_response(
        {
            "object": "list",
            "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": len(rows) > limit,
        }
    )


def _revoke_ended(work: asyncio.Future[bool]) -> None:
    if not work.cancelled() and (exc := work.exception()) is not None:
        logger.warning("a local grant's revoke was not stored: %s", type(exc).__name__)


#: How long the revoke's answer waits for the grant's turns to stop and its schedules to go.
#: A chosen number, not a measured one: with ``la.RECORD_LOCK_SECS`` before it, the answer
#: still comes within the 20 s that ``kirocrew grants revoke`` waits.
STOP_WAIT_SECS = 8.0
#: What an answer stopped waiting for, held until it ends: the event loop keeps no reference.
_STILL_STOPPING: set[asyncio.Task[None]] = set()


def _keep(task: asyncio.Task[None]) -> None:
    _STILL_STOPPING.add(task)
    task.add_done_callback(_STILL_STOPPING.discard)


async def _waited(stopping: Coroutine[Any, Any, None]) -> None:
    """Run *stopping*, which raises nothing, and wait for it at most :data:`STOP_WAIT_SECS`:
    it needs threads that a disk that hangs may have taken. It goes on after that."""
    task = asyncio.create_task(stopping)
    _keep(task)
    await asyncio.wait({task}, timeout=STOP_WAIT_SECS)


async def _stop_turns_of(request: web.Request, grant_id: str) -> None:
    """Stop the turns of grant *grant_id*, which is refused whatever happens here, so a stop
    that raises is logged."""
    from kiro_crew.dashboard.crew_api_response_cancel import end_grant_turns

    try:
        await end_grant_turns(request, grant_id)
    except Exception:  # noqa: BLE001 - the grant is refused already
        logger.warning("could not stop the turns of a revoked local grant", exc_info=True)


async def _delete_schedules_of(request: web.Request, grant_id: str) -> None:
    """Delete the schedules of the revoked grant *grant_id*. One left behind runs nothing,
    because each run judges the grant, so a step that raises is logged."""
    from kiro_crew.dashboard.crew_api_schedules import remove_grant_schedules

    try:
        await remove_grant_schedules(request.app.get("state"), grant_id)
    except Exception:  # noqa: BLE001 - the revoke itself has been written and audited
        logger.warning("could not delete the schedules of a revoked local grant", exc_info=True)


async def _end_work_of(request: web.Request, grant_id: str) -> None:
    """Settle the chats of the revoked grant *grant_id* and stop its turns
    (``crew_api_response_cancel.end_grant_turns``), then delete its schedules."""
    await _stop_turns_of(request, grant_id)
    await _delete_schedules_of(request, grant_id)


async def _stored_later(request: web.Request, grant_id: str, work: asyncio.Future[bool]) -> None:
    """Delete the grant's schedules once *work*, its revoke, is stored after the answer."""
    try:
        revoked = await asyncio.shield(work)
    except Exception:  # noqa: BLE001 - logged by _revoke_ended; the owner asks again
        return
    if revoked:
        await _delete_schedules_of(request, grant_id)


async def revoke_grant(request: web.Request) -> web.Response:
    """Revoke one grant and every token under it. A second call answers the same.

    The grant is refused from the start of the call. When its record cannot be written, or
    not within :data:`la.RECORD_LOCK_SECS`, its turns are stopped and the answer is 503: the
    revoke is not known to be stored, so the owner asks again. One stored after that answer
    still deletes the grant's schedules. It runs on threads of its own, so it starts at once
    when a disk that hangs has taken all the shared ones."""
    if (denied := await _host_owner_refusal(request, "crew_api.grants.revoke")) is not None:
        return denied
    grant_id = request.match_info["grant_id"]
    # Token auth set this subject; _host_owner_refusal proved it is the host owner's.
    subject = str(request["user"])

    # Here and not only in the thread: revokes that wait for the record can hold them all.
    attempt = revoke_asked.ask(grant_id)
    # Refused from here, so no drain may start what its chats hold while the record is
    # written; ``end_grant_turns`` settles them again with the stop.
    from kiro_crew.dashboard.crew_api_app_chats import settle_revoked

    settle_revoked(request.app.get("state"), grant_id)

    def revoke() -> bool:
        try:
            store = la.gateway_local_authorization()
            revoked = store.revoke_grant(grant_id, caller=subject, attempt=attempt)
        except BaseException:
            # The store settles it itself, unless the store was not found.
            attempt.failed()
            raise
        attempt.over()
        return revoked

    loop = asyncio.get_running_loop()
    until = loop.time() + la.RECORD_LOCK_SECS
    work: asyncio.Future[bool] | None = None
    try:
        pool = await asyncio.wait_for(crew_revoke_pool_off_loop(), la.RECORD_LOCK_SECS)
        work = loop.run_in_executor(pool, copy_context().run, revoke)
        # A write that hangs goes on in its thread: a failure it ends with is only logged.
        work.add_done_callback(_revoke_ended)
        revoked = await asyncio.wait_for(asyncio.shield(work), max(0.0, until - loop.time()))
    except Exception:
        # No thread could be started, the record cannot be read or written, or the audit
        # row failed.
        if work is None:
            attempt.failed()
        else:
            _keep(asyncio.create_task(_stored_later(request, grant_id, work)))
        await _waited(_stop_turns_of(request, grant_id))
        return _error(*_REVOKE_NOT_STORED)
    if not revoked:
        return _error(404, "not_found", "no such grant, or it has expired")
    await _waited(_end_work_of(request, grant_id))
    return web.json_response({"id": grant_id, "object": "grant", "deleted": True})


async def decide_grant_request(request: web.Request) -> web.Response:
    """Approve or deny one request. An approval may narrow the scopes, never widen them."""
    if (denied := await _host_owner_refusal(request, "crew_api.grant_requests.decide")) is not None:
        return denied
    body, too_large = await _json_body(request)
    if too_large is not None:
        return too_large
    if not isinstance(body, dict) or body.get("decision") not in ("approve", "deny"):
        return _error(400, "invalid_request", "decision must be approve or deny")
    scopes = body.get("scopes")
    if scopes is not None and not (
        isinstance(scopes, list) and all(isinstance(s, str) for s in scopes)
    ):
        return _error(400, "invalid_request", "scopes must be a list of strings")
    approve = body["decision"] == "approve"
    # The memory setting of a grant that holds bots:chat. Left out, it is read.
    memory = body.get("memory") if approve else None
    if approve and "memory" in body and memory not in la.MEMORY_SETTINGS:
        return _error(400, "invalid_request", "memory must be read, read_write or none")
    # Whether a chat list grant's rows carry titles. Left out, they do.
    chat_titles = body.get(TITLES_FIELD) if approve else None
    # Sent, it must be a boolean: a null that read as "left out" would turn titles on.
    if approve and TITLES_FIELD in body and not isinstance(chat_titles, bool):
        return _error(400, "invalid_request", f"{TITLES_FIELD} must be true or false")
    # The Global memory switch. Left out, it is off; sent, it must be a boolean.
    memory_global = body.get(MEMORY_GLOBAL_FIELD, False) if approve else False
    if approve and not isinstance(memory_global, bool):
        return _error(400, "invalid_request", f"{MEMORY_GLOBAL_FIELD} must be true or false")
    # Left out, an approval gives no entitlement: one is never given by default.
    entitlements = body.get("entitlements", []) if approve else None
    if approve and not (
        isinstance(entitlements, list) and all(isinstance(e, str) for e in entitlements)
    ):
        return _error(400, "invalid_request", "entitlements must be a list of strings")
    # Left out, an approval gives no work folder: one is never given by default.
    roots = body.get("workspace_roots", []) if approve else None
    if approve and not (isinstance(roots, list) and all(isinstance(r, str) for r in roots)):
        return _error(400, "invalid_request", "workspace_roots must be a list of strings")
    request_id = request.match_info["request_id"]
    try:
        pending = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().request_for_decision(request_id)
        )
    except la.UnknownRequest:
        return _error(404, "not_found", "no such grant request, or it has expired")
    except la.RequestAlreadyAnswered:
        return _error(409, "grant_request_already_resolved", "this request was already answered")
    except Exception:
        return _error(*_UNAVAILABLE)
    # Left out, an approval gives no Bot: a Bot is never given by default.
    bots = body.get("bots", []) if approve else None
    if approve:
        if not (isinstance(bots, list) and all(isinstance(b, str) for b in bots)):
            return _error(400, "invalid_request", "bots must be a list of strings")
        try:
            la.validate_bots(bots)
        except la.AuthError as exc:
            return _error(400, exc.error, exc.description)
        if not set(bots) <= set(pending["requested_bots"]):
            return _error(400, "invalid_request", "bots must be a subset of the requested bots")
    if bots:
        # A Bot is given only while this Kiro Crew has it. A roster that cannot be
        # read gives none.
        try:
            existing = await _existing_bots()
        except Exception:
            return _error(*_UNAVAILABLE)
        if not set(bots) <= set(existing):
            return _error(400, "invalid_request", "bots names a Bot this Kiro Crew does not have")
        # Kept with the grant: which Bot each name is now, from that same read.
        identities: dict[str, str | None] | None = existing
    else:
        identities = None
    # Token auth set this subject; _host_owner_refusal proved it is the host owner's.
    subject = str(request["user"])
    try:
        # The store is built in the worker thread too: its path lookup can touch disk.
        view = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().decide(
                request_id,
                approve,
                scopes if approve else None,
                bots=bots,
                identities=identities,
                memory=memory,
                chat_titles=chat_titles,
                entitlements=entitlements,
                memory_global=memory_global,
                workspace_roots=roots,
                caller=subject,
            )
        )
    except la.UnknownRequest:
        return _error(404, "not_found", "no such grant request, or it has expired")
    except la.RequestAlreadyAnswered:
        return _error(409, "grant_request_already_resolved", "this request was already answered")
    except la.ScopesNotRequested:
        return _error(400, "invalid_scope", "scopes must be a subset of the requested scopes")
    except la.EntitlementsNotRequested:
        return _error(
            422,
            "entitlement_not_requested",
            "entitlements must be a subset of the requested entitlements, each once",
        )
    except la.ScopeNeedsEntitlement as exc:
        return _error(400, "invalid_scope", str(exc))
    except la.MemoryGlobalNotGiven as exc:
        return _error(400, "invalid_request", str(exc))
    except la.BotsNotRequested:
        return _error(400, "invalid_request", "bots must be a subset of the requested bots")
    except la.RootsNotRequested:
        return _error(
            400,
            "invalid_request",
            "workspace_roots must be a subset of the requested folders, each once",
        )
    except la.roots_terms.RootRefused as exc:
        return _error(403 if exc.code == "mount_forbidden" else 400, exc.code, str(exc))
    except la.MemorySettingUnknown:
        return _error(400, "invalid_request", "memory must be read, read_write or none")
    except Exception:
        # The record cannot be read or written, or the audit row failed.
        return _error(*_UNAVAILABLE)
    return web.json_response(_grant_request(view))
