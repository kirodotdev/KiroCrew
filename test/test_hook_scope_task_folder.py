"""Which folder a task's folder-scoped hooks follow.

The rule: a task runs the hooks of the folder its chat had when the chat started it,
and nothing later changes that (the chat's project changed or cleared, the chat closed,
the gateway restarted). A plain chat follows its live slot. One test per case of the
design page (drafts/hook-card/task-project-design.md).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew import hook_scope
from kiro_crew.dashboard.handlers._shared_workspace import install_hook_scope_projects
from kiro_crew.task_models import Project, Task
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.taskrunner_parts.run_inputs import start_folder

# Native spellings: a slot's project reads back as a native ``Path`` string.
F = str(Path("/work/repo-f"))
G = str(Path("/work/repo-g"))
CHAT = "dashboard:chat-1"


def _run(task_id: str, folder: str | None, steps: int = 2) -> Project:
    run = Project(spec_path="", spec_content="", task_id=task_id, origin_project=folder)
    run.tasks = [Task(index=i, title=f"t{i}", description="") for i in range(1, steps + 1)]
    return run


def _state(*runs: Project, project: str | None = F, runner=None):
    slot = SimpleNamespace(key="chat-1", linked_session_key="", project=project)
    if runner is None:
        runner = SimpleNamespace(_runs={}, _planning_runs={}, _run_session_keys={})
    for run in runs:
        runner._runs[run.task_id] = run
        runner._run_session_keys[run.task_id] = CHAT
    state = SimpleNamespace(
        _slots={"chat-1": slot}, task_runner=runner, subagents=SimpleNamespace(_agents={})
    )
    install_hook_scope_projects(state)
    return state, slot


def _folder(key: str) -> str:
    return hook_scope._project_for(key)


def _runner(tmp_path: Path) -> TaskRunner:
    return TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)


# 1. A chat starts a task: the run stores the chat's folder at the start.
@pytest.mark.asyncio
async def test_a_background_start_stores_the_chats_folder_on_the_run(tmp_path):
    runner = _runner(tmp_path)
    _state(runner=runner)
    spec = tmp_path / "spec.md"
    spec.write_text("# Do it\n", encoding="utf-8")
    seen: list[str | None] = []

    async def record(run) -> None:
        seen.append(run.origin_project)
        raise asyncio.CancelledError()

    runner._workflow_begin = record  # type: ignore[method-assign]
    runner._apersist_runs = AsyncMock()  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await runner.start_background(spec, session_key=CHAT)
    assert seen == [F]


@pytest.mark.asyncio
async def test_a_plan_has_the_chats_folder_while_it_is_still_being_planned(tmp_path):
    runner = _runner(tmp_path)
    _state(runner=runner)
    during: list[str] = []

    async def decompose(_self, _text, _work_dir, task_id, **_kw):
        during.append(_folder(f"taskrunner:{task_id}:decompose"))
        return [Task(index=1, title="T", description="d")]

    with patch.object(TaskRunner, "_decompose", decompose):
        run = await runner.plan(input_text="ship it", source="text", session_key=CHAT)
    assert during == [F]
    assert run.origin_project == F
    assert runner._planning_runs == {}


@pytest.mark.asyncio
async def test_the_run_that_replaces_the_start_placeholder_keeps_its_folder(tmp_path):
    runner = _runner(tmp_path)
    runner._runs["spec_1"] = _run("spec_1", F)
    spec = tmp_path / "spec.md"
    spec.write_text("# Do it\n", encoding="utf-8")
    seen: list[str | None] = []

    async def record(run) -> None:
        seen.append(run.origin_project)
        raise asyncio.CancelledError()

    runner._workflow_begin = record  # type: ignore[method-assign]
    try:
        await runner.run(spec, task_id="spec_1")
    except asyncio.CancelledError:
        pass  # run() may end the cancelled start either way; only the copy matters
    assert seen == [F]


# 2. The chat's project changes after the start.
def test_a_task_keeps_its_start_folder_when_the_chat_moves_to_another_project():
    _, slot = _state(_run("deploy_1", F))
    slot.project = G
    assert _folder("taskrunner:deploy_1:task1") == F
    assert _folder(CHAT) == G


# 3. The chat's project is cleared after the start.
def test_a_task_keeps_its_start_folder_when_the_chats_project_is_cleared():
    _, slot = _state(_run("deploy_1", F))
    slot.project = None
    assert _folder("taskrunner:deploy_1:runtime") == F
    assert _folder(CHAT) == ""


# 4. The gateway restarts and the task is restored.
def test_a_restored_task_keeps_its_start_folder(tmp_path):
    first = _runner(tmp_path)
    run = _run("deploy_1", F)
    run.status, run.source, run.spec_path = "paused", "text", "/tmp/TASK.md"
    first._runs["deploy_1"] = run
    first._run_session_keys["deploy_1"] = CHAT
    first._persist_runs()

    restored = _runner(tmp_path)
    restored._load_runs()
    assert restored._runs["deploy_1"].origin_project == F
    _state(runner=restored, project=None)
    assert _folder("taskrunner:deploy_1:task2") == F


# 5. The starter chat is closed or deleted.
def test_a_task_keeps_its_start_folder_when_its_chat_is_gone():
    state, _ = _state(_run("deploy_1", F))
    state._slots.clear()
    assert _folder("taskrunner:deploy_1:task1") == F


# 6. A task started by another task.
def test_a_task_started_from_a_task_step_keeps_the_parents_folder():
    _, slot = _state(_run("parent_1", F))
    slot.project = G
    assert asyncio.run(start_folder("taskrunner:parent_1:task1", "")) == F


# 7. A sub-agent of a task step, live and after its record was evicted.
def test_a_sub_agent_of_a_task_step_follows_the_tasks_folder(monkeypatch):
    state, slot = _state(_run("deploy_1", F))
    slot.project = G
    state.subagents._agents["s1"] = SimpleNamespace(parent_session_key="taskrunner:deploy_1:task1")
    assert _folder("subagent:s1") == F
    state.subagents._agents.clear()
    from kiro_crew import subagent_persistence

    monkeypatch.setattr(
        subagent_persistence,
        "read_state",
        lambda agent_id: (
            {"parent_session": "taskrunner:deploy_1:task1"} if agent_id == "s1" else None
        ),
    )
    assert _folder("subagent:s1") == F


# 8. A start with no chat behind it: a cron job has no folder; the Projects page keeps
# the folder the person picked.
def test_a_start_with_no_chat_has_no_folder_unless_one_was_picked(tmp_path):
    _state()
    assert asyncio.run(start_folder("cron:nightly", "")) is None
    assert asyncio.run(start_folder("", "")) is None
    picked = str(tmp_path.resolve())
    assert asyncio.run(start_folder("", picked)) == picked


def test_a_start_with_no_chat_reads_no_file_system_on_the_event_loop(monkeypatch):
    """The caller already resolved the picked folder; the start keeps it as given."""
    from kiro_crew.taskrunner_parts import run_inputs

    def walk(_path, *_a, **_kw):
        raise AssertionError("start_folder resolved a path on the event loop")

    monkeypatch.setattr(run_inputs.Path, "resolve", walk)
    assert asyncio.run(start_folder("", "/work/picked")) == "/work/picked"


# 9. Task ids that hold a colon or begin with ``run:``.
@pytest.mark.parametrize("phase", ["", ":runtime", ":decompose", ":review", ":task1", "@history"])
def test_a_task_id_with_a_colon_or_a_run_prefix_finds_its_own_run(phase):
    _state(_run("a:b_1", F), _run("run:a:b_2", G))
    for run_id, folder in (("a:b_1", F), ("run:a:b_2", G)):
        key = f"taskrunner:run:{run_id}" if phase == "@history" else f"taskrunner:{run_id}{phase}"
        assert _folder(key) == folder, key


# 10. A plain chat follows its live slot, with nothing kept.
def test_a_plain_chat_follows_its_live_slot():
    _, slot = _state()
    assert _folder(CHAT) == F
    slot.project = G
    assert _folder(CHAT) == G
    slot.project = None
    assert _folder(CHAT) == ""


# 11. A run's keys name its chat from the moment the run is made: the planning turn's
# ``:decompose`` key already finds the bot whose chat started the plan.
@pytest.mark.asyncio
async def test_a_plan_runs_its_bots_hooks_while_it_is_still_being_planned(tmp_path, monkeypatch):
    runner = _runner(tmp_path)
    _state(runner=runner)
    monkeypatch.setattr(hook_scope, "_member_id_for", lambda key: "m-bot" if key == CHAT else "")
    during: list[str] = []

    async def decompose(_self, _text, _work_dir, task_id, **_kw):
        during.append(hook_scope.scope_of(f"taskrunner:{task_id}:decompose")[0])
        return [Task(index=1, title="T", description="d")]

    with patch.object(TaskRunner, "_decompose", decompose):
        run = await runner.plan(input_text="ship it", source="text", session_key=CHAT)
    assert during == ["m-bot"]
    assert runner._run_session_keys[run.task_id] == CHAT


@pytest.mark.asyncio
async def test_a_plan_that_fails_to_decompose_forgets_its_chat(tmp_path):
    runner = _runner(tmp_path)
    _state(runner=runner)
    ids: list[str] = []

    async def decompose(_self, _text, _work_dir, task_id, **_kw):
        ids.append(task_id)
        return []

    with patch.object(TaskRunner, "_decompose", decompose):
        with pytest.raises(ValueError):
            await runner.plan(input_text="ship it", source="text", session_key=CHAT)
    assert ids and ids[0] not in runner._run_session_keys
    assert runner._planning_runs == {}


def test_run_origin_is_registered_at_mint():
    """``TaskRunner._register_run_origin`` is the only code that records a run's chat.

    A new place that makes a run must register through it before the run's first turn;
    a second writer is how a key came to be minted before its chat was known.
    """
    import ast
    from collections import deque

    import source_corpus

    def _names_the_map(node: ast.AST) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == "_run_session_keys"

    def _owned_nodes(tree: ast.AST):
        """Every node of *tree* with the name of the innermost ``def`` holding it."""
        pending: deque[tuple[ast.AST, str]] = deque([(tree, "")])
        while pending:
            node, owner = pending.popleft()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = node.name
            yield node, owner
            pending.extend((child, owner) for child in ast.iter_child_nodes(node))

    # A writer spells the attribute, so only the files that hold the name are parsed.
    root = source_corpus.src_root()
    writers: list[str] = []
    with source_corpus.untraced():
        candidates = source_corpus.parsed_candidates(
            require_all=("_run_session_keys",), skip_syntax_errors=False
        )
        for path, _text, tree in candidates:
            for node, owner in _owned_nodes(tree):
                target = None
                if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                    target = node.value
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in ("setdefault", "update", "__setitem__"):
                        target = node.func.value
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if any(_names_the_map(t) for t in targets) and node.value is not None:
                        if not (isinstance(node.value, ast.Dict) and not node.value.keys):
                            target = next(t for t in targets if _names_the_map(t))
                if target is not None and _names_the_map(target):
                    where = f"{path.relative_to(root).as_posix()}:{owner}"
                    if where != "taskrunner_parts/run_scope.py:_register_run_origin":
                        writers.append(f"{where} line {node.lineno}")
    assert writers == []


# 12. A run whose id begins with another run's id and ``:chat:`` (a spec file named
# ``<run id>:chat:...``): each of its keys finds its own run, never the older one.
@pytest.mark.parametrize("phase", ["", ":runtime", ":decompose", ":review", ":task1", "@history"])
def test_a_run_named_after_another_runs_chat_tab_finds_its_own_run(phase):
    _state(_run("deploy_100", F), _run("deploy_100:chat:staging_7", G))
    run_id = "deploy_100:chat:staging_7"
    key = f"taskrunner:run:{run_id}" if phase == "@history" else f"taskrunner:{run_id}{phase}"
    assert _folder(key) == G, key
    # The older run's own continuation tab still finds the older run.
    assert _folder("taskrunner:deploy_100:chat:tab-1") == F
