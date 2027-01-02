"""A chat's sandbox floor where chats share an engine (``kiro_crew.chat_sandbox_floor``).

A shared engine has one sandbox, so a chat with a floor starts on an engine of its own
tier, and a task session its floor refuses gives back the budget place it took.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runtime_sharing_helpers import make_placement
from sandbox_floor_helpers import session_manager

from kiro_crew import chat_sandbox_floor, claims_fabric
from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.messaging.link import canonical_key
from kiro_crew.sandbox_tiers import effective_sandbox_mode

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

PLAIN = "dashboard:chat-1-1790000000"
OTHER = "dashboard:chat-2-1790000000"
FLOORED = "dashboard:chat-3-1790000000"


def _engine_key(session_key: str) -> object:
    """The shared engine *session_key* starts on, its tier taken from the real factory."""
    manager = session_manager()
    tier = manager._cfg.create_provider_factory()(session_key=session_key).sandbox_mode
    return make_placement(
        session_key=session_key, sandbox_mode=tier, sandbox_tier=effective_sandbox_mode(tier)
    ).key


def test_a_chat_with_a_floor_never_joins_an_engine_of_a_looser_tier() -> None:
    chat_sandbox_floor.note_floor(FLOORED, "strict")
    assert _engine_key(PLAIN) == _engine_key(OTHER)
    floored = _engine_key(FLOORED)
    assert floored != _engine_key(PLAIN)
    assert (floored.sandbox_mode, floored.spawn_sandbox_mode) == ("strict", "strict")


@pytest.mark.asyncio
async def test_a_task_session_below_its_floor_is_refused_and_gives_its_place_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = session_manager()
    looser = MagicMock(sandbox_mode="auto", sandbox_level="standard")
    boundary = manager._allocation_boundary()
    monkeypatch.setattr(
        boundary, "open_task_session", AsyncMock(return_value=(looser, True, False))
    )
    released = MagicMock(wraps=boundary.release)
    monkeypatch.setattr(boundary, "release", released)
    chat_sandbox_floor.save_floor(FLOORED, "strict")

    with pytest.raises(chat_sandbox_floor.ChatBelowSandboxFloor):
        await manager.open_task_session("dashboard:host", FLOORED)

    released.assert_called_once()
    held = AGENT_BUDGET._held.get(canonical_key(FLOORED))
    assert held is None or held.claims == 0
    assert claims_fabric.canonical_key(FLOORED) not in {
        key for taken in claims_fabric._TAKEN.values() for key in taken
    }
