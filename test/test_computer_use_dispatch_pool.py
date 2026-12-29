"""Computer-use dispatch runs on its own bounded pool, apart from the gateway's teardown.

A native call into another program cannot be cancelled once it starts, so a target
that stops answering holds the worker it runs on. These tests hold a dispatch on an
event that only the test sets, which is what a call wedged in a thread that pumps
nothing looks like from Python. They check that teardown still gets a
``subprocess_executor()`` worker, that the pool runs no more than its cap, that a
call the gateway's stop finds still queued is refused without reaching its driver,
and that a process whose call never returns still exits. No sleep stands in for the
wedge or for its release. A source scan keeps every computer-use module off the
teardown pool.

``kiro_crew.computer_use.dispatch_pool`` is imported inside the tests that read its
names, so the tests that pin the defect still run, and fail, against a tree without it.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest

import kiro_crew
from kiro_crew import executors
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import ERROR_PREFIX, TOOL_LIST_APPS
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.testing.wait import (
    async_wait_until,
    await_until,
    default_timeout,
    finished,
    wait_until,
)

_SESSION = "agent:computer-use-pool-test"
_RELEASED = "released"
_PACKAGE = Path(inspect.getfile(cu_tools)).parent
_HANDLER = Path(inspect.getfile(cu_api))
#: The shared pool the gateway's teardown runs on.
_TEARDOWN_POOL = "subprocess_executor"


class _Wedge:
    """A dispatch that blocks until the test releases it, recording the thread it ran on."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self._lock = threading.Lock()
        self._threads: list[str] = []

    def __call__(self, *_args: object, **_kwargs: object) -> str:
        with self._lock:
            self._threads.append(threading.current_thread().name)
        # Twice the wait any test here makes, so only the test's own release ends it
        # first; the bound only keeps a lost run from stranding the worker for good.
        self.release.wait(2 * default_timeout())
        return _RELEASED

    @property
    def threads(self) -> list[str]:
        with self._lock:
            return list(self._threads)


class _InvokeRequest(dict):
    """The minimum ``api_computer_use_invoke`` reads, already past the secret check."""

    path = "/api/computer-use/invoke"

    def __init__(self, body: dict) -> None:
        super().__init__(internal_auth=True)
        self._body = body
        self.headers = {"X-Session-Key": body.get("session_key", "")}

    async def json(self) -> dict:
        return self._body


async def _through_tools() -> str:
    return await cu_tools.dispatch(TOOL_LIST_APPS, {}, session_key=_SESSION)


async def _through_the_handler() -> str:
    body = {"tool": TOOL_LIST_APPS, "args": {}, "session_key": _SESSION}
    response = await cu_api.api_computer_use_invoke(_InvokeRequest(body))
    return json.loads(response.body)["text"]


_CALL_SITES = [_through_tools, _through_the_handler]


