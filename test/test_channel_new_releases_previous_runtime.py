"""An explicit ``/new`` lets the next idle sweep end the conversation it left.

``reserve_new_generation`` is the step every DM channel's ``/new`` runs before it
answers. The live sessions of the chat's bucket on an older generation are then
ended by the next sweep like idle ones, instead of holding their runtime for the
whole ``session.timeout_secs``. One a turn used after the ``/new`` keeps the
ordinary timeout.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.messaging.conversation import reserve_new_generation
from kiro_crew.messaging.link import build_dm_session_key
from kiro_crew.session import SessionManager

TIMEOUT = 3600
# Quiet for a minute: far inside the ordinary timeout.
IDLE_FOR = 60


def _key(gen: int, user: str = "u1") -> str:
    return build_dm_session_key("telegram", "kirocrew", user, gen=gen)


def _manager() -> SessionManager:
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        provider = AsyncMock()
        provider.context_usage_pct = lambda: 0.0
        provider.has_active_turn = lambda: False
        return provider

    return SessionManager(KiroCrewConfig(), provider_factory=factory)


async def _turn(manager: SessionManager, key: str) -> None:
    """One turn on *key*, then a quiet minute, set rather than slept."""
    await manager.get_or_create(key)
    manager.release(key)
    manager._sessions[key].last_used = time.monotonic() - IDLE_FOR


@pytest.mark.asyncio
async def test_two_new_commands_leave_one_live_session_for_the_chat() -> None:
    manager = _manager()
    await _turn(manager, _key(0))
    await _turn(manager, _key(0, user="u2"))
    assert await reserve_new_generation(manager, _key(1), channel_type="Telegram")
    await _turn(manager, _key(1))
    assert await reserve_new_generation(manager, _key(2), channel_type="Telegram")
    await _turn(manager, _key(2))

    await manager._expire_idle(TIMEOUT)

    assert sorted(manager._sessions) == sorted([_key(2), _key(0, user="u2")])
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_session_used_after_the_new_keeps_the_ordinary_timeout() -> None:
    manager = _manager()
    await _turn(manager, _key(0))
    assert await reserve_new_generation(manager, _key(1), channel_type="Telegram")
    # The /new two minutes ago, and a turn (a resume) on the old conversation since.
    manager._sessions[_key(0)].superseded_at = time.monotonic() - 2 * IDLE_FOR

    await manager._expire_idle(TIMEOUT)

    assert _key(0) in manager._sessions
    await manager.close_all()


def _left_by_the_panel(manager: SessionManager, key: str) -> None:
    grace = panel.LEFT_CHAT_IDLE_SECS
    manager.supersede(key, grace_secs=grace)  # flake-ok: the clock is set, nothing waits for it


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("past_grace", "used_since", "ends"),
    [(-30, False, False), (30, False, True), (30, True, False)],
    ids=["inside-its-grace", "past-it", "used-since"],
)
async def test_the_chat_that_new_on_the_panel_left_ends_after_its_grace(
    past_grace: int, used_since: bool, ends: bool
) -> None:
    manager = _manager()
    left, other = "dashboard:chat-1", "dashboard:chat-2"
    await _turn(manager, left)
    await _turn(manager, other)
    _left_by_the_panel(manager, left)
    _left_by_the_panel(manager, "dashboard:never-started")
    quiet = panel.LEFT_CHAT_IDLE_SECS + past_grace
    now = time.monotonic()
    for key in (left, other):
        manager._sessions[key].last_used = now - quiet
    manager._sessions[left].superseded_at = now - quiet + (-30 if used_since else 30)

    await manager._expire_idle(TIMEOUT)

    assert sorted(manager._sessions) == ([other] if ends else [left, other])
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("automated", [False, True])
async def test_the_grace_never_lengthens_a_shorter_timeout(automated: bool) -> None:
    manager = _manager()
    await _turn(manager, "dashboard:chat-1")
    manager._sessions["dashboard:chat-1"].last_turn_automated = automated
    manager._cfg.session.automated_idle_timeout_secs = IDLE_FOR // 2 if automated else 0
    _left_by_the_panel(manager, "dashboard:chat-1")
    await manager._expire_idle(TIMEOUT if automated else IDLE_FOR // 2)
    assert not manager._sessions
    await manager.close_all()
