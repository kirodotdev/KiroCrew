"""Per-tool grants: the ``/api/security/tool-grants`` routes behind the MCP tool list.

Customize -> MCP Servers shows an "Always allow" toggle beside each
tool. It reads, adds and removes the exact ``@server/tool`` entries of
``hooks.auto_approve_tool_identities`` -- the same grants an approval card's "Always allow
this tool" writes (``dashboard.always_allow_tool``). A change is applied by the
config watcher before the response, so the next call of that tool is answered
under it with no restart.

A server's tools can also run without asking because the default agent grants them (a
server added on the page does) or an operator pattern names them. GET says which, and
``/remove`` takes the page's own grant away too (``dashboard.agent_spec_grants``), so Ask
means the tool asks. ``/later`` saves whether a tool the server gains later asks first.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.dashboard import agent_spec_grants, always_allow_tool

logger = logging.getLogger(__name__)

#: How many tools a refusal names before it says there are more.
_TOOLS_NAMED = 10


def _list_refusal(server: str) -> str:
    """Overlay ownership blocks removal even when another rule blocks additions."""
    from kiro_crew.config.loader import overlay_pins

    if overlay_pins("hooks", always_allow_tool.GRANT_KEY):
        return always_allow_tool.REFUSAL_SET_ELSEWHERE
    return always_allow_tool.server_refusal(server)


def _snapshot(server: str, tool: str = "") -> dict:
    """The grants in force and, for a named *server*, what else decides its tools.

    ``refusal`` is why its tools cannot be granted, ``agentAllows`` the tools a new chat
    runs without asking for another reason than those grants (``*`` is every tool),
    ``askLocked`` the ones of them that cannot be set to Ask, ``askLockedBy`` the files or
    settings to change for that, and ``askRefusal`` a code when that is all of them.
    ``askLater`` is whether a tool the server gains later asks first, ``None`` where the page
    does not decide it, ``laterAllowedBy`` the patterns outside the page that approve one
    all the same while it is on, ``laterAllowedIn`` the files or settings that hold them,
    ``laterAllowedBut`` what holds some of a pattern's tools back, by pattern, and
    ``choicesUnreadable`` whether its saved tool lists are damaged.
    """
    out: dict = {"grants": [{"ref": ref} for ref in always_allow_tool.list_grants()]}
    if server:
        out["server"] = server
        out["refusal"] = _list_refusal(server)
        held = agent_spec_grants.unasked(server, tool=tool)
        out["agentAllows"] = held.tools
        out["askLocked"] = held.locked
        out["askLockedBy"] = held.locked_by
        locked = bool(held.tools) and held.locked == held.tools
        out["askRefusal"] = agent_spec_grants.ASK_REFUSAL_ALLOWED_ELSEWHERE if locked else ""
        out["askLater"], out["choicesUnreadable"] = agent_spec_grants.later_tools(server)
        by, where, but = (
            agent_spec_grants.later_exceptions(server) if out["askLater"] else ([], [], {})
        )
        out["laterAllowedBy"], out["laterAllowedIn"], out["laterAllowedBut"] = by, where, but
    return out


def _spec_unreadable() -> web.Response:
    logger.warning("the default agent's spec could not be read", exc_info=True)
    return web.json_response(
        {"error": "the agent spec could not be read", "code": "agent_spec_unreadable"}, status=500
    )


async def _grants_response(server: str = "", tool: str = "") -> web.Response:
    try:
        return web.json_response(await asyncio.to_thread(_snapshot, server, tool))
    except OSError:
        return _spec_unreadable()


async def api_tool_grants_list(request: web.Request) -> web.Response:
    """GET /api/security/tool-grants[?server=<name>] -- the per-tool grants (read).

    With ``server``, also the answers :func:`_snapshot` names.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "tool_grants.list")
    if denied is not None:
        return denied
    server = request.query.get("server", "")
    if server and not always_allow_tool.tool_ref(server, "x"):
        return web.json_response({"error": "invalid server", "code": "invalid_server"}, status=400)
    return await _grants_response(server)


async def _ref_from_body(request: web.Request, op: str) -> str | web.Response:
    try:
        body = await request.json()
    except Exception:
        body = None
    ref = body.get("ref") if isinstance(body, dict) else None
    if not isinstance(ref, str) or not always_allow_tool.is_tool_grant(ref):
        return always_allow_tool.refuse(
            request, op, "invalid_ref", "ref must be one @server/tool grant", 400
        )
    return ref


