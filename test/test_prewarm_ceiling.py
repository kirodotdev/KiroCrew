"""The pre-warm ceiling follows the machine: one idle pre-warm at 16 GiB or less, three above.

``embeddings_settings.small_memory_host`` is the one rule for a small machine; every
case here pins it, so none turns on the RAM of the runner.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _bindings,
    _cfg,
    _isolate_armed_registry,
    _mock_state,
    _pin_prewarm_allowance,
)

from kiro_crew import embeddings as embeddings_mod
from kiro_crew import resource_status as rs
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_runner import _eager_spawn
from kiro_crew.dashboard.prewarm_pressure import PrewarmHold
from kiro_crew.dashboard.state import _ChatSlot


def _thresholds() -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(resource_pressure_gb=4.0, resource_critical_gb=2.0)
    )


def _machine(monkeypatch: pytest.MonkeyPatch, small: bool) -> None:
    # Through the embeddings facade, which routes the patch to every holder.
    monkeypatch.setattr(embeddings_mod, "small_memory_host", lambda: small)


@pytest.mark.parametrize("small,ceiling", [(True, 1), (False, 3)])
def test_the_ceiling_follows_the_machine(monkeypatch, small, ceiling):
    _machine(monkeypatch, small)
    assert rs.prewarm_ceiling() == ceiling
    cfg = _thresholds()
    assert rs.prewarm_allowance(40.0, cfg) == ceiling  # ample
    assert rs.prewarm_allowance(-1.0, cfg) == ceiling  # unreadable reading
    assert rs.prewarm_allowance(3.0, cfg) == 1  # tight, either machine
    assert rs.prewarm_allowance(1.5, cfg) == 0  # critical, either machine


def test_the_ceiling_is_read_at_each_use(monkeypatch):
    _machine(monkeypatch, False)
    assert rs.prewarm_allowance_for_posture(rs.POSTURE_AMPLE) == 3
    _machine(monkeypatch, True)
    assert rs.prewarm_allowance_for_posture(rs.POSTURE_AMPLE) == 1


@pytest.mark.asyncio
async def test_a_bare_cap_reads_the_machines_ceiling(monkeypatch):
    _machine(monkeypatch, True)
    sessions = SimpleNamespace(remove_if_unclaimed=AsyncMock(return_value=True))
    await chat_runner._cap_armed_prefetches(sessions, "dashboard:a")
    await chat_runner._cap_armed_prefetches(sessions, "dashboard:b")
    sessions.remove_if_unclaimed.assert_awaited_once_with("dashboard:a")
    assert list(chat_runner._armed_prefetches) == ["dashboard:b"]


async def _spawn(state, slot) -> None:
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
    ):
        await _eager_spawn(state, slot)


@pytest.mark.asyncio
async def test_on_a_small_machine_the_prewarm_follows_the_open_chat(monkeypatch):
    # The allowance readers are the real ones here, over a pinned ample reading.
    _machine(monkeypatch, True)
    monkeypatch.setattr(rs, "_read_available_gb", lambda: 40.0)
    monkeypatch.setattr(rs, "_load_config", _thresholds)
    monkeypatch.setattr(chat_runner, "_prewarm_allowance", rs.prewarm_allowance)
    monkeypatch.setattr(
        chat_runner,
        "_prewarm_start_allowance",
        lambda: rs.prewarm_allowance(start_cost_gb=rs.PREWARM_START_COST_GB),
    )
    chat_runner._armed_prefetches["dashboard:old"] = None
    slot = _ChatSlot("t1")
    state = _mock_state(slot)
    await _spawn(state, slot)
    state.sessions.remove_if_unclaimed.assert_awaited_once_with("dashboard:old")
    state.sessions.get_or_create.assert_awaited_once()
    assert len(chat_runner._armed_prefetches) == 1


@pytest.mark.asyncio
async def test_a_large_machine_keeps_three(monkeypatch):
    # The same admission on a large machine leaves the older pre-warm alone.
    _machine(monkeypatch, False)
    monkeypatch.setattr(rs, "_read_available_gb", lambda: 40.0)
    monkeypatch.setattr(rs, "_load_config", _thresholds)
    monkeypatch.setattr(chat_runner, "_prewarm_allowance", rs.prewarm_allowance)
    monkeypatch.setattr(
        chat_runner,
        "_prewarm_start_allowance",
        lambda: rs.prewarm_allowance(start_cost_gb=rs.PREWARM_START_COST_GB),
    )
    chat_runner._armed_prefetches["dashboard:old"] = None
    slot = _ChatSlot("t1")
    state = _mock_state(slot)
    state.prewarm_hold = PrewarmHold(lambda: 0.0)
    await _spawn(state, slot)
    state.sessions.remove_if_unclaimed.assert_not_awaited()
    state.sessions.get_or_create.assert_awaited_once()
    assert len(chat_runner._armed_prefetches) == 2
