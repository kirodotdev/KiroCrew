"""Workflow and task-runner steps: a step carries only the MCP servers it is named.

Pinned here: on the default agent a step with nothing named carries no MCP server,
Kiro Crew's own included; a named one is kept; a step never has more than its run's
caller; a named agent's step is unchanged; a step's record survives the turn's own
re-bind; a step with no server declares none, so the unattended 30-second hold has
nothing to wait for; ``ctx.agent``, ``workflow_run`` and ``task_run`` carry the
argument and say to name servers.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import automated_mcp_scope as scope
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DEFAULT = "kirocrew"
NAMED = "my-reviewer"


def _spec(name: str = DEFAULT) -> dict:
    servers = {n: {"command": n} for n in ("kirocrew-core", "kirocrew-cron")}
    servers.update(slack={"command": "slack-mcp"}, puppeteer={"command": "npx"})
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


def _execution(template=DEFAULT, selection=None, bare=False) -> ExecutionContext:
    return ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        template,
        mcp_selection=selection,
        mcp_bare=bare,
    )


@pytest.fixture(autouse=True)
def start_on(_floor_monkeypatch):
    from kiro_crew import mate_worker, mcp_cleanup
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.config import loader

    _floor_monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: None))
    _floor_monkeypatch.setattr(
        mate_worker, "subagent_start_backend", lambda c, e, b: ACP_BACKEND_KAS
    )
    _floor_monkeypatch.setattr(
        worker_session_spec, "worker_session_spec", lambda agent, backend, cwd=None: _spec(agent)
    )
    _floor_monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())


def test_a_default_agent_step_carries_nothing():
    step = scope.step_execution(_execution(), None)

    assert (step.mcp_selection, step.mcp_bare) == ((), True)
    narrowed = sel.narrowed_spec(_spec(), step.mcp_selection, step.mcp_bare)
    assert all(e.get("disabled") for e in narrowed["mcpServers"].values())


def test_a_named_server_kirocrew_core_included_is_kept():
    step = scope.step_execution(_execution(), ["kirocrew-core", "slack"])

    assert step.mcp_selection == ("kirocrew-core", "slack") and step.mcp_bare is True


def test_a_narrowed_callers_step_never_has_more():
    caller = _execution(selection=("slack",))

    assert scope.step_execution(caller, None).mcp_selection == ()
    with pytest.raises(sel.SelectionRefused):
        scope.step_execution(caller, ["puppeteer"])


def test_a_named_agents_step_and_a_steps_own_record_are_unchanged():
    named = _execution(NAMED)
    bare = _execution(selection=("slack",), bare=True)

    assert scope.step_execution(named, None, agent=NAMED) is named
    assert scope.step_execution(_execution(), None, agent=NAMED).mcp_selection is None
    assert scope.step_execution(bare, None) is bare


def test_the_workflow_step_binds_its_record_and_the_turn_rebind_keeps_it(monkeypatch):
    from kiro_crew import execution_context, workflow_memory

    table: dict[str, ExecutionContext] = {}
    monkeypatch.setattr(
        workflow_memory, "bind_session_execution", lambda k, e, **_: table.update({k: e})
    )
    monkeypatch.setattr(execution_context, "read_session_execution", lambda k, **_: table.get(k))
    run = workflow_memory.WorkflowScope(
        "r1", "default", "dashboard:p", execution_context=_execution()
    )
    key = run.worker_key("step")

    asyncio.run(run.prepare(SimpleNamespace(), key, step_agent=""))
    assert (table[key].mcp_selection, table[key].mcp_bare) == ((), True)
    asyncio.run(run.prepare(SimpleNamespace(), key))
    assert table[key].mcp_bare is True
    asyncio.run(run.prepare(SimpleNamespace(), "wf-author:r1:a0"))
    assert table["wf-author:r1:a0"].mcp_selection is None


def test_a_step_with_no_server_skips_the_unattended_hold(monkeypatch):
    """The 30-second hold waits only for declared servers; a bare step declares none."""
    from kiro_crew.acp import session_handle_mcp
    from kiro_crew.acp.kas_settings_mcp import declared_servers

    waited: list[tuple[str, ...]] = []

    async def drain(handle, names, timeout):
        waited.append(tuple(names))

    monkeypatch.setattr(session_handle_mcp, "_drain_until_reported", drain)
    bare = sel.narrowed_spec(_spec(), (), True)
    full = _spec()
    for spec in (bare, full):
        report = SimpleNamespace(
            declared=tuple(declared_servers(spec, scope_muted=frozenset())),
            declared_not_ready=lambda: (),
        )
        asyncio.run(
            session_handle_mcp.wait_for_declared_mcp(SimpleNamespace(_mcp_report=report), 30.0)
        )

    assert waited == [(), ("kirocrew-core", "kirocrew-cron", "slack", "puppeteer")]


# ── the starting model is told ─────────────────────────────────────────


def test_ctx_agent_passes_the_list_to_the_step(monkeypatch):
    from kiro_crew.workflows.runner import WorkflowRunner

    seen: list[dict] = []

    async def agent_fn(prompt, opts):
        seen.append(opts)
        return "ok"

    script = "\n".join(
        [
            'META = {"name": "mcp"}',
            "async def workflow(ctx):",
            "    await ctx.agent('a', mcp_servers=['slack'])",
            "    return await ctx.agent('b')",
            "",
        ]
    )
    asyncio.run(
        WorkflowRunner(agent_fn=agent_fn).run(script, run_id="wf_m", now="2026-01-01T00:00:00Z")
    )

    assert seen[0]["mcp_servers"] == ["slack"] and "mcp_servers" not in seen[1]


def test_workflow_run_and_task_run_say_to_name_servers():
    from kiro_crew.mcp_tools.catalog.workflows import schemas as workflow_schemas
    from kiro_crew.mcp_tools.control_parts.schemas import schemas
    from kiro_crew.validation import validate_tool_args
    from kiro_crew.validation_parts.core_agent_schemas import TASK_RUN_SCHEMA

    wf = next(t for t in workflow_schemas() if t["name"] == "workflow_run")
    task = next(t for t in schemas(names_only=True) if t["name"] == "task_run")

    assert "mcp_servers" in wf["description"]
    assert "mcp_servers" in task["description"]
    # The step default holds on kas only, and never for a Bot's run (``start_default``).
    for tool in (wf, task):
        assert "on kas a default-agent step carries no MCP server it was not named" in (
            tool["description"]
        )
    assert wf["description"].endswith(", unless it is a Bot's run.")
    # A cron turn's task keeps its agent's servers (``AGENT_TASK_SOURCES``).
    assert task["description"].endswith(", unless it is a Bot's run or a cron turn starts it.")
    assert task["inputSchema"]["properties"]["mcp_servers"]["type"] == "array"
    assert validate_tool_args({"spec": "x", "mcp_servers": ["a"]}, TASK_RUN_SCHEMA)[
        "mcp_servers"
    ] == ["a"]


def test_task_run_forwards_the_list(monkeypatch, tmp_path):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import control

    posted: list[dict] = []
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:p")
    monkeypatch.setattr(
        mcp_core, "_post", lambda path, body, **_: posted.append(body) or {"task_id": "t1"}
    )

    spec = tmp_path / "s.md"
    spec.write_text("- [ ] one step")
    control.task_run("task_run", {"spec": str(spec), "mcp_servers": ["slack"]})
    control.task_run("task_run", {"spec": str(spec)})

    assert posted[0]["mcp_servers"] == ["slack"] and "mcp_servers" not in posted[1]


def _named_session_calls(first, second):
    """Two ``ctx.agent(session="s")`` calls on the real record writer: the record
    after each, and what the second call raised (``None`` for nothing)."""
    from kiro_crew import workflow_memory
    from kiro_crew.execution_context import read_session_execution

    run = workflow_memory.WorkflowScope(
        "r1", "default", "dashboard:p", execution_context=_execution()
    )
    key = run.worker_key("named:s")

    async def go():
        await run.prepare(SimpleNamespace(), key, step_agent="", mcp_servers=first, session="s")
        after_first = read_session_execution(key)
        raised = None
        try:
            await run.prepare(
                SimpleNamespace(), key, step_agent="", mcp_servers=second, session="s"
            )
        except sel.SelectionRefused as exc:
            raised = exc
        return after_first, read_session_execution(key), raised

    return asyncio.run(go())


@pytest.mark.parametrize(
    ("first", "second"),
    [(["slack"], None), (None, None), (["slack"], ["slack"])],
    ids=["named-then-omitted", "omitted-twice", "same-list-twice"],
)
def test_a_named_sessions_servers_are_set_on_its_first_call(first, second):
    after_first, after_second, raised = _named_session_calls(first, second)

    assert raised is None
    assert after_second == after_first
    assert after_first.mcp_selection == tuple(first or ()) and after_first.mcp_bare is True


@pytest.mark.parametrize(
    ("first", "second"),
    [(None, ["slack"]), (["slack"], ["puppeteer"]), (["slack"], [])],
    ids=["omitted-then-named", "another-list", "narrower-list"],
)
def test_a_later_call_with_another_list_is_refused_and_names_the_session(first, second):
    after_first, after_second, raised = _named_session_calls(first, second)

    assert raised is not None and raised.code == sel.FIXED_CODE
    assert "'s'" in str(raised) and "first call" in str(raised)
    assert after_second == after_first


def test_a_later_call_from_another_dir_keeps_the_first_calls_servers(_floor_monkeypatch):
    """The names are checked once, in the first call's dir: a later call with the same
    list from a dir whose spec lacks one of them is the same session, not refused."""
    from kiro_crew import workflow_memory
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.execution_context import read_session_execution

    def _spec_in(agent, backend, cwd=None):
        spec = _spec(agent)
        if cwd == "/other":
            del spec["mcpServers"]["slack"]
        return spec

    _floor_monkeypatch.setattr(worker_session_spec, "worker_session_spec", _spec_in)
    run = workflow_memory.WorkflowScope(
        "r1", "default", "dashboard:p", execution_context=_execution()
    )
    key = run.worker_key("named:s")

    async def go(cwd):
        await run.prepare(
            SimpleNamespace(), key, step_agent="", mcp_servers=["slack"], session="s", cwd=cwd
        )
        return read_session_execution(key)

    first = asyncio.run(go("/first"))
    assert asyncio.run(go("/other")) == first and first.mcp_selection == ("slack",)


def _step_then_turn(step_agent, names, *, session=None, again=False):
    """A step's prepare, then ``WorkflowScope.prompt``'s own prepare (no step agent),
    on the real record writer: the record the session ends with."""
    from kiro_crew import workflow_memory
    from kiro_crew.execution_context import read_session_execution

    run = workflow_memory.WorkflowScope(
        "r2", "default", "dashboard:p", execution_context=_execution()
    )
    key = run.worker_key(f"named:{session}" if session else "call:0")

    async def go():
        await run.prepare(
            SimpleNamespace(), key, step_agent=step_agent, mcp_servers=names, session=session
        )
        await run.prepare(SimpleNamespace(), key)
        if again:
            await run.prepare(
                SimpleNamespace(), key, step_agent=step_agent, mcp_servers=None, session=session
            )
            await run.prepare(SimpleNamespace(), key)
        return read_session_execution(key)

    return asyncio.run(go())


@pytest.mark.parametrize(
    ("step_agent", "names", "selection", "bare"),
    [
        (NAMED, ["slack"], ("slack",), False),
        ("", ["slack"], ("slack",), True),
        (NAMED, None, None, False),
    ],
    ids=["named-agent-with-a-list", "default-agent-with-a-list", "named-agent-without-a-list"],
)
def test_the_turns_own_prepare_keeps_the_steps_record(step_agent, names, selection, bare):
    """H1: ``prompt`` prepares the session again with no step agent; it never replaces
    the record the step's own prepare bound with the run's wider one."""
    record = _step_then_turn(step_agent, names)

    assert record.mcp_selection == selection and record.mcp_bare is bare


def test_a_named_sessions_second_call_keeps_its_record_through_both_prepares():
    record = _step_then_turn(NAMED, ["slack"], session="s", again=True)

    assert record.mcp_selection == ("slack",)


def test_a_session_of_another_store_still_raises():
    from kiro_crew import workflow_memory
    from kiro_crew.execution_context import bind_session_execution
    from kiro_crew.memory_stores import UnknownMemoryStore

    run = workflow_memory.WorkflowScope(
        "r3", "default", "dashboard:p", execution_context=_execution()
    )
    key = run.worker_key("call:0")
    other = ExecutionContext(
        "alpha", MemoryStoreRef("alpha", "alpha"), "member", DEFAULT, selection_name="alpha"
    )
    bind_session_execution(key, other)

    with pytest.raises((UnknownMemoryStore, ValueError)):
        asyncio.run(run.prepare(SimpleNamespace(), key))


def test_a_steps_names_are_checked_against_the_spec_of_the_dir_it_starts_in(monkeypatch):
    """A step that starts in a checkout runs that checkout's spec, so a server only
    that spec declares is one it may name (``read_child_spec`` reads its ``cwd``)."""
    from kiro_crew import execution_context, workflow_memory
    from kiro_crew.agent_sdk import worker_session_spec
    from kiro_crew.workflow_memory_fabric import prepare_step

    def spec_in(agent, backend, cwd=None):
        spec = _spec(agent)
        if cwd == "/repo":
            spec["mcpServers"]["repo-only"] = {"command": "repo-mcp"}
            spec["tools"].append("@repo-only")
        return spec

    monkeypatch.setattr(worker_session_spec, "worker_session_spec", spec_in)
    table: dict[str, ExecutionContext] = {}
    monkeypatch.setattr(
        workflow_memory, "bind_session_execution", lambda k, e, **_: table.update({k: e})
    )
    monkeypatch.setattr(execution_context, "read_session_execution", lambda k, **_: table.get(k))
    run = workflow_memory.WorkflowScope(
        "r1", "default", "dashboard:p", execution_context=_execution()
    )
    key = run.worker_key("step")

    opts = {"mcp_servers": ["repo-only"]}
    asyncio.run(prepare_step(run, SimpleNamespace(), key, opts, None, {}, None, cwd="/repo"))

    assert table[key].mcp_selection == ("repo-only",)


@pytest.mark.parametrize(
    ("source", "names", "kept"),
    [("cron", None, None), ("cron", ["slack"], ("slack",)), ("mcp", None, ())],
    ids=["cron", "cron-named", "agent-call"],
)
def test_rf_row_50_a_cron_started_task_has_the_servers_main_gives(source, names, kept):
    """Nobody is there to name what a scheduled run's step turns out to miss."""
    execution = _execution()
    if scope.scopes_task_run(source, names):
        execution = scope.step_execution(execution, names)
    assert execution.mcp_selection == kept