async def api_tool_grant_add(request: web.Request) -> web.Response:
    """POST /api/security/tool-grants -- body ``{"ref": "@server/tool"}``. Idempotent.

    The owner's and an admitted Shared Crew teammate's (no owner-only row covers
    it; the write rechecks a teammate under the config lock). Refused, with the same codes the toggle
    shows, for a Kiro Crew, app or Connection server, a tool a ``confirm_tools``
    pattern covers, and while ``config.local.json`` sets the list.
    """
    op = "security.tool_grants.add"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    ref = await _ref_from_body(request, op)
    if isinstance(ref, web.Response):
        return ref
    refusal = await asyncio.to_thread(always_allow_tool.refusal_for, ref)
    if refusal:
        return always_allow_tool.refuse(
            request, op, refusal, "this tool cannot be always allowed", 409, ref=ref
        )
    server = ref[1:].partition("/")[0]
    # No session asks here: bind the launches a session of the configured
    # default template would see for the server (its spec and the user's
    # mcp.json files), the agent the gate reads when a call names none.
    try:
        launches = await asyncio.to_thread(
            always_allow_tool.grant_launches, server, resolved_agent=""
        )
    except always_allow_tool.GrantRefused as exc:
        return always_allow_tool.refuse(request, op, exc.code, str(exc), 409, ref=ref)
    refused = await always_allow_tool.save_grant(
        request, ref, add=True, operation=op, launches=launches
    )
    if refused is not None:
        return refused
    return await _grants_response(server)


async def api_tool_grant_remove(request: web.Request) -> web.Response:
    """POST /api/security/tool-grants/remove -- body ``{"ref": "@server/tool"}``. Idempotent.

    The owner's and an admitted Shared Crew teammate's, as the add is. The exact
    ``@server/tool`` entry of the grant list is removed, and before it what the default
    agent's spec grants the tool (``agent_spec_grants.ask_first``), so a spec that cannot be
    changed leaves both as they were. ``hooks.auto_approve_tools`` and wider patterns an
    operator wrote there are not this control's to touch. Refused with 409
    ``set_elsewhere`` while ``config.local.json`` owns the effective list, ``no_tool_list``
    when a wider grant cannot be split, and ``allowed_elsewhere`` when the tool would run
    unasked all the same. An entry of the grant list goes even then, and also when the
    spec cannot be read, which is answered with 500 ``agent_spec_unreadable``.
    """
    op = "security.tool_grants.remove"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    ref = await _ref_from_body(request, op)
    if isinstance(ref, web.Response):
        return ref
    server, _, tool = ref[1:].partition("/")
    grants = await asyncio.to_thread(always_allow_tool.list_grants)
    listed = any(grant.lower() == ref.lower() for grant in grants)
    try:
        held = await asyncio.to_thread(agent_spec_grants.unasked, server, stored=True, tool=tool)
    except OSError:
        if not listed:
            return _spec_unreadable()
        held = None
    by_agent = held is not None and held.covers(tool)
    locked = held is not None and held.locks(tool)
    elsewhere = always_allow_tool.REFUSAL_SET_ELSEWHERE
    if (listed or not by_agent) and await asyncio.to_thread(_list_refusal, server) == elsewhere:
        return always_allow_tool.refuse(
            request, op, elsewhere, "this tool grant is controlled elsewhere", 409, ref=ref
        )
    if locked and not listed:
        return always_allow_tool.refuse(
            request,
            op,
            agent_spec_grants.ASK_REFUSAL_ALLOWED_ELSEWHERE,
            "another setting allows this tool",
            409,
            ref=ref,
        )
    if by_agent and not locked:
        refused = await _ask_first(request, op, ref)
        if refused is not None:
            return refused
    if listed or not by_agent:
        refused = await always_allow_tool.save_grant(request, ref, add=False, operation=op)
        if refused is not None:
            return refused
    return _spec_unreadable() if held is None else await _grants_response(server, tool)