@pytest.mark.asyncio
async def test_both_call_sites_dispatch_on_the_computer_use_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``tools.dispatch`` and the gateway handler both run the dispatch on the pool."""
    from kiro_crew.computer_use.dispatch_pool import THREAD_NAME_PREFIX

    seen: list[str] = []

    def record(*_args: object, **_kwargs: object) -> str:
        seen.append(threading.current_thread().name)
        return "ok"

    monkeypatch.setattr(cu_tools, "dispatch_tool", record)
    assert await finished(_through_tools(), "tools.dispatch") == "ok"
    assert await finished(_through_the_handler(), "the handler's dispatch") == "ok"
    assert len(seen) == 2, seen
    assert all(name.startswith(f"{THREAD_NAME_PREFIX}_") for name in seen), seen


@pytest.mark.asyncio
@pytest.mark.parametrize("call_site", _CALL_SITES)
async def test_teardown_gets_a_worker_while_every_dispatch_is_wedged(
    monkeypatch: pytest.MonkeyPatch, call_site: Callable[[], Awaitable[str]]
) -> None:
    """As many wedged dispatches as the teardown pool has workers leave it one free.

    The shared pool also runs the last chat save, the exit's audit and log flushes
    and every Windows kill. A wedged dispatch on it holds one of its workers, so this
    many would hold them all and the teardown call below would never run.
    """
    wedge = _Wedge()
    monkeypatch.setattr(cu_tools, "dispatch_tool", wedge)
    calls = [asyncio.ensure_future(call_site()) for _ in range(executors._MAX_SUBPROCESS_WORKERS)]
    try:
        # The tasks reach their submit in the first loop turn this wait yields, so a
        # wedge that has started means every dispatch was queued before the teardown.
        await async_wait_until(lambda: wedge.threads, describe=lambda: "no dispatch started")
        teardown = asyncio.get_running_loop().run_in_executor(
            executors.subprocess_executor(), lambda: "torn down"
        )
        what = "a teardown call submitted behind wedged computer-use dispatches"
        assert await await_until(teardown, what=what) == "torn down"
    finally:
        wedge.release.set()
        released = await finished(asyncio.gather(*calls), "the dispatches once released")
    assert released == [_RELEASED] * len(calls)


def test_the_pool_runs_at_most_its_cap_and_queues_the_rest() -> None:
    """Wedged calls hold at most the pool's own workers, and a call past them waits."""
    from kiro_crew.computer_use import dispatch_pool

    cap = dispatch_pool.MAX_DISPATCH_WORKERS
    wedge = _Wedge()
    pool = dispatch_pool.dispatch_executor()
    assert pool is dispatch_pool.dispatch_executor()
    futures = [pool.submit(wedge) for _ in range(cap + 1)]
    try:
        wait_until(lambda: len(wedge.threads) == cap, describe=lambda: wedge.threads)
        # Every worker is held, so the call past the cap can only be queued.
        assert not futures[-1].running() and not futures[-1].done()
        assert len(wedge.threads) == cap
        names = wedge.threads
        assert len(set(names)) == cap, names
        assert all(name.startswith(f"{dispatch_pool.THREAD_NAME_PREFIX}_") for name in names)
    finally:
        wedge.release.set()
    assert [future.result(default_timeout()) for future in futures] == [_RELEASED] * (cap + 1)


