"""``SessionManager.set_idle_hold``: keys a runtime source takes off the idle clock.

The idle sweep adds what the installed hold names to ``session.idle_exempt_keys`` at
every sweep, and asks again just before each idle reset, so a key the hold starts
naming while the sweep is suspended is kept too. ``remove_if_unclaimed`` keeps a
pre-warm it names. Nothing else reads it: a closed tab still reaps a held session as
orphaned.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager

HELD_KEY = "dashboard:chat-1-1790000000"
OTHER_KEY = "dashboard:chat-2-1790000000"
#: The idle limit each sweep runs with; every idle session below went quiet 10,000 s ago.
IDLE_LIMIT_SECS = 60


def _provider_factory():
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        provider = AsyncMock()
        provider.context_usage_pct = lambda: 0.0
        provider.has_active_turn = lambda: False
        return provider

    return factory


def _manager() -> SessionManager:
    return SessionManager(KiroCrewConfig(), provider_factory=_provider_factory())


async def _open_long_idle(manager: SessionManager, key: str) -> None:
    await manager.get_or_create(key)
    manager.release(key)
    async with manager._lock:
        manager._sessions[key].last_used = time.monotonic() - 10_000


@pytest.mark.asyncio
async def test_a_held_session_outlives_the_idle_clock() -> None:
    manager = _manager()
    manager.set_idle_hold(lambda: [HELD_KEY])
    await _open_long_idle(manager, HELD_KEY)
    await _open_long_idle(manager, OTHER_KEY)

    await manager._expire_idle(IDLE_LIMIT_SECS)

    assert HELD_KEY in manager._sessions, "a held session was reaped for being idle"
    assert OTHER_KEY not in manager._sessions, "a session the hold does not name must expire"
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("release", ["drop_the_key", "uninstall_the_hold"])
async def test_a_session_the_hold_lets_go_expires_at_the_next_sweep(release: str) -> None:
    manager = _manager()
    held = {HELD_KEY}
    manager.set_idle_hold(lambda: held)
    await _open_long_idle(manager, HELD_KEY)
    await manager._expire_idle(IDLE_LIMIT_SECS)
    assert HELD_KEY in manager._sessions

    if release == "drop_the_key":
        held.clear()
    else:
        manager.set_idle_hold(None)
    await manager._expire_idle(IDLE_LIMIT_SECS)

    assert HELD_KEY not in manager._sessions, "the hold must be read at every sweep"
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_key_the_hold_names_while_the_sweep_waits_is_kept() -> None:
    manager = _manager()
    held: set[str] = set()
    manager.set_idle_hold(lambda: held)
    await _open_long_idle(manager, HELD_KEY)

    async def probe(_key: str) -> bool:
        # A run starts in the chat's process while the sweep reads the task store.
        held.add(HELD_KEY)
        return False

    manager.set_subagent_probe(probe)

    await manager._expire_idle(IDLE_LIMIT_SECS)

    assert HELD_KEY in manager._sessions, "the hold must be asked again before the reset"
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_prewarm_the_hold_names_is_kept_by_the_unclaimed_removal() -> None:
    # Given: two pre-warms no turn has claimed, one of them named by the hold
    manager = _manager()
    manager.set_idle_hold(lambda: [HELD_KEY])
    for key in (HELD_KEY, OTHER_KEY):
        await manager.get_or_create(key, speculative=True)
        manager.release(key)

    # When: the pre-warm teardown (the resume pre-warm's limit, the eviction) runs on both
    removed = [await manager.remove_if_unclaimed(key) for key in (HELD_KEY, OTHER_KEY)]

    # Then: the held one is kept, and the next claim of it is still its first
    assert removed == [False, True]
    _provider, is_new, _resumed = await manager.get_or_create(HELD_KEY)
    manager.release(HELD_KEY)
    assert is_new is True
    await manager.close_all()


@pytest.mark.asyncio
async def test_closing_the_tab_still_reaps_a_held_session() -> None:
    manager = _manager()
    manager.set_idle_hold(lambda: [HELD_KEY])
    await manager.get_or_create(HELD_KEY)
    manager.release(HELD_KEY)
    manager.set_active_dashboard_slots({OTHER_KEY})

    # A day's limit, so only the closed tab can expire it.
    await manager._expire_idle(86_400)

    assert HELD_KEY not in manager._sessions, "the hold must not outlive the tab"
    await manager.close_all()
