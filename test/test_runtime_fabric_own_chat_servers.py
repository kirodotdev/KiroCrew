"""With the Runtime Fabric on, a person's own chat's sub-agents and workflow steps keep
every MCP server, as on main; one a worker, a cron run or a Bot starts stays narrow.

The person's own chat is main's own test (``own_agents_keep_their_servers``: the
person's dashboard chat on the default agent) on a record no start narrowed
(``automated_mcp_scope.person_own_chat``).
"""

from __future__ import annotations

import asyncio
from test.test_spawn_mcp_scope import _execution, _scope, start_on  # noqa: F401

import pytest

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OWN = "dashboard:chat-1"


def _spawn(execution, caller):
    from kiro_crew.dashboard import spawn_mcp_scope as route

    return asyncio.run(
        route.spawn_mcp_scope(None, execution, agent="", backend=None, cwd="", caller=caller)
    )


def test_a_persons_own_chat_sub_agent_keeps_every_server(start_on):  # noqa: F811
    execution = _execution()
    scoped, receipt, refusal = _spawn(execution, OWN)
    assert (scoped, receipt, refusal) == (execution, {}, None)
    assert scoped.mcp_selection is None


@pytest.mark.parametrize(
    "caller, selection",
    [
        (OWN, ()),  # a worker: its own record is narrowed
        ("cron:nightly", None),
        ("slack:C1:1700000000.0001", None),  # a Bot's channel conversation
        ("", None),  # parent_session not the calling session
    ],
    ids=["worker", "cron", "bot", "not-the-caller"],
)
def test_any_other_callers_sub_agent_stays_narrow(start_on, caller, selection):  # noqa: F811
    scoped, _receipt, refusal = _spawn(_execution(selection=selection), caller)
    assert refusal is None
    assert scoped.mcp_selection is not None


def _bind(monkeypatch, origin, selection=None):
    from kiro_crew import automated_mcp_scope, workflow_memory, workflow_memory_fabric

    bound, scoped = [], []
    monkeypatch.setattr(workflow_memory, "bind_session_execution", lambda k, e: bound.append(e))

    def step_execution(execution, names, **kw):
        scoped.append(execution)
        return "narrowed"

    monkeypatch.setattr(automated_mcp_scope, "step_execution", step_execution)
    execution = _execution(selection=selection)
    workflow_memory_fabric.bind_step("wf-worker:r:1", execution, "", None, None, origin=origin)
    return execution, bound, scoped


def test_a_step_of_a_run_a_person_started_keeps_the_runs_servers(monkeypatch):
    execution, bound, scoped = _bind(monkeypatch, OWN)
    assert (bound, scoped) == ([execution], [])


@pytest.mark.parametrize(
    "origin, selection", [(OWN, ()), ("cron:nightly", None)], ids=["worker", "cron"]
)
def test_a_step_of_a_run_a_worker_or_cron_started_is_scoped(monkeypatch, origin, selection):
    execution, bound, scoped = _bind(monkeypatch, origin, selection)
    assert (bound, scoped) == (["narrowed"], [execution])


def test_off_a_spawn_is_main_whoever_calls(start_on, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    execution = _execution(selection=())
    assert _spawn(execution, OWN) == (execution, {}, None)
