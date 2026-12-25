"""The key a session handle reports its park state under is the one its turn's
agent-budget slot is held under, on every path that builds a covered session.

A handle reports under its ``_session_key``: what ``create_session(session_key=)``
was given. Two code paths give it. A provider-backed session (a dispatched
worker's chat turn, a cron or background turn, a dedicated sub-agent, a task step
that cannot share a runtime) passes the provider's ``_owning_session_key()``, which
the real provider factory took from ``get_or_create``'s key; a session opened on a
shared runtime (a Crew sub-agent on its parent's process, a workflow step on its
chat's process) passes its own key directly. Each test reads the key at the moment
the session is built, while the slot is held, and asks the budget whether a park
report under it would land.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.messaging.link import canonical_key
from kiro_crew.session import SessionManager

#: The sub-agent case drives ``SubagentManager.spawn``, which queues on a host
#: short of memory; pin the reading so the verdict is this test's own. The manager
#: it builds opens a task store, which ``close_subagent_managers`` closes.
#: The runtime fabric is on for these: they exercise its learned cap (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures(
    "healthy_host_memory", "close_subagent_managers", "runtime_fabric_on"
)


def _lands(key: str) -> bool:
    """Whether a park report under *key* reaches a held slot."""
    return AGENT_BUDGET.holds(canonical_key(key))


@pytest.fixture
def budget_on(monkeypatch):
    monkeypatch.setattr(AGENT_BUDGET, "_read_free", lambda: 200)
    monkeypatch.setattr(AGENT_BUDGET, "_floor", 0)
    monkeypatch.setattr(AGENT_BUDGET, "_cap_enabled", lambda: True)


@asynccontextmanager
async def _manager(seen: list[tuple[str, bool]]):
    real_factory = KiroCrewConfig().create_provider_factory()

    def factory(session_key=None, agent=None, channel_id=None, **kwargs: Any):
        # The real provider, for the key its runtime session will be created under.
        real = real_factory(session_key=session_key, agent=agent or "")
        handle_key = real._owning_session_key()
        seen.append((handle_key, _lands(handle_key)))
        fake = MagicMock()
        fake.start = MagicMock(side_effect=_done)
        fake.shutdown = MagicMock(side_effect=_done)
        fake.memory_mode = kwargs.get("memory_mode", "persistent")
        fake.is_process_alive = lambda: True
        fake.has_active_turn = lambda: False
        fake.runtime_abort_target = lambda: None
        fake.uses_kiro_identity_store = False
        return fake

    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        yield manager
    finally:
        await manager.close_all()


async def _done(*_a: Any, **_k: Any) -> None:
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        "dashboard:chat-1795948832",  # a dispatched worker's chat turn
        "cron:nightly",  # a cron turn
        "subagent:abc123",  # a dedicated Crew sub-agent
        "taskrunner:run1:step2",  # a task or workflow step on the dedicated path
        "1700000000.123456",  # a legacy bare Slack thread key
    ],
)
async def test_a_provider_backed_session_reports_under_its_slot_s_key(budget_on, key):
    seen: list[tuple[str, bool]] = []
    async with _manager(seen) as manager:
        await manager.get_or_create(key, identity_checked=True)
        manager.release(key)
    assert seen and all(landed for _key, landed in seen), seen
    assert canonical_key(seen[0][0]) == canonical_key(key)


class _Created(Exception):
    """Raised from a fake runtime's create_session once the key is read."""


@pytest.mark.asyncio
async def test_a_workflow_step_on_its_chat_s_process_reports_under_its_slot_s_key(budget_on):
    seen: list[tuple[str, bool]] = []

    async def create_session(**kwargs: Any):
        seen.append((kwargs["session_key"], _lands(kwargs["session_key"])))
        raise _Created

    runtime = SimpleNamespace(create_session=create_session, is_alive=lambda: True)
    async with _manager([]) as manager:
        with (
            patch.object(manager, "_bg_backend_supports_runtime", lambda: True),
            patch(
                "kiro_crew.session_capabilities.prepare_runtime",
                lambda *_a, **_k: SimpleNamespace(revision=None, member=""),
            ),
            pytest.raises(_Created),
        ):
            await manager.open_task_session("dashboard:chat-1", "wf:run1:step3", runtime=runtime)
    assert seen == [("wf:run1:step3", True)]


@pytest.mark.asyncio
async def test_a_crew_sub_agent_on_its_parent_s_process_reports_under_its_slot_s_key(budget_on):
    from test_session_sharing import (
        _cfg_patch,
        _mock_ctx_builder_auto,
        _mock_sessions,
        _wait_until_done,
    )

    from kiro_crew.subagent import SubagentManager

    sessions = _mock_sessions(sharing_eligible=True)
    runtime = await sessions.get_subagent_runtime("dashboard:slot1")
    created = runtime.create_session
    seen: list[tuple[str, bool]] = []

    async def create_session(*args: Any, **kwargs: Any):
        seen.append((kwargs["session_key"], _lands(kwargs["session_key"])))
        return await created(*args, **kwargs)

    runtime.create_session = create_session
    manager = SubagentManager(
        sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
    )
    with (
        _cfg_patch(session_sharing=True),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        info = manager.spawn("test task", parent_session_key="dashboard:slot1")
        assert info is not None
        await _wait_until_done(info)
    assert len(seen) == 1 and seen[0][0].startswith("subagent:") and seen[0][1], seen
