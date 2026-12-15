"""Main's bound of 8 sub-agents on a KAS chat's own process, and its lift.

Deliberate difference from main (``limits_off.PARENT_PLACES``, read only by
``kas_subagent_sharing.parent_places_capped``): where chats share processes the
bound on sub-agents is lifted by default, because a ninth sub-agent has no shared
process to go to and would start an engine of its own. Workflow steps keep main's
``shared_nodes`` bound whatever the switch says: a ninth step takes the dedicated
path, which on this line is pooled and may place it on any process of the pool,
the chat's own included.
With the limits on (as every other test in the suite runs), main's bound holds.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from test_kas_subagent_sharing import TestTheRunHonoursTheCap
from test_workflows_shared_nodes import cfg  # noqa: F401 - the fixture is used by name
from test_workflows_shared_nodes import PARENT, _host, _Sessions

from kiro_crew import limits_off
from kiro_crew.acp.kas_subagent_sharing import parent_places_capped
from kiro_crew.subagent_manager.run_start import KAS_SHARED_CHILDREN_PER_PARENT
from kiro_crew.workflows import shared_nodes
from kiro_crew.workflows.shared_nodes import KAS_SHARED_NODES_PER_PARENT

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def lifted(monkeypatch):
    """The default on a gateway whose chats share processes."""
    monkeypatch.setattr(limits_off, "_shares", lambda: True)


def test_the_bound_is_capped_where_chats_do_not_share(monkeypatch) -> None:
    monkeypatch.setattr(limits_off, "_shares", lambda: False)
    assert parent_places_capped() is True


def test_the_bound_is_lifted_by_default_where_chats_share(lifted) -> None:
    assert parent_places_capped() is False


def test_the_bound_comes_back_alone(lifted, monkeypatch) -> None:
    """Named alone, it is lifted while every other default stays as it was."""
    monkeypatch.setattr(limits_off, "lifted", lambda name: name != limits_off.PARENT_PLACES)
    assert parent_places_capped() is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
async def test_lifted_the_ninth_sub_agent_shares_its_parents_process(lifted, monkeypatch) -> None:
    from test_session_sharing import _cfg_patch, _wait_until_done

    import kiro_crew.subagent as subagent

    # Lifted, the agent budget admits by the host's own free memory, which
    # ``healthy_host_memory`` does not pin: a runner short of memory holds the start.
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda *_a, **_k: 8.0)
    manager, sessions, runtime = TestTheRunHonoursTheCap._manager(KAS_SHARED_CHILDREN_PER_PARENT)
    with (
        _cfg_patch() as load,
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        load.return_value.resolve_session_effort.return_value = ""
        info = manager.spawn("t", parent_session_key="dashboard:slot1")
        await _wait_until_done(info)
    runtime.create_session.assert_awaited()
    sessions.get_or_create.assert_not_awaited()
    assert info._session_sharing is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
async def test_capped_the_ninth_sub_agent_takes_its_own_process() -> None:
    from test_session_sharing import _cfg_patch, _wait_until_done

    manager, sessions, runtime = TestTheRunHonoursTheCap._manager(KAS_SHARED_CHILDREN_PER_PARENT)
    with (
        _cfg_patch() as load,
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        load.return_value.resolve_session_effort.return_value = ""
        info = manager.spawn("t", parent_session_key="dashboard:slot1")
        await _wait_until_done(info)
    runtime.create_session.assert_not_awaited()
    assert info._session_sharing is False


@pytest.fixture
def _no_placed_steps():
    shared_nodes._placed.clear()
    yield
    shared_nodes._placed.clear()


@pytest.mark.usefixtures("_no_placed_steps", "cfg")
def test_lifted_a_ninth_step_still_meets_mains_shared_nodes_bound(lifted) -> None:
    """The lift is for sub-agents only: ``shared_nodes`` refuses a ninth step, so it
    takes the dedicated path. That path's origin is pooled on this line, so the pool
    may still place the step on any of its processes, the chat's own included."""
    from kiro_crew.acp.chat_runtime_sharing_fabric import SHAREABLE_ORIGINS_POOLED
    from kiro_crew.messaging.link import telemetry_channel_of

    sessions = _Sessions()
    for i in range(KAS_SHARED_NODES_PER_PARENT):
        shared_nodes._placed[f"wf:r:{i}"] = PARENT
    assert parent_places_capped() is False
    assert _host(sessions) is None
    for key in ("wf:r:8", "wf-pool:r:8"):
        assert telemetry_channel_of(key) in SHAREABLE_ORIGINS_POOLED
