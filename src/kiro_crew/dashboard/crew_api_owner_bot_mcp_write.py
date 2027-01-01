"""The Owner writes of one Bot's MCP servers: add, change and remove.

``POST /v1/crew/owner/bots/{slug}/mcp-servers`` and ``PATCH`` / ``DELETE`` on
``…/mcp-servers/{server}``. Each is turned into the operations the Bot's Capabilities page
sends and saved by the page's own save (``handlers.agent_capabilities.save_capabilities``),
so the same checks, the same file write and the same worker reload apply. A server is
a program this machine runs, so the machine owner alone may call (``_bot_twin``).

No answer, error, log or audit line holds an env or header value.
"""

from __future__ import annotations

import asyncio
import copy
import fnmatch
import functools
import json
import re
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.agent_capabilities import CapabilityError, _contains_mask
from kiro_crew.dashboard.crew_api_idempotency import run_once
from kiro_crew.dashboard.crew_api_owner_bot_config import _audit, _audit_soon
from kiro_crew.dashboard.crew_api_owner_bot_mcp import (
    _File,
    _found,
    _invalid_file,
    _kind,
    _Refused,
    _Target,
    _view,
    owner_route_of,
)
from kiro_crew.mate_approval_revocations import RevocationsUnreadable

CREATE_OPERATION: Final = "crew_api.owner_bots.mcp_servers.create"
UPDATE_OPERATION: Final = "crew_api.owner_bots.mcp_servers.update"
DELETE_OPERATION: Final = "crew_api.owner_bots.mcp_servers.delete"

#: The fields of a server's definition a request may send; ``autoApprove`` is apart,
#: because the file's approvals are their own rows.
_FIELDS: Final = frozenset(
    {"command", "args", "env", "url", "headers", "disabled", "disabledTools", "timeout"}
)
_MAPS: Final = ("env", "headers")
#: What the file keeps saying of a server that an app starts; the app says the rest.
_APP_SERVER_FIELDS: Final = frozenset({"disabled", "disabledTools"})
_NAME_MAX: Final = 128
#: ``${NAME}`` or ``${env:NAME}``, which the worker replaces when it starts.
_REFERENCE: Final = re.compile(r"\$\{[^{}]+\}")
#: What stands for a reference while the rest of a URL is judged.
_HELD: Final = "\0"


def _bad(message: str, param: str | None = None) -> _Refused:
    return _Refused(400, "invalid_request", message, param)


def _stale() -> _Refused:
    return _Refused(409, "stale_revision", "the Bot's file changed; read it again", "revision")


def _refusal(exc: CapabilityError | RevocationsUnreadable | OSError) -> _Refused:
    """The page's refusal in the contract's codes. Carries no value from the request."""
    # A disk can fail after the file is written, so this one does not say which it was.
    unfinished = _Refused(
        503,
        "capabilities_unavailable",
        "the save did not finish, and may have been made; read the Bot's servers again",
    )
    if isinstance(exc, OSError):
        return unfinished
    if isinstance(exc, RevocationsUnreadable):
        return _Refused(
            503,
            "capabilities_unavailable",
            "the record of approvals taken back (revoked-approvals.json) could not be read, "
            "so nothing was changed",
        )
    if exc.code in ("stale_revision", "entry_changed"):
        return _stale()
    if exc.status == 413:
        return _Refused(413, "payload_too_large", "the Bot's agent file would be too large")
    if exc.code == "invalid_spec":
        return _invalid_file(exc)
    if exc.status == 400:
        return _bad("the server definition is not valid")
    return unfinished


# ── the request ──────────────────────────────────────────────────────────────


async def _body(request: web.Request, allowed: frozenset[str]) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    body, refused = await read_bounded_json(request)
    if refused is not None and refused.status == 413:
        raise _Refused(413, "payload_too_large", "the body is too large")
    if refused is not None and refused.status == 415:
        raise _Refused(415, "unsupported_media_type", "the body must be sent as application/json")
    if body is None:
        raise _bad("the body must be a JSON object")
    if unknown := sorted(set(body) - allowed):
        raise _bad("this field cannot be sent here", unknown[0][:_NAME_MAX])
    if not isinstance(body.get("revision"), str) or not body["revision"]:
        raise _bad("revision is required", "revision")
    for field in sorted(_FIELDS & set(body)):
        _check_field(field, body[field])
    approved = body.get("autoApprove")
    if approved is not None and not (
        isinstance(approved, list)
        and all(isinstance(t, str) and t.strip() and "/" not in t for t in approved)
    ):
        raise _bad("autoApprove must be a list of tool names", "autoApprove")
    return body


