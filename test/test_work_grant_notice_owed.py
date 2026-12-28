"""A second grant to a busy reload-host worker keeps the first grant's notice.

The reload holder keeps one callback per slot, so the notices still owed are kept by
``work_grant_mcp.deliver`` and whichever callback survives tells all of them once.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard import crewmate_worker_reload as reload_mod
from kiro_crew.dashboard import queue_edit_hold
from kiro_crew.dashboard.handlers import work_grant_mcp as grant

KEY = "worker-1"
OWED = "_work_grant_owed_notices"
pytestmark = pytest.mark.asyncio


def _world(monkeypatch, busy: bool = True):
    async def drain(state, slot):
        return None

    monkeypatch.setattr(queue_edit_hold, "drain_if_idle", drain)
    provider = MagicMock()
    provider.has_active_turn = MagicMock(return_value=busy)
    slot = SimpleNamespace(key=KEY, queued=[], _queue=[])
    slot.queue_append = lambda text, kind=None: slot.queued.append(text)
    state = SimpleNamespace(
        _slots={KEY: slot},
        sessions=SimpleNamespace(get_provider=lambda _key: provider),
        _background_tasks=set(),
    )
    return state, slot


async def _give(state, slot, text, backend="claude"):
    return await grant.deliver(state, slot, KEY, backend, text, reload_row=grant.GRANTED_ROW)


def _land(state, slot):
    """What main does at the turn end: claim what is owed and run its callback."""
    _notice, on_reloaded = reload_mod._owed(state).pop(KEY)
    on_reloaded()


async def test_two_grants_while_busy_are_both_told_once_at_the_reload(monkeypatch):
    state, slot = _world(monkeypatch)
    assert await _give(state, slot, "Granted A") == grant.AT_TURN_END
    assert await _give(state, slot, "Granted B") == grant.AT_TURN_END
    assert slot.queued == []

    _land(state, slot)

    assert slot.queued == ["[Automation notice] Granted A", "[Automation notice] Granted B"]


async def test_a_withdrawal_while_busy_drops_the_notice_unsaid(monkeypatch):
    state, slot = _world(monkeypatch)
    await _give(state, slot, "Granted A")
    await grant.deliver(state, slot, KEY, "claude", "", reload_row=grant.WITHDRAWN_ROW)

    _land(state, slot)

    assert slot.queued == []


async def test_a_grant_after_the_reload_landed_tells_only_itself(monkeypatch):
    state, slot = _world(monkeypatch)
    await _give(state, slot, "Granted A")
    _land(state, slot)
    await _give(state, slot, "Granted B")
    _land(state, slot)

    assert slot.queued == ["[Automation notice] Granted A", "[Automation notice] Granted B"]


async def test_a_replaced_callback_that_runs_late_tells_nothing_twice(monkeypatch):
    state, slot = _world(monkeypatch)
    await _give(state, slot, "Granted A")
    first = reload_mod._owed(state)[KEY][1]
    await _give(state, slot, "Granted B")

    _land(state, slot)
    first()

    assert slot.queued == ["[Automation notice] Granted A", "[Automation notice] Granted B"]


async def test_a_slot_that_is_gone_keeps_nothing(monkeypatch):
    state, slot = _world(monkeypatch)
    await _give(state, slot, "Granted A")
    state._slots.clear()

    other = SimpleNamespace(key="worker-2", queued=[], _queue=[], queue_append=lambda *a, **k: None)
    state._slots["worker-2"] = other
    await _give(state, other, "Granted C")
    assert list(getattr(state, OWED)) == ["worker-2"]

    state._slots.clear()
    state._slots[KEY] = slot
    assert await _give(state, SimpleNamespace(key="x"), "Granted D") == grant.NOT_DELIVERED
    assert "x" not in getattr(state, OWED)


async def test_an_idle_wire_reinject_worker_is_told_at_once(monkeypatch):
    state, slot = _world(monkeypatch, busy=False)
    out = await _give(state, slot, "Granted A", backend="kas")

    assert out == grant.NOW
    assert slot.queued == ["[Automation notice] Granted A"]
    assert not hasattr(state, OWED)


def _raise_on_next_reload(monkeypatch):
    """Make main's reload_if_idle catch an exception and answer GONE, once."""
    from kiro_crew.dashboard import chat_utils

    real = chat_utils.effective_session_key
    calls = {"n": 0}

    def boom(slot):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("probe")
        return real(slot)

    monkeypatch.setattr(chat_utils, "effective_session_key", boom)


async def test_a_failed_second_grant_keeps_the_first_owed(monkeypatch):
    state, slot = _world(monkeypatch)
    await _give(state, slot, "Granted A")
    _raise_on_next_reload(monkeypatch)
    assert await _give(state, slot, "Granted B") == grant.NOT_DELIVERED

    _land(state, slot)

    assert slot.queued == ["[Automation notice] Granted A"]


async def test_a_failed_grant_with_nothing_owed_keeps_nothing(monkeypatch):
    state, slot = _world(monkeypatch)
    _raise_on_next_reload(monkeypatch)
    assert await _give(state, slot, "Granted B") == grant.NOT_DELIVERED

    assert not getattr(state, OWED).get(KEY)
    assert slot.queued == []


async def test_a_failed_grant_that_repeats_an_owed_text_keeps_it_owed(monkeypatch):
    state, slot = _world(monkeypatch)
    await _give(state, slot, "Granted A")
    _raise_on_next_reload(monkeypatch)
    assert await _give(state, slot, "Granted A") == grant.NOT_DELIVERED

    _land(state, slot)

    assert slot.queued == ["[Automation notice] Granted A"]


async def test_a_grant_to_a_slot_already_replaced_keeps_and_tells_nothing(monkeypatch):
    state, slot = _world(monkeypatch)
    await _give(state, slot, "Granted A")
    replaced = SimpleNamespace(key=KEY, queued=[], _queue=[])
    replaced.queue_append = lambda text, kind=None: replaced.queued.append(text)
    state._slots[KEY] = replaced

    assert await _give(state, slot, "Granted B") == grant.NOT_DELIVERED

    assert KEY not in getattr(state, OWED)
    assert slot.queued == [] and replaced.queued == []
