"""The step routes carry ``mcp_servers`` exactly, and refuse what is not a list.

Pinned here, at the routes: ``POST /api/taskrunner`` forwards a named list to
``start_background`` and refuses a non-list ``invalid_field_type`` before anything
starts, as the spawn routes do; ``ctx.agent(mcp_servers=...)`` refuses a string
instead of reading it as its letters.
"""

from __future__ import annotations

import asyncio

import pytest
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _body,
    _request,
    _runner,
    _state,
    _stub_sel,
)

from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_start

# These tests start runs; a new install starts with Task Runner off.
pytestmark = pytest.mark.usefixtures("task_runner_on")


@pytest.mark.asyncio
async def test_the_task_route_forwards_a_named_list(tmp_path, runtime_fabric_on):
    runner = _runner(tmp_path)

    resp = await api_taskrunner_start(
        _request(_state(runner), json_body={"spec": "__inline__:# t", "mcp_servers": ["slack"]})
    )

    assert resp.status == 200
    assert runner.start_background.await_args.kwargs["mcp_servers"] == ["slack"]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["slack", {"slack": True}, [""], ["x" * 129]])
async def test_the_task_route_refuses_what_is_not_a_list_of_names(tmp_path, raw, runtime_fabric_on):
    runner = _runner(tmp_path)

    resp = await api_taskrunner_start(
        _request(_state(runner), json_body={"spec": "__inline__:# t", "mcp_servers": raw})
    )

    assert resp.status == 400 and _body(resp)["code"] == "invalid_field_type"
    runner.start_background.assert_not_awaited()


def test_ctx_agent_refuses_a_string(runtime_fabric_on):
    from kiro_crew.workflows.runner import WorkflowRunner

    seen: list[dict] = []

    async def agent_fn(prompt, opts):
        seen.append(opts)
        return "ok"

    script = "\n".join(
        [
            'META = {"name": "mcp"}',
            "async def workflow(ctx):",
            "    try:",
            "        await ctx.agent('a', mcp_servers='slack')",
            "    except Exception as exc:",
            "        return 'refused: ' + str(exc)",
            "    return 'ran'",
            "",
        ]
    )
    result = asyncio.run(
        WorkflowRunner(agent_fn=agent_fn).run(script, run_id="wf_s", now="2026-01-01T00:00:00Z")
    )

    assert seen == []
    assert "refused: mcp_servers must be a list" in str(result)


# ── who a task run's default applies to ──


def _task_runner(tmp_path):
    from unittest.mock import MagicMock

    from kiro_crew.taskrunner import TaskRunner

    sessions = MagicMock()
    sessions.admission_closed = False
    return TaskRunner(sessions=sessions, work_dir=tmp_path, auto_test=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "names", "scoped"),
    [
        ("mcp", None, True),
        ("cron", None, False),
        ("cron", ["slack"], True),
        ("chat", None, False),
        ("dashboard", None, False),
        ("", None, False),
        ("dashboard", ["slack"], True),
    ],
    ids=[
        "task_run-tool",
        "cron-turn",
        "cron-turn-named",
        "slash-task-run",
        "tasks-page",
        "unnamed",
        "named",
    ],
)
async def test_only_a_run_an_agent_starts_or_that_names_servers_takes_the_step_default(
    tmp_path, monkeypatch, source, names, scoped, runtime_fabric_on
):
    from kiro_crew import automated_mcp_scope

    calls: list[object] = []

    def step_execution(execution, mcp_servers, **_kw):
        calls.append(mcp_servers)
        return execution

    monkeypatch.setattr(automated_mcp_scope, "step_execution", step_execution)
    runner = _task_runner(tmp_path)

    async def fake_run(_spec_path, *, task_id, **_kwargs):
        return None

    monkeypatch.setattr(runner, "run", fake_run)
    spec = tmp_path / "spec.md"
    spec.write_text("# Step 1\nsearch the code", encoding="utf-8")

    await runner.start_background(spec, source=source, mcp_servers=names)

    assert calls == ([names] if scoped else [])


