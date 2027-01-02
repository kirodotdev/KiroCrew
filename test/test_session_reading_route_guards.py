"""Every machine route that reads the owner's conversations stands behind the same guards.

``list_sessions``, ``search_chat_history`` and ``get_chat_session`` stop for some callers
at their gateway routes. A new tool with a route of its own passes none of those guards
unless its route is added to each, so this names every session-shaped MCP route once: a
reader of the owner's conversations, held to all of them below, or another kind, with
why. A route in neither list fails.

| Caller | list_sessions, search_chat_history, get_chat_session | sessions_overview, sessions_find, open_in_app |
|---|---|---|
| Slack shared user's turn, or a job's wake in Slack | 403 by path (``shared_turn``) | 403 by path |
| Crew member's session | crew reads and summaries 403 | 403 ``member_scope_denied`` |
| App token, browser (owner's or teammate's), forwarder, tunnel | strict internal: no secret, 403 | the same |
| App's own chat, cron, hook, sub-agent, channel | answered as that session | 403 ``not_desktop_agent`` |
| Unattested session key | crew reads 403 | 403 ``session_unattested`` |
| Incognito caller | answered; private rows never are | the same |
| Desktop agent chat, its feature preview off | answered as any chat | 409 ``desktop_agent_off`` |
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import shared_turn
from kiro_crew.dashboard.handlers import _shared_member_scope
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as cuda
from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as routes
from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

ROUTE_TABLE = Path(__file__).parent / "fixtures" / "dashboard_mcp_route_table.txt"

#: The routes a tool reads the owner's other conversations through.
READERS = {
    ("GET", "/api/crew-sessions/search"),
    ("GET", "/api/crew-sessions/list"),
    ("GET", "/api/crew-sessions/read"),
    ("POST", "/api/sessions/history-access"),
    ("GET", "/api/desktop-agent-sessions/overview"),
    ("GET", "/api/desktop-agent-sessions/find"),
    ("POST", "/api/desktop-agent-sessions/open"),
}
#: The other session-shaped routes, by prefix, and why the guards here are not theirs.
OTHERS = {
    "/api/session-control/": "one session acting on another, judged by authorize_target",
    "/api/session-ledger": "the caller's own ledger",
    "/api/session-keepalive": "the caller's own wait",
    "/api/session-directive": "the caller's own turn",
    "/api/session-tool-policy": "the caller's own tool list",
    "/api/autonudge/session-monitor": "the caller's own monitor",
    "/api/spawn/session-memory": "the caller's own memory use",
    "/api/chat/slots/{slot}/dashboard": "a chat's dashboard page, owner or that chat",
    "/api/artifacts/session-docs": "artifacts, an owner-data area of its own",
}


def _session_routes() -> set[tuple[str, str]]:
    found = set()
    for line in ROUTE_TABLE.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] != "HEAD" and "session" in f"{parts[1]} {parts[2]}":
            found.add((parts[0], parts[1]))
    return found


def test_every_session_shaped_route_is_named_as_a_reader_or_another_kind() -> None:
    unnamed = {
        (method, path)
        for method, path in _session_routes() - READERS
        if not any(path.startswith(prefix) for prefix in OTHERS)
    }
    assert not unnamed, f"name each in READERS or OTHERS: {sorted(unnamed)}"
    assert READERS <= _session_routes(), "a reader is no route any more"


@pytest.mark.parametrize("method, path", sorted(READERS))
def test_a_reader_is_refused_to_a_shared_users_turn_and_to_every_non_machine_caller(
    method, path
) -> None:
    assert shared_turn.is_owner_data_route(method, path)
    assert any(path == p or path.startswith(p + "/") for p in _STRICT_INTERNAL_API_PATHS)


class _State:
    owner_id = "owner"
    conversation_log = None

    def __init__(self, slot: _ChatSlot) -> None:
        self._slots = {slot.key: slot}
        self.get_slot = self._slots.get


HANDLERS = [
    ("GET", routes.OVERVIEW_PATH, routes.api_desktop_agent_sessions_overview),
    ("GET", f"{routes.FIND_PATH}?q=login", routes.api_desktop_agent_sessions_find),
    ("POST", routes.OPEN_PATH, routes.api_desktop_agent_open_in_app),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path, handler", HANDLERS)
@pytest.mark.parametrize("store, code", [("mate-store", "member_scope_denied"), ("", None)])
async def test_a_desktop_chat_that_runs_as_a_crew_member_reads_no_session(
    monkeypatch, method, path, handler, store, code
) -> None:
    slot = _ChatSlot("desk")
    slot._origin = "desktop_agent"
    app = web.Application()
    app["state"] = _State(slot)
    cuda.bind_desktop_agent(app, is_macos=lambda: True)
    monkeypatch.setattr(cuda, "preview_on", lambda: True)
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )
    read: list[int] = []

    async def _roster(_request: Any) -> Any:
        read.append(1)
        return None, web.json_response({"code": "read"}, status=503)

    monkeypatch.setattr(routes, "_roster", _roster)
    request = make_mocked_request(
        method, path, app=app, headers={"X-Session-Key": "dashboard:desk"}
    )
    request["internal_auth"] = request["peer_verified"] = True
    request[_shared_member_scope._MEMBER_SCOPE_KEY] = _shared_member_scope.MemberScope(
        "dashboard:desk", True, store
    )
    if method == "POST":

        async def _body(_request: Any, **_kw: Any) -> Any:
            return {"target": "session:login"}, None

        monkeypatch.setattr(routes, "read_bounded_json", _body)

    response = await handler(request)

    assert response.status == (403 if code else 503)
    assert (b"member_scope_denied" in response.body) is bool(code)
    assert bool(read) is not bool(code)