@pytest.fixture
def stopping(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A stop signal of this test's own, so setting it stops no other code.

    Patched where the pool reads it. ``raising=False`` keeps the test running, and
    failing on what the call does, against a tree whose pool reads no stop signal.
    """
    from kiro_crew.computer_use import dispatch_pool

    event = type(kiro_crew.shutdown_event)()
    monkeypatch.setattr(dispatch_pool, "shutdown_event", event, raising=False)
    return event


@pytest.fixture
def refusals(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The SEL tool-invocation rows the dispatch layer writes, as keyword dicts."""
    rows: list[dict] = []

    class _Sel:
        def log_tool_invocation(self, **kwargs: object) -> None:
            rows.append(kwargs)

    monkeypatch.setattr(cu_tools, "sel", lambda: _Sel())
    return rows


def _stopping_refusal() -> str:
    return ERROR_PREFIX + cu_tools.ERR_STOPPING


async def _answered(call: "asyncio.Future[str]") -> bool:
    """Whether *call* is answered while the running calls are still held.

    Bounded only against a lost run: the answer needs no worker, so it comes at once.
    """
    done, _pending = await asyncio.wait({call}, timeout=default_timeout())
    return call in done


@pytest.mark.asyncio
@pytest.mark.parametrize("call_site", _CALL_SITES)
async def test_a_stop_refuses_a_queued_call_and_leaves_the_running_ones(
    monkeypatch: pytest.MonkeyPatch,
    stopping: Any,
    refusals: list[dict],
    call_site: Callable[[], Awaitable[str]],
) -> None:
    """A call still queued when the gateway begins to stop never reaches its driver.

    It is answered at once, before the running calls return, that Kiro Crew is
    stopping, and it leaves a refused SEL row. The running calls cannot be cancelled,
    so they finish with their own answers. A graceful stop then waits only for them,
    not for a queued call that would start its own wait once they return.
    """
    from kiro_crew.computer_use import dispatch_pool

    cap = dispatch_pool.MAX_DISPATCH_WORKERS
    wedge = _Wedge()
    monkeypatch.setattr(cu_tools, "dispatch_tool", wedge)
    # The pool's own queue is the signal that the call past the cap is waiting. A
    # refused call stays in it until a worker drops it, so each test starts and ends
    # with it empty.
    backlog = dispatch_pool.dispatch_executor()._work_queue
    await async_wait_until(lambda: backlog.qsize() == 0, describe=backlog.qsize)
    running = [asyncio.ensure_future(call_site()) for _ in range(cap)]
    queued: "asyncio.Future[str] | None" = None
    try:
        await async_wait_until(lambda: len(wedge.threads) == cap, describe=lambda: wedge.threads)
        queued = asyncio.ensure_future(call_site())
        await async_wait_until(lambda: backlog.qsize() == 1, describe=backlog.qsize)
        stopping.set()
        answered_first = await _answered(queued)
        still_running = [not call.done() for call in running]
    finally:
        wedge.release.set()
        released = await finished(asyncio.gather(*running), "the running calls once released")
        text = await finished(queued, "the queued call") if queued is not None else ""
        await async_wait_until(lambda: backlog.qsize() == 0, describe=backlog.qsize)
    assert len(wedge.threads) == cap, f"the queued call started its driver call: {text!r}"
    assert answered_first, "the queued call waited for the running calls to return"
    assert still_running == [True] * cap, "the stop answered a call that was running"
    assert released == [_RELEASED] * cap
    assert text == _stopping_refusal()
    assert [row["outcome"] for row in refusals] == ["refused"]
    assert refusals[0]["tool_name"] == TOOL_LIST_APPS
    assert refusals[0]["session_key"] == _SESSION


@pytest.mark.asyncio
@pytest.mark.parametrize("call_site", _CALL_SITES)
async def test_a_queued_call_a_worker_takes_after_the_stop_never_starts(
    monkeypatch: pytest.MonkeyPatch,
    stopping: Any,
    refusals: list[dict],
    call_site: Callable[[], Awaitable[str]],
) -> None:
    """A worker can take a queued call after the stop and before the loop cancels it.

    The test holds the event loop while the stop is set and the workers are freed, so
    the loop cannot cancel the queued call before a worker takes it. The worker still
    refuses it: the call never reaches its driver and is answered that Kiro Crew is
    stopping, with a refused SEL row.
    """
    from kiro_crew.computer_use import dispatch_pool

    cap = dispatch_pool.MAX_DISPATCH_WORKERS
    wedge = _Wedge()
    monkeypatch.setattr(cu_tools, "dispatch_tool", wedge)
    pool = dispatch_pool.dispatch_executor()
    backlog = pool._work_queue
    await async_wait_until(lambda: backlog.qsize() == 0, describe=backlog.qsize)
    running = [asyncio.ensure_future(call_site()) for _ in range(cap)]
    queued: "asyncio.Future[str] | None" = None
    try:
        await async_wait_until(lambda: len(wedge.threads) == cap, describe=lambda: wedge.threads)
        queued = asyncio.ensure_future(call_site())
        await async_wait_until(lambda: backlog.qsize() == 1, describe=backlog.qsize)
        # From here to the barrier the loop does not run, so nothing can cancel the
        # queued call. Every worker meeting at the barrier, behind the queued call in
        # the pool's first-in first-out queue, means a worker took it and finished it.
        stopping.set()
        wedge.release.set()
        meet = threading.Barrier(cap + 1)
        markers = [pool.submit(meet.wait, default_timeout()) for _ in range(cap)]
        meet.wait(default_timeout())
        for marker in markers:
            marker.result(default_timeout())
    finally:
        wedge.release.set()
        released = await finished(asyncio.gather(*running), "the running calls once released")
        text = await finished(queued, "the queued call") if queued is not None else ""
    assert len(wedge.threads) == cap, f"the queued call started its driver call: {text!r}"
    assert released == [_RELEASED] * cap
    assert text == _stopping_refusal()
    assert [row["outcome"] for row in refusals] == ["refused"]


@pytest.mark.asyncio
@pytest.mark.parametrize("call_site", _CALL_SITES)
async def test_a_call_made_once_the_gateway_is_stopping_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    stopping: Any,
    refusals: list[dict],
    call_site: Callable[[], Awaitable[str]],
) -> None:
    """With every worker free, a call made after the stop began still never starts.

    It is not handed to the pool at all: an idle worker would take a call from the
    queue before a cancel could stop it.
    """
    from kiro_crew.computer_use import dispatch_pool

    started: list[str] = []
    handed_over: list[str] = []
    pool = dispatch_pool.dispatch_executor

    def record(*_args: object, **_kwargs: object) -> str:
        started.append(threading.current_thread().name)
        return "ran"

    def counted_pool() -> Any:
        handed_over.append("dispatch_executor")
        return pool()

    monkeypatch.setattr(cu_tools, "dispatch_tool", record)
    monkeypatch.setattr(dispatch_pool, "dispatch_executor", counted_pool)
    stopping.set()
    text = await finished(call_site(), "a call made while stopping")
    assert started == [], f"the call reached its driver: {text!r}"
    assert handed_over == [], "a call made while stopping was handed to the pool"
    assert text == _stopping_refusal()
    assert [row["outcome"] for row in refusals] == ["refused"]