def _check_field(field: str, value: Any) -> None:
    """Refuse a value of the wrong type, one no worker can start with or use, or a mask."""
    from kiro_crew.agent_state import capability_transport_fields_valid

    if value is None:
        return
    if field in _MAPS and isinstance(value, dict):
        value = {k: v for k, v in value.items() if v is not None}
    if not capability_transport_fields_valid({field: value}):
        raise _bad(f"{field} is not valid", field)
    if field == "command" and not value.strip():
        raise _bad("command must not be blank", field)
    if field == "url":
        _check_url(value.strip())
    # A worker on KAS does not start while one of these names is blank.
    if field == "disabledTools" and not all(tool.strip() for tool in value):
        raise _bad("disabledTools must not hold a blank tool name", field)
    if _contains_mask(value):
        raise _bad(f"{field} holds a mask in place of a value; send the value", field)


def _check_url(url: str) -> None:
    """Refuse a URL no worker can dial, judged by its parts that hold no ``${NAME}``."""
    if _HELD in url:
        raise _bad("url must not hold a control character", "url")
    held = _REFERENCE.sub(_HELD, url)
    literal = held.split(_HELD, 1)[0].lower()
    schemes = ("http://", "https://")
    # A reference can stand for the rest of the scheme (``http${S}://``), or for all of it.
    if not literal.startswith(schemes) and (
        _HELD not in held or not any(s.startswith(literal) for s in schemes)
    ):
        raise _bad("url must start with http:// or https://", "url")
    scheme, separator, rest = held.partition("://")
    if not separator or not re.fullmatch(f"[a-zA-Z{_HELD}]*", scheme):
        return  # the reference holds the host too
    user, at, place = re.split("[/?#]", rest, maxsplit=1)[0].rpartition("@")
    if _HELD in place:
        # What follows the last reference, and the brackets of an IPv6 host, is literal.
        place = "a" + place.rpartition(_HELD)[2].rpartition("]")[2]
    if not _dialable(f"//{user.replace(_HELD, 'a')}{at}{place}"):
        raise _bad("url must have a valid host and port", "url")


def _dialable(address: str) -> bool:
    try:
        parts = urlsplit(address)
        parts.port  # noqa: B018 -- raises on a port that is not one
    except ValueError:
        return False
    host = parts.hostname or ""
    return host != "" and not re.search(r"[\s<>^|]", host)


def _one_launch(entry: Mapping[str, Any]) -> None:
    if bool(entry.get("command")) == bool(entry.get("url")):
        raise _bad("a server needs a command or a url, and not both", "command")


# ── approvals ────────────────────────────────────────────────────────────────


def _approval(section: str, ref: str, *, on: bool) -> dict[str, Any]:
    op: dict[str, Any] = {"section": section, "id": ref, "action": "set" if on else "remove"}
    return {**op, "value": True} if on else op


def _allowed_refs(spec: Mapping[str, Any]) -> list[str]:
    allowed = spec.get("allowedTools")
    return [r for r in allowed if isinstance(r, str)] if isinstance(allowed, list) else []


def _is_of(ref: str, name: str) -> bool:
    """Whether *ref* names server *name* or one of its tools, and no other server."""
    return ref == f"@{name}" or ref.startswith(f"@{name}/")


def _approved(file: _File, name: str) -> set[str]:
    """What runs without asking on server *name*, by the Bot's file's two approval lists.

    A pattern (``*``, ``@tick*``) that covers the server is one of them.
    """
    if name not in file.servers:
        return set()
    entry = file.spec["mcpServers"][name]
    held = {
        ref
        for ref in _allowed_refs(file.spec)
        if _is_of(ref, name) or fnmatch.fnmatchcase(f"@{name}", ref.split("/", 1)[0])
    }
    return held | {f"@{name}/{tool}" for tool in entry.get("autoApprove") or []}


# ── the save ─────────────────────────────────────────────────────────────────


