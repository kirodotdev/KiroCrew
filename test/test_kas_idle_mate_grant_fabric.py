"""What gatewayd is granted for a session names no server the session will not have:
``kirocrew-mate`` where no tool of it answers, and what a worker's selection leaves out.

gatewayd starts each server a grant names before the engine asks for one
(``http_front._open_ahead``), so a server the projection withdraws after the grant
would run, unused, for every such session.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import worker_mcp_selection as sel
from kiro_crew.acp.fabric_runtime_session_create import placed_pooled_servers
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.member_mate_tools import MATE_SERVER
from kiro_crew.start_priority import StartPriority


async def _placed(monkeypatch, backend: str, agent: str | None, key: str) -> list[str]:
    monkeypatch.setattr(
        "kiro_crew.acp.fabric_runtime_session_create.crew_spec_side_of", lambda _rt: frozenset()
    )
    pooled = [{"name": n, "command": "stub"} for n in ("kirocrew-core", MATE_SERVER, "fetch")]
    _side, placed = await placed_pooled_servers(
        SimpleNamespace(acp_backend=backend),  # type: ignore[arg-type]
        pooled,
        agent,
        StartPriority.BACKGROUND,
        key,
    )
    return [e["name"] for e in placed]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("agent", "key", "kept"),
    [
        ("kirocrew", "dashboard:chat-1", False),
        (None, "", False),
        ("kirocrew", "dashboard:member-pebble", True),
        ("my-own-agent", "dashboard:chat-1", True),
    ],
    ids=["plain-chat", "warm", "bot-thread", "another-agent"],
)
async def test_the_grant_names_mate_only_where_the_session_keeps_it(monkeypatch, agent, key, kept):
    names = await _placed(monkeypatch, ACP_BACKEND_KAS, agent, key)
    assert names == ["kirocrew-core", *([MATE_SERVER] if kept else []), "fetch"]


@pytest.mark.asyncio
async def test_another_backend_keeps_the_array_it_was_handed(monkeypatch):
    names = await _placed(monkeypatch, ACP_BACKEND_CLAUDE, "kirocrew", "dashboard:chat-1")
    assert MATE_SERVER in names


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope", "kept"),
    [
        (((), False), ["kirocrew-core"]),
        ((("fetch",), False), ["kirocrew-core", "fetch"]),
        ((("fetch",), True), ["fetch"]),
        ((None, False), ["kirocrew-core", MATE_SERVER, "fetch"]),
    ],
    ids=["none-named", "one-named", "bare-step", "no-selection"],
)
async def test_the_grant_of_a_narrowed_worker_names_only_what_it_keeps(monkeypatch, scope, kept):
    monkeypatch.setattr(sel, "session_scope", lambda _key: scope)
    names = await _placed(monkeypatch, ACP_BACKEND_KAS, "kirocrew-worker", "dashboard:chat-2")
    assert names == kept


@pytest.mark.asyncio
async def test_a_selection_that_cannot_be_read_is_left_to_the_projection_to_refuse(monkeypatch):
    def unreadable(key: str):
        raise sel.SelectionUnreadable(key)

    monkeypatch.setattr(sel, "session_scope", unreadable)
    names = await _placed(monkeypatch, ACP_BACKEND_KAS, "kirocrew-worker", "dashboard:chat-2")
    assert names == ["kirocrew-core", MATE_SERVER, "fetch"]