async def api_tool_grants_later(request: web.Request) -> web.Response:
    """POST /api/security/tool-grants/later -- body ``{"server": "<name>", "ask": bool}``.

    Whether a tool the server gains later asks first. Idempotent; the tools it has now keep
    running or asking as they do. The owner's and an admitted Shared Crew teammate's, as
    Ask is. Refused with 409 ``allowed_elsewhere`` where the page does not decide it (a server
    it did not add, one that is off, another setting that allows every tool),
    ``no_tool_list`` when no check has listed the tools, ``no_tools_now`` when the last one
    found none (but the switch goes on where none was ever listed), ``new_chat_first`` while
    the agent spec was built without the tools' names, and ``tool_name_not_kept``, with the
    names as ``tools``, when a tool that runs unasked now could not stay that way.
    """
    op = "security.tool_grants.later"
    from kiro_crew.dashboard.deny_override import teammate_access_ended, teammate_still_acting
    from kiro_crew.dashboard.handlers import mcp as _mcp
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = None
    server = body.get("server") if isinstance(body, dict) else None
    ask = body.get("ask") if isinstance(body, dict) else None
    if not isinstance(server, str) or not always_allow_tool.tool_ref(server, "x"):
        return always_allow_tool.refuse(request, op, "invalid_server", "invalid server", 400)
    if not isinstance(ask, bool):
        return always_allow_tool.refuse(
            request, op, "invalid_ask", "ask must be a boolean", 400, ref=server
        )
    not_owned = await asyncio.to_thread(_mcp._agent_home_not_owned, server)
    if not_owned is not None:
        return not_owned
    elsewhere = agent_spec_grants.ASK_REFUSAL_ALLOWED_ELSEWHERE
    try:
        later, _ = await asyncio.to_thread(agent_spec_grants.later_tools, server)
    except OSError:
        return _spec_unreadable()
    if later is None:
        return always_allow_tool.refuse(
            request, op, elsewhere, "another setting decides this", 409, ref=server
        )
    try:
        async with _mcp._get_mcp_lock():
            await _mcp._offload_config_write(
                agent_spec_grants.set_later, server, ask, lambda: teammate_still_acting(request)
            )
        holds = await asyncio.to_thread(agent_spec_grants.later_holds, server, ask)
    except always_allow_tool.AccessEnded:
        return teammate_access_ended()
    except agent_spec_grants.NotOffered:
        return always_allow_tool.refuse(
            request, op, elsewhere, "the server is off or not the page's own", 409, ref=server
        )
    except agent_spec_grants.NameNotKept as exc:
        shown = ", ".join(
            [*exc.tools[:_TOOLS_NAMED], *(["..."] if exc.tools[_TOOLS_NAMED:] else [])]
        )
        return always_allow_tool.refuse(
            request,
            op,
            "tool_name_not_kept",
            "the names of some always allowed tools cannot be kept",
            409,
            ref=server,
            tools=shown,
        )
    except agent_spec_grants.NoToolsNow:
        return always_allow_tool.refuse(
            request, op, "no_tools_now", "the server lists no tools now", 409, ref=server
        )
    except agent_spec_grants.SpecBehind:
        # Not rebuilt here: a refused request gives no tool a grant. A chat's start does it.
        return always_allow_tool.refuse(
            request, op, "new_chat_first", "the agent spec has no tool list yet", 409, ref=server
        )
    except agent_spec_grants.NoToolList:
        return always_allow_tool.refuse(
            request,
            op,
            agent_spec_grants.ASK_REFUSAL_NO_TOOL_LIST,
            "no check has listed this server's tools yet",
            409,
            ref=server,
        )
    except (OSError, ValueError):
        logger.warning("could not save the tool choices of %s", server, exc_info=True)
        holds = False
    # Told either way: a write that stopped half way may still have changed the spec.
    _mcp._mark_live_sessions(request)
    if not holds:
        return always_allow_tool.refuse(
            request, op, "write_failed", "the choice could not be saved", 500, ref=server
        )
    always_allow_tool.audit(request, op, "success", resources=f"{server} ask={ask}")
    return await _grants_response(server)


async def _ask_first(request: web.Request, op: str, ref: str) -> web.Response | None:
    """Take the default agent's own grant of *ref* away; ``None``, or the refusal."""
    from kiro_crew.dashboard.deny_override import teammate_access_ended, teammate_still_acting
    from kiro_crew.dashboard.handlers import mcp as _mcp

    server, _, tool = ref[1:].partition("/")
    not_owned = await asyncio.to_thread(_mcp._agent_home_not_owned, server)
    if not_owned is not None:
        return not_owned
    try:
        async with _mcp._get_mcp_lock():
            await _mcp._offload_config_write(
                agent_spec_grants.ask_first, server, tool, lambda: teammate_still_acting(request)
            )
        asks = await asyncio.to_thread(agent_spec_grants.now_asks, server, tool)
    except always_allow_tool.AccessEnded:
        return teammate_access_ended()
    except agent_spec_grants.NoToolList:
        return always_allow_tool.refuse(
            request,
            op,
            agent_spec_grants.ASK_REFUSAL_NO_TOOL_LIST,
            "no check has listed this server's tools yet",
            409,
            ref=ref,
        )
    except (OSError, ValueError):
        logger.warning("could not set %s to ask", ref, exc_info=True)
        asks = False
    # Told either way: a write that stopped half way may still have changed the spec.
    _mcp._mark_live_sessions(request)
    if not asks:
        return always_allow_tool.refuse(
            request, op, "write_failed", "the tool could not be set to ask", 500, ref=ref
        )
    always_allow_tool.audit(request, op, "success", resources=ref)
    return None
