"""``agent.subagent_memory``: whether a child the model starts gets the user's memory.

Three doors start a child for an agent: the ``spawn_run`` / ``spawn_sub_agents``
tools, a workflow ``ctx.agent()`` node and the ``task_run`` tool. When the call
leaves memory unset the setting decides: ``full`` (default) loads the memory group
as always, ``shadow`` loads it and logs each memory block's size, ``withhold``
drops it. A call that asks for memory always gets it, and a spawn or task a person
starts, a crew delegation and the lessons and project groups are not changed.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _request,
    _runner,
    _state,
    _stub_sel,
)
from test_background_loops_compaction_reinjection import (
    _task_ctx,
    _task_provider,
    _task_sessions,
)
from test_spawn_light_lean_context import _tool
from test_subagent_context_group_boundary import _posted
from test_subagent_context_group_plumbing import _mgr
from test_workflows_agent_exec import FakeSessions
from test_workflows_agent_pool import _fake_stream, _FakeSessions

from kiro_crew.config.loader import AgentConfig
from kiro_crew.context_assembly import inclusion
from kiro_crew.context_assembly.inclusion import (
    CHILD_GROUPS_WITHOUT_MEMORY,
    CONTEXT_GROUP_LESSONS,
    CONTEXT_GROUP_MEMORY,
    _build_context_scope_section,
    log_memory_shadow,
)
from kiro_crew.workflow_memory import WorkflowScope

# These tests start runs; a new install starts with Task Runner off.
pytestmark = pytest.mark.usefixtures("task_runner_on")

_MODES = ("full", "shadow", "withhold")


@pytest.fixture
def mode(monkeypatch):
    """Set ``agent.subagent_memory`` for the test: ``mode("withhold")``."""

    def _set(value: str) -> None:
        monkeypatch.setattr(inclusion, "child_memory_mode", lambda: value)

    return _set


@pytest.fixture
def shadow_logs(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        inclusion,
        "log_memory_shadow",
        lambda door, key, message, span: calls.append((door, key)),
    )
    return calls


class TestSetting:
    def test_the_default_is_full(self):
        assert AgentConfig().subagent_memory == "full"

    def test_an_unreadable_or_unknown_value_reads_as_full(self, monkeypatch):
        from kiro_crew.config.loader import KiroCrewConfig

        def _boom(_cls):
            raise OSError("unreadable")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_boom))
        assert inclusion.child_memory_mode() == "full"
        cfg = SimpleNamespace(agent=SimpleNamespace(subagent_memory="bogus"))
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
        assert inclusion.child_memory_mode() == "full"

    @pytest.mark.parametrize(
        "value, groups, shadow",
        [
            ("full", None, False),
            ("shadow", None, True),
            ("withhold", CHILD_GROUPS_WITHOUT_MEMORY, False),
        ],
    )
    def test_each_mode_resolves_the_scope(self, mode, value, groups, shadow):
        mode(value)
        assert inclusion.child_groups(False) == (groups, shadow)

    @pytest.mark.parametrize("value", _MODES)
    def test_a_call_that_asks_always_keeps_memory(self, mode, value):
        mode(value)
        assert inclusion.child_groups(True) == (None, False)

    def test_shadow_measures_each_memory_block(self, caplog):
        message = (
            "[Memory -- profile]\nprefs\n[End of memory]\n"
            "[Semantic Memory -- facts]\nfact one\n[End of semantic memory]\n"
            "[Learned corrections -- rules]\nrule\n[End of learned corrections]\n"
        )
        with caplog.at_level(logging.INFO, logger="kiro_crew.context"):
            sizes = log_memory_shadow("sub-agent", "abc", message, [])
        assert set(sizes) == {"memory", "semantic_memory"}
        assert all(size > 0 for size in sizes.values())
        assert "Child memory shadow: sub-agent abc" in caplog.text
        assert "semantic_memory=" in caplog.text and "lessons" not in caplog.text

    def test_shadow_skips_memory_markers_quoted_in_the_task(self):
        # The span build_message reports, so a task the fold rewrote (an em dash
        # turned to "--") is still excluded where a text search would miss it.
        request = "Quote this --\n[Memory -- profile]\nprefs\n[End of memory]\n"
        head = "[Semantic Memory -- facts]\nfact\n[End of semantic memory]\n\n"
        span = [len(head), len(head) + len(request)]
        sizes = log_memory_shadow("sub-agent", "abc", head + request, span)
        assert set(sizes) == {"semantic_memory"}

    @pytest.mark.parametrize("shadow", [True, False])
    def test_the_span_is_asked_for_only_under_shadow(self, shadow):
        out: list[int] = []
        kwargs = inclusion.shadow_span_kwargs("task", out, shadow)
        expected = {"user_text_range": (0, 4), "user_span_out": out} if shadow else {}
        assert kwargs == expected


class TestSpawnTools:
    """The tools mark a call that leaves memory unset; the gateway decides."""

    def test_an_unset_flag_is_sent_as_memory_default(self):
        for run in (_tool, _posted):
            (body,) = run({"task": "x"})
            assert body["memory_default"] is True
            assert "include_memory" not in body

    @pytest.mark.parametrize("value", [True, False])
    def test_a_named_flag_carries_no_marker(self, value):
        (body,) = _posted({"task": "x", "include_memory": value})
        assert "memory_default" not in body
        assert body.get("include_memory", True) is value

    @pytest.mark.parametrize("field", ["crew", "target_member"])
    def test_a_crew_delegation_carries_no_marker(self, field):
        (body,) = _posted({"task": "x", field: "coder"})
        assert "memory_default" not in body and "include_memory" not in body

    def test_spawn_sub_agents_marks_every_member(self):
        bodies = _posted({"agents": [{"prompt": "a"}, {"prompt": "b"}]}, tool="spawn_sub_agents")
        assert [b.get("memory_default") for b in bodies] == [True, True]
        (body,) = _posted(
            {"agents": [{"prompt": "a"}], "include_memory": True}, tool="spawn_sub_agents"
        )
        assert "memory_default" not in body


def _spawn_request(body: dict) -> tuple[Any, MagicMock]:
    mgr = MagicMock()
    mgr.spawn.return_value = SimpleNamespace(id="a1", done=False, error="")
    mgr.max_concurrent = 4
    state = SimpleNamespace(subagents=mgr, conversation_log=MagicMock())
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {}

    async def _json() -> dict:
        return body

    request.json = _json
    return request, mgr


async def _spawned(body: dict) -> dict:
    from kiro_crew.dashboard.handlers.messaging import api_spawn

    request, mgr = _spawn_request(body)
    await api_spawn(request)
    return mgr.spawn.call_args.kwargs


class TestApiSpawn:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "value, memory, shadow",
        [("full", True, False), ("shadow", True, True), ("withhold", False, False)],
    )
    async def test_a_marked_spawn_follows_the_setting(self, mode, value, memory, shadow):
        mode(value)
        kwargs = await _spawned({"task": "x", "memory_default": True})
        assert kwargs["include_memory"] is memory
        assert kwargs.get("memory_shadow", False) is shadow
        assert kwargs["include_lessons"] is True and kwargs["include_project"] is True

    @pytest.mark.asyncio
    async def test_a_person_spawn_keeps_memory_under_withhold(self, mode):
        mode("withhold")
        kwargs = await _spawned({"task": "x"})
        assert kwargs["include_memory"] is True
        assert "memory_shadow" not in kwargs

    @pytest.mark.asyncio
    async def test_a_full_spawn_passes_what_it_did_before(self, mode):
        mode("full")
        assert "memory_shadow" not in await _spawned({"task": "x", "memory_default": True})


@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
class TestRunRecord:
    @pytest.mark.asyncio
    async def test_the_shadow_flag_reaches_a_started_run(self):
        mgr = _mgr()
        mgr._run = AsyncMock()
        info = mgr.spawn("child", memory_shadow=True)
        assert info is not None and not info.queued and info.memory_shadow is True

    def test_the_shadow_flag_survives_the_queue(self):
        mgr = _mgr()
        mgr._should_stagger_queue = MagicMock(return_value=(True, False))
        info = mgr.spawn("queued child", memory_shadow=True)
        assert info is not None and info.queued and info.memory_shadow is True
        assert mgr._queue[0]["memory_shadow"] is True


class TestScopeNotice:
    def test_withheld_memory_points_at_memory_recall(self):
        assert "memory_recall" in _build_context_scope_section(CHILD_GROUPS_WITHOUT_MEMORY)

    def test_a_scope_that_keeps_memory_does_not_mention_it(self):
        text = _build_context_scope_section(
            frozenset({CONTEXT_GROUP_MEMORY, CONTEXT_GROUP_LESSONS})
        )
        assert "memory_recall" not in text


async def _workflow_groups(**kwargs):
    scope = WorkflowScope("run-1", "global", "origin", "temporary", MagicMock(member_id=None))
    context = MagicMock()
    context.build_message = MagicMock(return_value=("full", None))
    with patch("kiro_crew.workflow_memory.bind_session_execution"):
        await scope.prompt(
            context,
            scope.worker_key("w"),
            "do it",
            is_new=True,
            agent=None,
            cwd=None,
            provider=MagicMock(),
            **kwargs,
        )
    return context.build_message.call_args.kwargs.get("context_groups")


class TestWorkflowNode:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "value, groups, logged",
        [("full", None, 0), ("shadow", None, 1), ("withhold", CHILD_GROUPS_WITHOUT_MEMORY, 0)],
    )
    async def test_a_node_follows_the_setting(self, mode, shadow_logs, value, groups, logged):
        mode(value)
        assert await _workflow_groups() == groups
        assert len(shadow_logs) == logged

    @pytest.mark.asyncio
    async def test_a_node_that_asks_keeps_every_group(self, mode, shadow_logs):
        mode("withhold")
        assert await _workflow_groups(include_memory=True) is None
        assert shadow_logs == []


class _RecordingScope:
    """A memory scope that records what each turn asked for."""

    def __init__(self) -> None:
        self.asked: list[bool] = []

    def worker_key(self, label: str) -> str:
        return f"wk:{label}"

    async def prepare(self, context, key, **_kwargs):
        return "global"

    async def validate(self) -> None:
        return None

    async def prompt(self, context, key, text, **kwargs):
        self.asked.append(kwargs["include_memory"])
        return text


class TestWorkflowExecutors:
    @pytest.mark.asyncio
    async def test_cold_step_passes_the_call_choice(self, monkeypatch):
        import kiro_crew.workflows.agent_exec as agent_exec
        from kiro_crew.workflows.agent_exec import build_agent_fn

        async def _stream(provider, message, **kw):
            return "ok"

        monkeypatch.setattr(agent_exec, "stream_and_collect", _stream)
        scope = _RecordingScope()
        fn = build_agent_fn(FakeSessions(), run_id="wf_m", memory_scope=scope)
        await fn("a", {})
        await fn("b", {"memory": True})
        assert scope.asked == [False, True]

    @pytest.mark.asyncio
    async def test_a_named_memory_step_gets_its_own_session(self, monkeypatch):
        """Memory is injected at session start, so it cannot join a session started without it."""
        import kiro_crew.workflows.agent_exec as agent_exec
        from kiro_crew.workflows.agent_exec import build_agent_fn

        async def _stream(provider, message, **kw):
            return "ok"

        monkeypatch.setattr(agent_exec, "stream_and_collect", _stream)
        sessions = FakeSessions()
        fn = build_agent_fn(sessions, run_id="wf_n")
        await fn("a", {"session": "s"})
        await fn("b", {"session": "s", "memory": True})
        await fn("c", {"session": "s"})
        assert [key for key, _ in sessions.created] == ["s", "s#memory", "s"]

    @pytest.mark.asyncio
    async def test_memory_step_skips_the_warm_pool(self, monkeypatch):
        from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

        monkeypatch.setattr("kiro_crew.workflows.agent_pool.stream_and_collect", _fake_stream)
        monkeypatch.setattr("kiro_crew.workflows.agent_pool.redact", lambda t: t)
        scope = _RecordingScope()
        sessions = _FakeSessions()
        agent_fn, pool = build_pooled_agent_fn(sessions, run_id="mp", memory_scope=scope)
        try:
            pooled = await agent_fn("x", {})
            unpooled = await agent_fn("y", {"memory": True})
        finally:
            await pool.shutdown()
        assert pooled.startswith("[wf-pool:mp:")
        assert unpooled.startswith("[wf-unpooled:mp:")
        assert scope.asked == [False, True]

    @pytest.mark.asyncio
    async def test_ctx_agent_names_memory_only_when_asked(self):
        """A call that does not ask keeps the opts, and so the replay fingerprint, it had."""
        from kiro_crew.workflows.runner import WorkflowRunner

        seen: list[dict] = []

        async def agent(prompt: str, opts: dict):
            seen.append(opts)
            return "ok"

        script = (
            'META = {"name": "m"}\n'
            "async def workflow(ctx):\n"
            "    await ctx.agent('a')\n"
            "    await ctx.agent('b', memory=True)\n"
        )
        res = await WorkflowRunner(agent_fn=agent).run(
            script, run_id="wf_mem", now="2026-11-27T00:00:00Z"
        )
        assert res.ok, res.error
        assert "memory" not in seen[0]
        assert seen[1]["memory"] is True


async def _task_groups(tmp_path, **fields):
    from kiro_crew.task_models import Project, Task
    from kiro_crew.taskrunner import TaskRunner

    sessions = _task_sessions()
    sessions.get_or_create = AsyncMock(return_value=(_task_provider(), True, False))
    ctx = _task_ctx()
    runner = TaskRunner(sessions=sessions, context_builder=ctx, auto_test=False, work_dir=tmp_path)
    run = Project(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running", **fields)
    step = Task(index=1, title="Write", description="d")
    run.tasks = [step]
    with patch("kiro_crew.task_executor.self_review", return_value=True):
        await runner._execute_single_task(run, step)
    return ctx.build_message.call_args.kwargs.get("context_groups")


class TestTaskStep:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "value, groups, logged",
        [("full", None, 0), ("shadow", None, 1), ("withhold", CHILD_GROUPS_WITHOUT_MEMORY, 0)],
    )
    async def test_a_model_run_follows_the_setting(
        self, tmp_path, mode, shadow_logs, value, groups, logged
    ):
        mode(value)
        assert await _task_groups(tmp_path, memory_default=True) == groups
        assert len(shadow_logs) == logged

    @pytest.mark.asyncio
    async def test_a_person_run_keeps_memory_under_withhold(self, tmp_path, mode, shadow_logs):
        mode("withhold")
        assert await _task_groups(tmp_path) is None
        assert shadow_logs == []

    @pytest.mark.asyncio
    async def test_a_run_that_withholds_by_name_drops_memory(self, tmp_path, mode):
        mode("full")
        groups = await _task_groups(tmp_path, include_memory=False)
        assert groups == CHILD_GROUPS_WITHOUT_MEMORY

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "value, fields, groups, shadow",
        [
            ("withhold", {"memory_default": True}, CHILD_GROUPS_WITHOUT_MEMORY, False),
            ("shadow", {"memory_default": True}, None, True),
            ("full", {"memory_default": True}, None, False),
            ("full", {"include_memory": False}, CHILD_GROUPS_WITHOUT_MEMORY, False),
            ("withhold", {}, None, False),
        ],
    )
    async def test_the_planning_turn_gets_the_run_scope(
        self, tmp_path, mode, value, fields, groups, shadow
    ):
        from kiro_crew.task_models import Project
        from kiro_crew.taskrunner_parts.run_reporting import decompose_recording_refusal

        mode(value)
        run = Project(spec_path=str(tmp_path / "t.md"), spec_content="s", task_id="t1", **fields)
        runner = MagicMock()
        runner._decompose = AsyncMock(return_value=[])
        await decompose_recording_refusal(runner, run, "no plan", "spec", "", "t1")
        kwargs = runner._decompose.call_args.kwargs
        got = (kwargs.get("context_groups"), kwargs.get("memory_shadow", False))
        assert got == (groups, shadow)

    @pytest.mark.asyncio
    async def test_decompose_hands_the_scope_to_build_message(self, tmp_path, shadow_logs):
        from kiro_crew import task_planner

        sessions = _task_sessions()
        sessions.open_task_session = AsyncMock(return_value=(_task_provider(), True, False))
        ctx = _task_ctx()
        with patch("kiro_crew.context.inherit_session_memory", AsyncMock(return_value=None)):
            await task_planner.decompose(
                "spec",
                sessions,
                ctx,
                work_dir=str(tmp_path),
                task_id="t1",
                context_groups=CHILD_GROUPS_WITHOUT_MEMORY,
                memory_shadow=True,
            )
        kwargs = ctx.build_message.call_args.kwargs
        assert kwargs["context_groups"] == CHILD_GROUPS_WITHOUT_MEMORY
        # build_message reports the plan prompt's own span for the shadow log.
        assert kwargs["user_span_out"] == [] and kwargs["user_text_range"][0] == 0
        assert shadow_logs == [("task plan", "taskrunner:t1:decompose")]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra, memory, marked",
        [
            ({}, True, False),
            ({"memory_default": True}, True, True),
            ({"include_memory": False}, False, False),
        ],
    )
    async def test_post_taskrunner_forwards_the_choice(self, tmp_path, extra, memory, marked):
        from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_start

        runner = _runner(tmp_path)
        resp = await api_taskrunner_start(
            _request(_state(runner), json_body={"spec": "__inline__:# t", **extra})
        )
        assert resp.status == 200
        kwargs = runner.start_background.call_args.kwargs
        assert (kwargs["include_memory"], kwargs["memory_default"]) == (memory, marked)

    def test_the_choice_survives_a_restart(self, tmp_path):
        from kiro_crew.task_models import Project, Task
        from kiro_crew.taskrunner import TaskRunner

        runner = TaskRunner(sessions=_task_sessions(), auto_test=False, work_dir=tmp_path)
        run = Project(
            spec_path=str(tmp_path / "s.md"),
            spec_content="s",
            status="paused",
            task_id="t1",
            memory_default=True,
        )
        run.work_dir = str(tmp_path)
        run.tasks = [Task(index=1, title="A", description="d")]
        runner._runs = {"t1": run}
        runner._persist_runs()
        # A fresh runner loads the same runs.json on __init__.
        again = TaskRunner(sessions=_task_sessions(), auto_test=False, work_dir=tmp_path)
        assert again._runs["t1"].memory_default is True
        assert again._runs["t1"].include_memory is True

    def test_task_run_tool_marks_an_unset_flag(self):
        from kiro_crew import mcp_core

        posted: list[dict] = []

        def _fake_post(path, body):
            posted.append(body)
            return {"task_id": "t1"}

        with (
            patch.object(mcp_core, "_post", side_effect=_fake_post),
            patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:chat-1"),
            patch.object(mcp_core, "sel", MagicMock()),
        ):
            mcp_core._call_tool_inner("task_run", {"spec": "__inline__:x"})
            mcp_core._call_tool_inner("task_run", {"spec": "__inline__:x", "include_memory": True})
        assert posted[0]["memory_default"] is True and "include_memory" not in posted[0]
        assert posted[1]["include_memory"] is True and "memory_default" not in posted[1]