async def _save(
    request: web.Request,
    target: _Target,
    server: str,
    revision: str,
    operations: list[dict[str, Any]],
    action: str,
    *,
    record_first: bool = True,
) -> tuple[dict[str, Any], _File, int, bool]:
    """Save through the page's save.

    Answers its result, the file as this save left it, how many of the Bot's running
    workers still run on the file as it was, and whether every worker that ran then is
    known to have ended. *record_first*: a change that can start a
    program is recorded before it is made, and is not made when it cannot be recorded.
    """
    from kiro_crew.dashboard.crewmate_worker_running import (
        all_ended,
        running_workers,
        still_on_old_file,
    )
    from kiro_crew.dashboard.handlers.agent_capabilities import (
        capability_service,
        save_capabilities,
    )

    state = request.app["state"]
    named = {"bot": target.bot, "server": server}
    if record_first:
        try:
            await asyncio.to_thread(
                functools.partial(_audit, request, action, "requested", named, critical=True)
            )
        except (OSError, RuntimeError):
            # RuntimeError: the log cannot sign a row (a damaged key).
            raise _Refused(
                503, "audit_unavailable", "the change could not be recorded, so it was not made"
            ) from None
    # Read as the file is written too: a worker whose session goes before the save returns
    # has left the list by then, and its processes may not have ended.
    ran: list[Any] = []
    try:
        saved = await save_capabilities(
            request,
            capability_service(request),
            target.bot,
            {"revision": revision, "operations": operations, "preview_token": revision},
            audit={
                "caller": str(request.get("user") or "unknown"),
                "operation": action,
                "source": "crew_api",
                "resources": json.dumps(named),
            },
            before=lambda: ran.extend(running_workers(state, target.member_id).values()),
            read_back=target.open,
        )
    except (CapabilityError, RevocationsUnreadable, OSError) as exc:
        refused = _refusal(exc)
        await _audit_soon(request, action, "error", named, error=refused.code)
        raise refused from None
    held = running_workers(state, target.member_id)
    pending = await still_on_old_file(state, held, saved.reload)
    if saved.seen is None:
        raise _Refused(
            503,
            "capabilities_unavailable",
            "the change was saved, but the Bot's file could not be read back; read it again",
        )
    return saved.result, saved.seen, pending, all_ended([*ran, *held.values()])


def _written(
    name: str,
    file: _File,
    result: Mapping[str, Any],
    before: set[str],
    pending: int,
    asked: Any,
) -> dict[str, Any]:
    """The answer of an add or a change. *asked* is the request's ``autoApprove``."""
    view = _view(name, _found(file, name), file.revision, from_app=name in file.from_app)
    approved = _approved(file, name)
    view["newly_auto_approved"] = sorted(approved - before)
    # The save drops an approval the policy does not allow, an app's own tools included.
    view["withheld_approvals"] = sorted({f"@{name}/{tool}" for tool in asked or []} - approved)
    view["pending_workers"] = pending
    view["gateway_restart_required"] = bool(result.get("gateway_restart_required"))
    return view


# ── the three writes ─────────────────────────────────────────────────────────


def _is_name(value: Any) -> bool:
    """Whether ``@value`` in the file names this one server and a path here can too."""
    from kiro_crew.agent_sdk.agent_specs import engine_tool_tags

    return (
        isinstance(value, str)
        and 0 < len(value) <= _NAME_MAX
        and value.isprintable()
        and value == value.strip()
        # ``*?[]`` would match other servers' tools, and no path here can hold a brace.
        and not set(value) & set("/@*?[]{}")
        # A URL client drops the two dot names from a path, and ``@mcp`` is every server.
        and value not in {".", "..", *engine_tool_tags()}
    )


def _app_server_names() -> frozenset[str]:
    """The names an enabled app's servers go by. Blocking."""
    from kiro_crew import agent as agent_mod

    return frozenset(name for name, on in agent_mod._app_owned_mcp_keys().items() if on is True)


async def _create(request: web.Request, target: _Target) -> web.StreamResponse:
    body = await _body(request, _FIELDS | {"name", "revision", "autoApprove"})
    name = body.get("name")
    if not isinstance(name, str) or not _is_name(name):
        raise _bad(
            "name must be 1 to 128 characters without / @ * ? [ ] { }, and not '.', '..' or "
            "a word the engine keeps for itself, such as 'builtin' or 'mcp'",
            "name",
        )
    entry = {k: v for k, v in body.items() if k in _FIELDS and v is not None}
    for field in _MAPS:
        if field in entry:
            entry[field] = {k: v for k, v in entry[field].items() if v is not None}
    _one_launch(entry)

    async def _work() -> web.StreamResponse:
        file = await target.read()
        if body["revision"] != file.revision:
            raise _stale()
        # An app's server starts as the app says, so its name would not start *entry*.
        taken = file.names | file.shared_names | await asyncio.to_thread(_app_server_names)
        if name in taken:
            raise _Refused(409, "name_taken", "a server of that name is already there", "name")
        operations: list[dict[str, Any]] = [
            {"section": "mcpServers", "id": name, "action": "set", "value": entry},
            # A server the file never selects is not mounted, so adding one selects it.
            {"section": "tools", "id": f"@{name}", "action": "set", "value": True},
        ]
        operations += [
            _approval("autoApprove", f"@{name}/{tool}", on=True)
            for tool in dict.fromkeys(body.get("autoApprove") or [])
        ]
        result, saved, pending, _ended = await _save(
            request, target, name, body["revision"], operations, CREATE_OPERATION
        )
        view = _written(name, saved, result, set(), pending, body.get("autoApprove"))
        return web.json_response(view, status=201)

    return await run_once(request, body, _work)


