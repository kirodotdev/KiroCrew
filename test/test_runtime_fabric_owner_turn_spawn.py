"""With the Runtime Fabric on, a sub-agent a person spawns from their own chat, in a
turn they typed, keeps every MCP server, as on main (owner review 3, P1). Every other
spawn goes through ``spawn_mcp_scope`` and is narrowed as before.

The rule (``POST /api/spawn``): the parent is the attested calling session, the turn
the spawn arrived under still holds and a person typed it from the dashboard, the
owner or a Shared Crew teammate alike (``spawn_mcp_scope.turn_is_a_persons_own``),
the call names no ``mcp_servers``, the record carries no selection, and main's
``own_agents_keep_their_servers`` passes.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import test_handlers_messaging_coverage as cov

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OWN = "dashboard:tab-1"
TOKEN = ("attempt", 1, 1)


def _spawn(
    monkeypatch,
    *,
    caller=OWN,
    parent=OWN,
    user_sent=True,
    owner_sent=True,
    channel=False,
    now=TOKEN,
    arrived=TOKEN,
    body=None,
):
    from kiro_crew.dashboard import spawn_mcp_scope

    scoped = []

    async def narrow(raw, execution, **kw):
        scoped.append(raw)
        return execution, {}, None

    monkeypatch.setattr(spawn_mcp_scope, "spawn_mcp_scope", narrow)
    monkeypatch.setattr(cov.mod, "_session_turn_holding", lambda r, s, c: arrived)
    mgr = cov._mgr()
    mgr.spawn.return_value = cov._info()
    state = cov._state(subagents=mgr)
    state.sessions.get_agent_selection.return_value = ("template", "")
    state.sessions.turn_token.return_value = now
    state.get_slot.return_value = SimpleNamespace(
        _turn_user_sent=user_sent,
        _turn_owner_sent=owner_sent and user_sent,
        _turn_channel_narrowed=channel,
    )
    req = cov._Req(state, {"parent_session": parent, "task": "x", **(body or {})})
    req.headers["X-Session-Key"] = caller
    with patch(
        "kiro_crew.dashboard.handlers._shared.resolve_session_memory_mode",
        AsyncMock(return_value="persistent"),
    ):
        resp = cov._run(cov.mod.api_spawn, req)
    assert resp.status == 200, resp.text
    return scoped


def test_the_owner_typing_in_their_own_chat_keeps_every_server(monkeypatch):
    assert _spawn(monkeypatch) == []


def test_a_teammate_typing_in_their_own_chat_keeps_every_server(monkeypatch):
    # Every admitted person holds the owner's rights while roles are off: a Shared
    # Crew teammate's own typed turn is not the machine owner's, and is not narrowed.
    assert _spawn(monkeypatch, owner_sent=False) == []


@pytest.mark.parametrize(
    "kw",
    [
        # a worker's turn (a conductor's send), a patrol or cron wake
        {"user_sent": False, "owner_sent": False},
        {"channel": True},  # a messaging-channel steer was admitted into the turn
        {"arrived": None},  # no turn the spawn arrived under, or its owner cannot be read
        {"arrived": None, "now": None},  # no turn holds the chat at all
        {"now": ("attempt", 2, 1)},  # the turn it arrived under has ended
        {"parent": "dashboard:tab-2"},  # the parent is not the calling session
        {"caller": "slack:C1:1700000000.0001", "parent": "slack:C1:1700000000.0001"},
        {"body": {"mcp_servers": ["slack"]}},  # a named list is scoped as before
    ],
    ids=[
        "not-a-persons-turn",
        "channel-steered",
        "no-turn",
        "no-turn-at-all",
        "turn-ended",
        "other-parent",
        "bot-channel",
        "named",
    ],
)
def test_every_other_spawn_is_scoped(monkeypatch, kw):
    assert len(_spawn(monkeypatch, **kw)) == 1


def test_a_narrowed_record_is_scoped_even_in_the_owners_turn(monkeypatch):
    from kiro_crew import execution_context

    real = execution_context.ExecutionContext.__init__

    def narrowed(self, *a, **kw):
        real(self, *a, **kw)
        object.__setattr__(self, "mcp_selection", ())

    monkeypatch.setattr(execution_context.ExecutionContext, "__init__", narrowed)
    assert len(_spawn(monkeypatch)) == 1
