"""Dev Fleet's blocking calls run on a thread pool of its own, never on Kiro Crew's.

The built-in handed them to ``kiro_crew.executors.subprocess_executor``, a private
Kiro Crew pool shared with the gateway's own teardown work. The app builds its pool
through the backend SDK's ``blocking_pool`` (``thread_pool.py``), one per process, so:

* no module of the copy, its skills' scripts included, names ``kiro_crew.executors``
  or ``subprocess_executor`` in code, by import, attribute or string;
* the pool is the SDK's enqueue-only class, built once per start with as many workers
  as the subprocess pool had at the pinned Kiro Crew, and shut down at the stop
  without waiting, letting a call it already holds finish;
* the gateway side starts it in ``backend.hooks.on_startup`` and stops it in
  ``backend.hooks.on_shutdown``, the spawned backend in ``dev_fleet_startup`` and
  ``dev_fleet_cleanup``;
* every call reaches the pool from a coroutine, handed to ``run_in_executor``, and no
  backend code waits on an event loop from a thread. So a pool thread, which runs only
  synchronous code, never submits to the pool and never waits on the loop, and no call
  on the pool waits on another call queued behind it.
"""

from __future__ import annotations

import ast
import asyncio
import json
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest

from kiro_crew.apps.builtins.dev_fleet import (
    gateway_hooks,
    pod_trust,
    repository,
    runtime,
    server,
    thread_pool,
    worktree_ops,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: The copy's tree: ``app.json``, its modules and ``skills/``, side by side.
APP_ROOT = Path(thread_pool.__file__).parent
#: A call a test holds on an event it releases itself is still bounded, so a broken pool
#: fails the test instead of hanging the run.
_BOUND_SECS = 30


def _files() -> list[Path]:
    return sorted(path for path in APP_ROOT.rglob("*.py") if "__pycache__" not in path.parts)


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _docstrings(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _shared_pool_reaches(path: Path) -> list[str]:
    """Every place *path* names Kiro Crew's executors module or its subprocess pool."""
    tree = _tree(path)
    docstrings = _docstrings(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.startswith("kiro_crew.executors")]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.startswith("kiro_crew.executors"):
                found.append(f"from {node.module}")
            elif node.module == "kiro_crew":
                found += [
                    f"from kiro_crew import {a.name}" for a in node.names if a.name == "executors"
                ]
        elif isinstance(node, ast.alias) and "subprocess_executor" in (node.name, node.asname):
            found.append(f"alias {node.name}")
        elif isinstance(node, ast.Name) and node.id == "subprocess_executor":
            found.append(f"name at line {node.lineno}")
        elif isinstance(node, ast.Attribute) and node.attr == "subprocess_executor":
            found.append(f"attribute at line {node.lineno}")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and ("kiro_crew.executors" in node.value or "subprocess_executor" in node.value)
        ):
            found.append(f"string at line {node.lineno}")
    return found


def test_no_module_reaches_kiro_crews_subprocess_pool():
    files = _files()
    assert any(p.parent == APP_ROOT for p in files), "the scan found the modules"
    assert any(p.relative_to(APP_ROOT).parts[0] == "skills" for p in files), "and the skills"
    reaches = {str(p.relative_to(APP_ROOT)): r for p in files if (r := _shared_pool_reaches(p))}
    assert reaches == {}


def test_the_scan_sees_each_spelling(tmp_path):
    """The scan above is not vacuous: each way of naming the shared pool is caught."""
    for source in (
        "import kiro_crew.executors\n",
        "from kiro_crew.executors import subprocess_executor\n",
        "from kiro_crew import executors\n",
        "executors.subprocess_executor()\n",
        "import importlib\nimportlib.import_module('kiro_crew.executors')\n",
    ):
        path = tmp_path / "probe.py"
        path.write_text(source, encoding="utf-8")
        assert _shared_pool_reaches(path), source


def test_the_worker_bound_is_the_subprocess_pools():
    from kiro_crew import executors

    assert thread_pool.MAX_WORKERS == executors._MAX_SUBPROCESS_WORKERS


def test_the_pool_is_the_sdks_built_once_until_a_stop(monkeypatch):
    from kiro_crew.apps import backend_sdk
    from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

    built: list[tuple[int, str]] = []

    def _blocking_pool(max_workers: int, thread_name_prefix: str):
        built.append((max_workers, thread_name_prefix))
        return backend_sdk.blocking_pool(max_workers, thread_name_prefix)

    assert thread_pool.blocking_pool is backend_sdk.blocking_pool
    monkeypatch.setattr(thread_pool, "blocking_pool", _blocking_pool)
    monkeypatch.setattr(thread_pool, "_pool", None)
    first = thread_pool.blocking_executor()
    try:
        assert type(first) is EnqueueOnlyThreadPoolExecutor
        assert thread_pool.blocking_executor() is first
        thread_pool.start_blocking_executor()
        assert thread_pool.blocking_executor() is first
        assert built == [(8, "dev-fleet")]
        name = first.submit(lambda: threading.current_thread().name).result(timeout=_BOUND_SECS)
        assert name.startswith("dev-fleet_")
    finally:
        thread_pool.stop_blocking_executor()
    with pytest.raises(RuntimeError, match="after shutdown"):
        first.submit(int)
    second = thread_pool.blocking_executor()
    try:
        assert second is not first
        assert built == [(8, "dev-fleet")] * 2
    finally:
        thread_pool.stop_blocking_executor()


def test_a_stop_with_no_pool_builds_none(monkeypatch):
    monkeypatch.setattr(thread_pool, "blocking_pool", lambda *a: pytest.fail("built a pool"))
    monkeypatch.setattr(thread_pool, "_pool", None)
    thread_pool.stop_blocking_executor()
    assert thread_pool._pool is None


def test_a_start_the_host_refuses_leaves_the_build_to_the_first_call(monkeypatch):
    """The startup hooks never raise on the pool: the first blocking call asks again."""

    def _refused(max_workers: int, thread_name_prefix: str):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(thread_pool, "blocking_pool", _refused)
    monkeypatch.setattr(thread_pool, "_pool", None)
    thread_pool.start_blocking_executor()
    assert thread_pool._pool is None
    with pytest.raises(RuntimeError, match="can't start new thread"):
        thread_pool.blocking_executor()


def test_a_call_the_pool_holds_at_the_stop_still_runs(monkeypatch):
    """The stop waits for nothing, and cancels nothing: a running and a queued call finish."""
    monkeypatch.setattr(thread_pool, "_pool", None)
    monkeypatch.setattr(thread_pool, "MAX_WORKERS", 1)
    release = threading.Event()
    pool = thread_pool.blocking_executor()
    running: Future[str] = pool.submit(lambda: "ran" if release.wait(_BOUND_SECS) else "timed out")
    queued: Future[str] = pool.submit(lambda: "queued ran")
    thread_pool.stop_blocking_executor()
    assert not queued.cancelled()
    release.set()
    assert running.result(timeout=_BOUND_SECS) == "ran"
    assert queued.result(timeout=_BOUND_SECS) == "queued ran"


@pytest.mark.asyncio
async def test_the_gateway_side_starts_its_pool_and_stops_it_on_shutdown(monkeypatch):
    manifest = json.loads((APP_ROOT / "app.json").read_text(encoding="utf-8"))
    hooks = manifest["backend"]["hooks"]
    assert hooks["on_startup"] == "gateway_hooks:on_startup"
    assert hooks["on_shutdown"] == "gateway_hooks:on_shutdown"
    seen: list[bool] = []

    async def _baseline() -> None:
        seen.append(thread_pool._pool is not None)

    monkeypatch.setattr(pod_trust, "ensure_baseline", _baseline)
    monkeypatch.setattr(thread_pool, "_pool", None)
    assert await gateway_hooks.on_startup(None) is None
    pool = thread_pool._pool
    assert pool is not None and seen == [True], "built before the baseline's blocking reads"
    assert await gateway_hooks.on_shutdown(None) is None
    assert thread_pool._pool is None
    with pytest.raises(RuntimeError, match="after shutdown"):
        pool.submit(int)


@pytest.mark.asyncio
async def test_the_spawned_backend_starts_its_pool_and_stops_it_at_cleanup(monkeypatch):
    seen: list[bool] = []

    async def _discover() -> None:
        seen.append(thread_pool._pool is not None)

    async def _warm() -> None:
        return None

    monkeypatch.setattr(repository, "ensure_main_repo_discovered", _discover)
    monkeypatch.setattr(runtime, "_warm_build_path", _warm)
    monkeypatch.setattr(worktree_ops, "_background_tasks_disabled", lambda: True)
    monkeypatch.setattr(thread_pool, "_pool", None)
    await server.dev_fleet_startup(None)
    pool = thread_pool._pool
    assert pool is not None and seen == [True], "built before startup's blocking reads"

    monkeypatch.setattr(runtime, "_SHUTDOWN_IN_PROGRESS", False)
    monkeypatch.setattr(runtime, "_SHUTDOWN_ADMISSION_LOCK", asyncio.Lock())
    monkeypatch.setattr(runtime, "_ACTIVE_RUNS", {})
    for task in ("_refresher_task", "_warm_task", "_reaper_task", "_prune_task"):
        monkeypatch.setattr(worktree_ops, task, None)
    await server.dev_fleet_cleanup(None)
    assert thread_pool._pool is None
    with pytest.raises(RuntimeError, match="after shutdown"):
        pool.submit(int)


@pytest.mark.asyncio
async def test_a_call_runs_on_the_apps_pool(monkeypatch):
    """One call site end to end: the tree kill runs on a ``dev-fleet_<n>`` thread."""
    names: list[str] = []
    monkeypatch.setattr(
        runtime, "_kill_tree_sync", lambda pid: names.append(threading.current_thread().name)
    )
    monkeypatch.setattr(thread_pool, "_pool", None)
    try:
        await asyncio.wait_for(runtime._kill_tree(UNALLOCATABLE_PID), _BOUND_SECS)
    finally:
        thread_pool.stop_blocking_executor()
    assert len(names) == 1 and names[0].startswith("dev-fleet_"), names


#: The calls a thread makes to wait on an event loop, or to run a coroutine itself.
_LOOP_WAITS = frozenset(
    {"run_coroutine_threadsafe", "run_until_complete", "new_event_loop", "set_default_executor"}
)


def _scope_of(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST | None:
    """The innermost function or lambda *node* runs in, or ``None`` at module level."""
    current = parents.get(node)
    while current is not None and not isinstance(
        current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    ):
        current = parents.get(current)
    return current


def _pool_uses(path: Path) -> list[str]:
    """Each use of the pool in *path* that is not a coroutine handing it to an executor call."""
    tree = _tree(path)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called in _LOOP_WAITS or ast.unparse(func) == "asyncio.run":
                bad.append(f"{ast.unparse(func)} at line {node.lineno}")
        if not isinstance(node, (ast.Name, ast.Attribute)):
            continue
        name = node.id if isinstance(node, ast.Name) else node.attr
        if name != "blocking_executor":
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            continue
        call = parents.get(node)
        if not (isinstance(call, ast.Call) and call.func is node and not call.args):
            bad.append(f"blocking_executor not called at line {node.lineno}")
            continue
        handed = parents.get(call)
        if not (isinstance(handed, ast.Call) and handed.args and handed.args[0] is call):
            bad.append(f"pool not handed to an executor call at line {node.lineno}")
        if not isinstance(_scope_of(call, parents), ast.AsyncFunctionDef):
            bad.append(f"pool reached outside a coroutine at line {node.lineno}")
    return bad


def test_every_call_reaches_the_pool_from_a_coroutine_and_nothing_waits_on_a_loop():
    backend = sorted(APP_ROOT.glob("*.py"))
    uses = {p.name: bad for p in backend if p.name != "thread_pool.py" and (bad := _pool_uses(p))}
    assert uses == {}
    handed = sum(
        1
        for p in backend
        if p.name != "thread_pool.py"
        for node in ast.walk(_tree(p))
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
        == "blocking_executor"
    )
    # 29 since the pod reads and verbs, then Stop's and removal's teardowns, the orphan
    # scan and the resource probe, moved to the pod CLI, which runs as its own process,
    # the service facts to the pointer read, and the pod token and pod reads to ctx.pods.
    assert handed > 24, f"the scan saw {handed} pool calls; the backend has more than 24"


def test_the_coroutine_scan_sees_a_pool_reached_from_a_thread(tmp_path):
    """The scan above is not vacuous: a sync caller, a stored pool and a loop wait are caught."""
    for source in (
        "def f():\n    return blocking_executor().submit(g).result()\n",
        "async def f(loop):\n    pool = blocking_executor()\n    await loop.run_in_executor(pool, g)\n",
        "async def f(loop):\n    await loop.run_in_executor(blocking_executor(), lambda: blocking_executor())\n",
        "def f(loop, coro):\n    return asyncio.run_coroutine_threadsafe(coro, loop).result()\n",
        "def f(coro):\n    return asyncio.run(coro)\n",
    ):
        path = tmp_path / "probe.py"
        path.write_text(source, encoding="utf-8")
        assert _pool_uses(path), source
    path.write_text(
        "async def f(loop):\n    await loop.run_in_executor(blocking_executor(), g)\n",
        encoding="utf-8",
    )
    assert _pool_uses(path) == []