def _merged(stored: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """*stored* with *patch* applied: an absent field stays, ``null`` removes it, and
    ``env`` and ``headers`` merge by name."""
    value = copy.deepcopy({k: v for k, v in stored.items() if k != "autoApprove"})
    for key, new in patch.items():
        if key in _MAPS and isinstance(new, dict):
            merged = {**(value.get(key) or {}), **new}
            value[key] = {k: v for k, v in merged.items() if v is not None}
        elif new is None:
            value.pop(key, None)
        else:
            value[key] = new
    if {"command", "url"} & set(patch):
        _one_launch(value)
        # A stored type of the other kind of launch line is not the new one's. A registry
        # entry has no launch line of its own, so its type stays.
        is_command = value.get("type") == "stdio"
        if _kind(stored) != "registry" and is_command == bool(value.get("url")):
            value.pop("type", None)
    return value


async def _update(request: web.Request, target: _Target) -> web.StreamResponse:
    name = request.match_info["server"]
    body = await _body(request, _FIELDS | {"revision", "autoApprove"})
    file = await target.read()
    # Before the lookup: a server another write removed is a stale read, not a wrong name.
    if body["revision"] != file.revision:
        raise _stale()
    _found(file, name)
    patch = {k: v for k, v in body.items() if k in _FIELDS}
    if name in file.from_app and (theirs := sorted(set(patch) - _APP_SERVER_FIELDS)):
        raise _bad("an app starts this server, so how it starts is set in the app", theirs[0])
    stored = file.spec["mcpServers"][name]
    operations: list[dict[str, Any]] = []
    if patch:
        value = _merged(stored, patch)
        operations.append({"section": "mcpServers", "id": name, "action": "set", "value": value})
    if "autoApprove" in body:
        # The list is the whole of what runs without asking, so an approval of this server
        # in the file's other list goes too. A pattern that covers other servers stays.
        held = {f"@{name}/{tool}" for tool in stored.get("autoApprove") or []}
        wanted = {f"@{name}/{tool}" for tool in body["autoApprove"] or []}
        other = {ref for ref in _allowed_refs(file.spec) if _is_of(ref, name)}
        operations += [_approval("autoApprove", r, on=False) for r in sorted(held - wanted)]
        operations += [_approval("allowedTools", r, on=False) for r in sorted(other - wanted)]
        operations += [_approval("autoApprove", r, on=True) for r in sorted(wanted - held)]
    before = _approved(file, name)
    result, saved, pending, _ended = await _save(
        request, target, name, body["revision"], operations, UPDATE_OPERATION
    )
    return web.json_response(
        _written(name, saved, result, before, pending, body.get("autoApprove"))
    )


async def _delete(request: web.Request, target: _Target) -> web.StreamResponse:
    from kiro_crew.dashboard.handlers.agent_capabilities import routed_entries

    name = request.match_info["server"]
    revision = request.query.get("revision", "")
    if not revision:
        raise _bad("revision is required", "revision")
    file = await target.read()
    if revision != file.revision:
        raise _stale()
    _found(file, name)
    shared = await asyncio.to_thread(routed_entries, {name: file.spec["mcpServers"][name]})
    # Not recorded first: a log that cannot be written must not keep a program running.
    _result, saved, pending, ended = await _save(
        request,
        target,
        name,
        revision,
        [{"section": "mcpServers", "id": name, "action": "remove"}],
        DELETE_OPERATION,
        record_first=False,
    )
    # A server the gateway shares runs in the gateway's own process, which ends it once
    # no session has used it for a while (``mcp_gateway.idle_timeout_secs``).
    stopped = ended and not pending and not shared
    answer = {
        "object": "crew.bot_mcp_server",
        "name": name,
        "deleted": True,
        "revision": saved.revision,
        "stopped": stopped,
        "pending_workers": pending,
    }
    if stopped:
        return web.json_response(answer)
    return web.json_response(answer, status=202)


#: Each route's builder, given the handler of the Capabilities page's route.
create_route = owner_route_of(_create, CREATE_OPERATION)
update_route = owner_route_of(_update, UPDATE_OPERATION)
delete_route = owner_route_of(_delete, DELETE_OPERATION, audit_required=False)