@pytest.mark.asyncio
async def test_a_task_runs_names_are_checked_in_its_workspace_override(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """A run's steps start in its workspace dir, else the configured one, else the
    runner's own folder for the spec: the names are checked against that dir's spec."""
    from kiro_crew import automated_mcp_scope

    dirs: list[object] = []

    def step_execution(execution, mcp_servers, **kw):
        dirs.append(kw.get("cwd"))
        return execution

    monkeypatch.setattr(automated_mcp_scope, "step_execution", step_execution)
    runner = _task_runner(tmp_path)

    async def fake_run(_spec_path, *, task_id, **_kwargs):
        return None

    monkeypatch.setattr(runner, "run", fake_run)
    spec = tmp_path / "spec.md"
    spec.write_text("# Step 1\nsearch the code", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()

    await runner.start_background(
        spec, source="mcp", mcp_servers=["slack"], workspace_dir=str(repo)
    )
    await runner.start_background(spec, source="mcp", mcp_servers=["slack"])
    configured = tmp_path / "configured"
    configured.mkdir()

    def adopt(*_args):
        runner._workspace_dir = str(configured)

    async def sized():
        return (None, 1)

    monkeypatch.setattr(runner, "_live_config_with_cap", sized)
    monkeypatch.setattr(runner, "_refresh_from_config", adopt)
    await runner.start_background(spec, source="mcp", mcp_servers=["slack"])

    assert dirs == [str(repo.resolve()), str(tmp_path / "spec"), str(configured)]


@pytest.mark.asyncio
async def test_a_task_runs_reply_reads_the_same_folder(tmp_path, monkeypatch, runtime_fabric_on):
    """What the reply says is left out is read from the folder the steps start in."""
    from kiro_crew import automated_mcp_scope as scope

    dirs: list[object] = []

    def step_scope(_execution, _names, _agent, _backend, cwd):
        dirs.append(cwd)
        return None, {}

    monkeypatch.setattr(scope, "_step_scope", step_scope)
    runner = _task_runner(tmp_path)
    await scope.run_reply_keys(
        object(), ["slack"], cwd=lambda: scope.run_dir(runner, "", "/specs/plan.md")
    )
    assert dirs == [str(tmp_path / "plan")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source,names", [("task_run", None), ("dashboard", ["slack"])], ids=["tool", "named"]
)
async def test_with_the_fabric_off_no_run_takes_the_step_default(
    tmp_path, monkeypatch, source, names
):
    """Off, ``start_background(mcp_servers=)`` builds main's execution: no step scope."""
    from kiro_crew import automated_mcp_scope

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    calls: list[object] = []

    def step_execution(execution, mcp_servers, **_kw):
        calls.append(mcp_servers)
        return execution

    monkeypatch.setattr(automated_mcp_scope, "step_execution", step_execution)
    runner = _task_runner(tmp_path)

    async def fake_run(_spec_path, *, task_id, **_kwargs):
        return None

    monkeypatch.setattr(runner, "run", fake_run)
    spec = tmp_path / "spec.md"
    spec.write_text("# Step 1\nsearch the code", encoding="utf-8")

    await runner.start_background(spec, source=source, mcp_servers=names)

    assert calls == []


@pytest.mark.asyncio
async def test_a_person_started_task_reply_names_nothing_left_out(
    tmp_path, monkeypatch, runtime_fabric_on
):
    from kiro_crew import automated_mcp_scope

    monkeypatch.setattr(
        automated_mcp_scope, "step_receipt", lambda *a, **kw: {"mcp_servers_left_out": ["slack"]}
    )
    runner = _runner(tmp_path)

    person = await api_taskrunner_start(
        _request(_state(runner), json_body={"spec": "__inline__:# t", "source": "dashboard"})
    )
    agent = await api_taskrunner_start(
        _request(_state(runner), json_body={"spec": "__inline__:# t", "source": "mcp"})
    )

    assert "mcp_servers_left_out" not in _body(person)
    assert _body(agent)["mcp_servers_left_out"] == ["slack"]


@pytest.mark.asyncio
async def test_the_task_route_names_a_stale_derived_mirror(tmp_path, runtime_fabric_on):
    """H3: a named list on a stale mirror is a 400 worker_spec_stale, not a bare error."""
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.agent import DerivedSpecStale

    runner = _runner(tmp_path)
    runner.start_background.side_effect = DerivedSpecStale("mirror out of date")

    resp = await api_taskrunner_start(
        _request(_state(runner), json_body={"spec": "__inline__:# t", "mcp_servers": ["slack"]})
    )

    assert resp.status == 400 and _body(resp)["code"] == sel.STALE_CODE


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [["slack"], "slack", {"slack": True}, [""]])
async def test_the_task_route_ignores_mcp_servers_with_the_fabric_off(tmp_path, raw, monkeypatch):
    """Off, the route ignores the field, as main does: no refusal, nothing forwarded."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    runner = _runner(tmp_path)

    resp = await api_taskrunner_start(
        _request(_state(runner), json_body={"spec": "__inline__:# t", "mcp_servers": raw})
    )

    assert resp.status == 200
    assert runner.start_background.await_args.kwargs.get("mcp_servers") is None


@pytest.mark.parametrize("value", [["x"], [], "x", ("x",)], ids=["list", "empty", "str", "tuple"])
def test_ctx_agent_refuses_the_keyword_as_main_does_with_the_fabric_off(monkeypatch, value):
    """Off, ``ctx.agent(mcp_servers=...)`` raises the TypeError main's signature raises,
    before the call counts against the budget."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.workflows.runner import _RunContext

    class _RunContextOnMain:  # main's signature: no ``mcp_servers``
        async def agent(self, prompt, *, label=None):
            return None

    with pytest.raises(TypeError) as on_main:
        asyncio.run(_RunContextOnMain().agent("p", mcp_servers=value))
    ctx = object.__new__(_RunContext)
    with pytest.raises(TypeError) as off:
        asyncio.run(ctx.agent("p", mcp_servers=value))
    mains = str(on_main.value).rsplit("<locals>.", 1)[-1]  # a class at module level
    assert str(off.value) == mains.replace("_RunContextOnMain", "_RunContext")
