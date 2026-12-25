"""A narrowed workflow or task step is told what it was not given, and so is its starter.

Pinned here: the one block builder (``context_assembly.worker_mcp``) renders the
not-given block for a step on the default agent, whose turn names no agent (a task
step passes ``None``, a workflow step ``""``); both step paths reach it through
``build_message``; and the ``workflow_run`` and ``task_run`` replies name what the
run's steps are left without, shown as ``shown_names`` allows and the rest counted.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _body,
    _request,
    _runner,
    _state,
    _stub_sel,
)

from kiro_crew import worker_mcp_selection as sel
from kiro_crew.context import ContextBuilder
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.memory import MemoryStore

# The route tests start runs; a new install starts with Task Runner off.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "ample_host_resources", "task_runner_on")

DEFAULT = "kirocrew"


def _spec(name: str = DEFAULT) -> dict:
    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-cron")}
    servers.update(slack={"command": "slack-mcp"}, **{"bad<name>": {"command": "x"}})
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


@pytest.fixture
def step_world(monkeypatch):
    """A bare step's record on every step key, and the spec dispatch reads."""
    from kiro_crew import mate_worker, mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec

    monkeypatch.setattr(sel, "session_scope", lambda key: ((), True))
    monkeypatch.setattr(sel, "session_template", lambda key: DEFAULT)
    monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec(agent)
    )
    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())
    monkeypatch.setattr(mate_worker, "subagent_start_backend", lambda c, e, b: "kas")


@pytest.fixture
def builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))


@pytest.mark.parametrize(
    ("key", "agent"),
    [("taskrunner:t1:task0", None), ("wf-worker:r1:abc", ""), ("taskrunner:t1:task0", DEFAULT)],
    ids=["task-step-default", "workflow-step-default", "task-step-named-default"],
)
def test_a_default_agent_step_is_told_what_it_was_not_given(step_world, builder, key, agent):
    from kiro_crew.context_assembly import worker_mcp

    block = worker_mcp.turn_block(builder, key, agent, "", rebuilt=True)

    assert block.startswith("[WORKER MCP] These MCP servers were not given to this step")
    assert "slack" in block and "kirocrew-core" in block and "bad<name>" not in block
    assert sel.HOW_TO_ASK_IN_REPLY in block


@pytest.mark.parametrize(
    ("key", "agent"),
    [("taskrunner:t1:task0", None), ("wf-worker:r1:abc", "")],
    ids=["task-step", "workflow-step"],
)
def test_both_step_paths_carry_it_in_the_built_turn(step_world, builder, key, agent):
    """``task_executor`` and ``WorkflowScope.prompt`` both build a step's turn with
    ``build_message(interactive=False, agent=agent or None / "")``."""
    full, _ = builder.build_message(
        "do the step", is_new_session=True, session_key=key, agent=agent, interactive=False
    )

    assert "[WORKER MCP] These MCP servers were not given to this step" in full


@pytest.mark.usefixtures("runtime_fabric_on")  # a step's own MCP scope is the fabric's
def test_a_workflow_steps_prompt_goes_through_the_builder(step_world, builder, monkeypatch):
    """The workflow step path itself: ``WorkflowScope.prompt`` on a real builder."""
    from kiro_crew import workflow_memory, workflow_memory_fabric

    monkeypatch.setattr(workflow_memory_fabric, "bind_step", lambda *a, **kw: None)
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", DEFAULT)
    scope = workflow_memory.WorkflowScope("r1", "default", "", execution_context=record)
    key = scope.worker_key("named:s")

    async def go():
        return await scope.prompt(
            builder, key, "do the step", is_new=True, agent="", cwd=None, provider=None
        )

    assert "[WORKER MCP] These MCP servers were not given to this step" in asyncio.run(go())


# ── the starter's reply ──


def test_a_runs_receipt_names_what_its_default_steps_lack(step_world):
    from kiro_crew import automated_mcp_scope as scope

    record = ExecutionContext(None, MemoryStoreRef("default"), "template", DEFAULT)

    keys = asyncio.run(scope.run_reply_keys(record, ["slack"]))

    assert keys == {
        "mcp_servers_left_out": ["kirocrew-core", "kirocrew-cron"],
        "mcp_servers_left_out_more": 1,
    }
    line = sel.step_receipt_line(keys, "ctx.agent(mcp_servers=[...])")
    assert "kirocrew-core, kirocrew-cron and 1 more" in line and "bad<name>" not in line


def test_a_receipt_that_cannot_be_read_never_fails_the_started_runs_reply(monkeypatch):
    from kiro_crew import automated_mcp_scope as scope

    def boom(*_a, **_kw):
        raise RuntimeError("spec unreadable")

    monkeypatch.setattr(scope, "step_receipt", boom)
    assert asyncio.run(scope.run_reply_keys(object(), None)) == {}


@pytest.mark.asyncio
async def test_the_task_route_reply_carries_the_receipt(tmp_path, monkeypatch):
    from kiro_crew import automated_mcp_scope as scope

    told = {"mcp_servers_left_out": ["slack"]}
    monkeypatch.setattr(scope, "step_receipt", lambda execution, names, **kw: told)
    runner = _runner(tmp_path)

    resp = await api_taskrunner_start_call(runner, {"spec": "__inline__:# t", "source": "mcp"})

    assert resp.status == 200 and _body(resp)["mcp_servers_left_out"] == ["slack"]


@pytest.mark.asyncio
async def test_a_task_started_with_named_servers_gets_its_receipt(step_world, tmp_path):
    """The route parses ``mcp_servers`` once; the receipt reads that list, not a
    tuple ``sel.parse`` would refuse."""
    body = {"spec": "__inline__:# t", "source": "mcp", "mcp_servers": ["slack"]}

    resp = await api_taskrunner_start_call(_runner(tmp_path), body)

    assert resp.status == 200
    assert _body(resp)["mcp_servers_left_out"] == ["kirocrew-core", "kirocrew-cron"]


async def api_taskrunner_start_call(runner, body):
    from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_start

    return await api_taskrunner_start(_request(_state(runner), json_body=body))


@pytest.mark.parametrize("tool", ["task_run", "workflow_run"])
def test_the_tools_print_the_receipt(monkeypatch, tool):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import control, workflows

    reply = {"ok": True, "task_id": "t1", "run_id": "wf_1", "mcp_servers_left_out": ["slack"]}
    monkeypatch.setattr(mcp_core, "_post", lambda *a, **kw: reply)
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:c")
    monkeypatch.setattr(workflows, "_workflow_identity", lambda: ("dashboard:c", ""))
    if tool == "task_run":
        text = control.task_run("task_run", {"spec": "do it", "name": "n"})
    else:
        text = workflows.workflow_run("workflow_run", {"source": "async def main(ctx): pass"})

    assert "MCP servers its steps are not given: slack" in str(text)


def test_the_receipt_reads_the_folder_the_run_starts_in(tmp_path):
    """The run strips the workspace it was given before it uses it."""
    from types import SimpleNamespace

    from kiro_crew.automated_mcp_scope import run_dir

    runner = SimpleNamespace(_workspace_dir="", _work_dir=tmp_path / "runs")
    assert run_dir(runner, f"{tmp_path} ", "s.md") == str(tmp_path)
    assert run_dir(runner, " ", "s.md") == str(tmp_path / "runs" / "s")