def _teardown_pool_uses(source: str) -> list[int]:
    """The lines that import, name or call the teardown pool, prose aside."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and node.id == _TEARDOWN_POOL:
            lines.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == _TEARDOWN_POOL:
            lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and any(
            alias.name == _TEARDOWN_POOL for alias in node.names
        ):
            lines.append(node.lineno)
    return lines


def test_the_scan_finds_each_spelling_of_the_teardown_pool() -> None:
    assert _teardown_pool_uses("from kiro_crew.executors import subprocess_executor as p\n")
    assert _teardown_pool_uses("import kiro_crew.executors as e\ne.subprocess_executor()\n")
    assert _teardown_pool_uses("subprocess_executor().submit(f)\n")
    assert not _teardown_pool_uses('"""Not :func:`subprocess_executor`."""\n')


def test_no_computer_use_module_runs_on_the_teardown_pool() -> None:
    sources = [*sorted(_PACKAGE.rglob("*.py")), _HANDLER]
    assert _PACKAGE / "tools.py" in sources
    found = {
        str(path.relative_to(_PACKAGE.parent)): lines
        for path in sources
        if (lines := _teardown_pool_uses(path.read_text(encoding="utf-8")))
    }
    assert found == {}


#: A process that wedges one computer-use dispatch for good, through ``tools.dispatch``,
#: and then ends its script. The call never returns, so an exit that joins its worker
#: never comes.
_EXIT_CHILD = """
import asyncio
import os
import sys
import threading

from kiro_crew.computer_use import tools

BOUND = float(sys.argv[1])
entered = threading.Event()


def wedged(*_args, **_kwargs):
    entered.set()
    threading.Event().wait()  # never set: a native call that never returns


tools.dispatch_tool = wedged


async def main():
    call = asyncio.ensure_future(tools.dispatch("computer_list_apps", {}, session_key="agent:exit"))
    started = await asyncio.get_running_loop().run_in_executor(None, entered.wait, BOUND)
    os.write(1, b"wedged\\n" if started and not call.done() else b"not wedged\\n")


asyncio.run(main())
"""


def test_a_process_exits_while_its_dispatch_is_wedged(tmp_path: Path) -> None:
    """The interpreter's exit does not join a dispatch worker wedged for good."""
    try:
        done = subprocess.run(
            [sys.executable, "-c", _EXIT_CHILD, repr(default_timeout() / 2)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            timeout=default_timeout(),
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"the process did not exit while its dispatch was wedged: {exc.stdout!r}")
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["wedged"], (done.stdout, done.stderr)
