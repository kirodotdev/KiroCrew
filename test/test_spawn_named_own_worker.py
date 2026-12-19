"""A spawn that names the Bot worker its omitted agent resolves to runs that worker.

A Bot's worker runs ``kirocrew-mate-worker``, whose spec lives in the crewmate
folder, not in the agent roster ``_validate_agent`` reads. A spawn from that worker
with no ``agent`` named runs on the worker (``mate_worker.is_own_worker_execution``).
Naming the same agent explicitly is the same spawn, so it takes that same path. A
caller whose omitted agent does not resolve to its Bot's worker is still refused
the name, and every other name is checked against the roster as before.
"""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import execution_context as execution_mod
from kiro_crew import mate_worker
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.subagent import AGENT_NOT_FOUND_CODE, SubagentManager

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

ALPHA_STORE = MemoryStoreRef("member-alpha", "alpha")

#: A Bot's worker: the template selection its hand-off binds, with the Bot's id.
WORKER = ExecutionContext("alpha", ALPHA_STORE, "template", MATE_WORKER_AGENT).with_template(
    MATE_WORKER_AGENT, MATE_WORKER_AGENT
)

#: A plain chat on the shared store.
CHAT = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")

#: A Bot bound to a shared agent: its chat is a member selection, not a worker.
SHARED_MEMBER = ExecutionContext("alpha", ALPHA_STORE, "member", "kiro_default")


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_or_create = AsyncMock(side_effect=RuntimeError("stop before the provider"))
    sessions.release = MagicMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", "kirocrew"))
    sessions.get_approval_policy = MagicMock(return_value="")
    sessions._sessions = {}
    sessions._pool_cwd = ""
    return sessions


def _spawn(parent: ExecutionContext, agent: str, **kwargs):
    manager = SubagentManager(sessions=_sessions(), ctx_builder=None)
    with (
        patch.object(execution_mod, "read_session_execution", return_value=parent),
        patch("kiro_crew.subagent.list_agents", return_value=[]),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        info = manager.spawn("task", parent_session_key="dashboard:chat-1", agent=agent, **kwargs)
    assert info is not None
    return info


def test_a_worker_naming_its_own_agent_spawns_what_omitting_it_spawns():
    omitted = _spawn(WORKER, "")
    named = _spawn(WORKER, MATE_WORKER_AGENT)

    assert omitted.error_code != AGENT_NOT_FOUND_CODE
    assert named.error_code != AGENT_NOT_FOUND_CODE
    assert "not found" not in (named.error or "")
    assert mate_worker.is_own_worker_execution(named.execution_context)
    assert named.execution_context == omitted.execution_context
    # The run takes the omitted-agent path, which loads the worker from the crewmate
    # folder rather than looking its name up in the roster.
    assert named.agent == omitted.agent == ""


@pytest.mark.parametrize("parent", [CHAT, SHARED_MEMBER], ids=["chat", "shared-agent-member"])
def test_the_worker_name_is_refused_where_omitting_it_does_not_reach_the_worker(parent):
    info = _spawn(parent, MATE_WORKER_AGENT)

    assert info.error_code == AGENT_NOT_FOUND_CODE
    assert f"agent {MATE_WORKER_AGENT!r} not found" in (info.error or "")


@pytest.mark.parametrize(
    ("parent", "app"),
    [(WORKER, "notes"), (replace(WORKER, app="notes"), "")],
    ids=["app-caller", "app-owned-worker"],
)
def test_an_app_spawn_keeps_the_worker_name_and_its_ownership_check(parent, app):
    """An app may run only agents it owns; dropping the name would skip that check."""
    info = _spawn(parent, MATE_WORKER_AGENT, app=app)

    assert info.error
    assert not mate_worker.is_own_worker_execution(info.execution_context)


@pytest.mark.parametrize("agent", ["no-such-agent", MATE_CONDUCTOR_AGENT, "alpha"])
def test_a_worker_naming_another_unlisted_agent_is_still_refused(agent):
    info = _spawn(WORKER, agent)

    assert info.error_code == AGENT_NOT_FOUND_CODE
    assert f"agent {agent!r} not found" in (info.error or "")


async def _spawn_async(parent: ExecutionContext, agent: str):
    manager = SubagentManager(sessions=_sessions(), ctx_builder=None)
    with (
        patch.object(execution_mod, "read_session_execution", return_value=parent),
        patch("kiro_crew.subagent.list_agents", return_value=[]),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        info = await manager.spawn_async("task", parent_session_key="dashboard:chat-1", agent=agent)
    assert info is not None
    return info


@pytest.mark.asyncio
async def test_the_event_loop_spawn_of_a_worker_naming_its_agent_is_the_omitted_spawn():
    omitted = await _spawn_async(WORKER, "")
    named = await _spawn_async(WORKER, MATE_WORKER_AGENT)

    assert named.error_code != AGENT_NOT_FOUND_CODE
    assert (named.agent, named.error, named.error_code) == (
        omitted.agent,
        omitted.error,
        omitted.error_code,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", [CHAT, SHARED_MEMBER], ids=["chat", "shared-agent-member"])
async def test_the_event_loop_spawn_still_refuses_the_worker_name_where_omitting_misses_it(
    parent,
):
    """The gate's re-entry reads back the record the named spawn wrote, which for a
    Bot bound to a shared agent has the worker's shape; the name is still refused."""
    info = await _spawn_async(parent, MATE_WORKER_AGENT)

    assert info.error_code == AGENT_NOT_FOUND_CODE
    assert f"agent {MATE_WORKER_AGENT!r} not found" in (info.error or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("parent", "admitted"),
    [(WORKER, True), (CHAT, False), (SHARED_MEMBER, False)],
    ids=["worker", "chat", "shared-agent-member"],
)
async def test_a_supplied_parent_execution_decides_the_name_as_the_record_does(parent, admitted):
    """``/api/spawn`` hands the gate the parent's own execution, marked as such."""
    manager = SubagentManager(sessions=_sessions(), ctx_builder=None)
    with (
        patch("kiro_crew.subagent.list_agents", return_value=[]),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        info = await manager.spawn_async(
            "task",
            parent_session_key="dashboard:chat-1",
            agent=MATE_WORKER_AGENT,
            _execution_context=parent.to_record(),
            _execution_is_parent=True,
        )
    assert info is not None

    assert (info.error_code != AGENT_NOT_FOUND_CODE) is admitted


@pytest.mark.parametrize("parent", [WORKER, SHARED_MEMBER], ids=["worker", "shared-agent-member"])
def test_a_supplied_child_record_never_drops_the_worker_name(parent):
    """A re-entry's record is the child an earlier pass wrote, already in the worker's
    shape when that pass kept the name, so the name is checked against the roster."""
    child = parent.with_template(MATE_WORKER_AGENT, MATE_WORKER_AGENT)

    info = _spawn(parent, MATE_WORKER_AGENT, _execution_context=child.to_record())

    assert info.error_code == AGENT_NOT_FOUND_CODE


@pytest.mark.parametrize(
    ("parent", "admitted"),
    [(WORKER, True), (SHARED_MEMBER, False)],
    ids=["worker", "shared-agent-member"],
)
def test_the_sync_spawn_of_a_supplied_parent_execution_decides_as_the_record_does(parent, admitted):
    info = _spawn(
        parent,
        MATE_WORKER_AGENT,
        _execution_context=parent.to_record(),
        _execution_is_parent=True,
    )

    assert (info.error_code != AGENT_NOT_FOUND_CODE) is admitted
