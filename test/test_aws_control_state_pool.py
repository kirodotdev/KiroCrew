"""The backup state writes run on the app's own bounded pool, never on the shared pool.

The settings routes (the nightly toggles, retention, Layer B, the label) and the
nightly loop write the backup state under its lock, which a running backup upload can
hold while it uploads. So each of those writes runs on the app's own pool
(``backend/state_pool.py``), never through ``asyncio.to_thread`` on the loop's
default executor, the gateway's shared pool.

No test here holds the lock or parks a call on any thread. The proof is the loop's
default executor replaced by :class:`_StateWriteTripwire`, which refuses at submit
any call of a state writer and runs everything else, and the name of the thread each
writer ran on. A route or loop that hands a writer to ``asyncio.to_thread`` has its
submit refused and raises, so the route and loop tests need no part of
``state_pool`` and fail on a tree that does.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import contextvars
import functools
import logging
import re
import threading
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from unittest import mock
from unittest.mock import AsyncMock

import pytest
from aws_control_routes_helpers import (
    ACCOUNT,
    _consent_ok,
    _drive_found,
    _enabled_owner_env,
    _payload,
    _registered,
    _request,
)

from kiro_crew import aws_consent
from kiro_crew.apps.builtins.aws_control import hooks
from kiro_crew.apps.builtins.aws_control.backend import backup as backup_mod

APP_ROOT = Path(hooks.__file__).resolve().parent

#: The app's own pool threads: ``blocking_pool`` names its workers ``<prefix>_<n>``.
_POOL_THREAD = re.compile(r"aws-control-state_\d+")

#: The writers ``backend.backup`` serves, each read when a call is queued, so a test's
#: recorder in its place is what the tripwire knows.
_BACKUP_WRITERS = (
    "set_nightly",
    "set_nightly_sessions",
    "set_retention_keep",
    "set_sessions_layer_b",
    "set_install_label",
    "record_nightly_no_key_skip",
    "clear_nightly_no_key_skip",
)


def _writer_in(*callables: Any) -> str | None:
    """The state writer *callables* would run, or ``None``.

    Unwraps ``functools.partial`` at any depth: ``asyncio.to_thread`` queues
    ``partial(context.run, fn, *args)``, and the Layer B route passes a partial itself.
    """
    writers = [(name, getattr(backup_mod, name)) for name in _BACKUP_WRITERS]
    writers.append(("_nightly_setup_failure", hooks._nightly_setup_failure))
    pending = list(callables)
    while pending:
        item = pending.pop()
        if isinstance(item, functools.partial):
            pending.extend((item.func, *item.args))
            continue
        for name, writer in writers:
            if item is writer:
                return name
    return None


class _StateWriteTripwire(ThreadPoolExecutor):
    """The loop's default executor, standing in for the gateway's shared pool.

    A call that is, or wraps through ``functools.partial``, a state writer is recorded
    and refused at submit, before it runs. Anything else runs on the tripwire's own
    worker.
    """

    def __init__(self) -> None:
        super().__init__(max_workers=1, thread_name_prefix="shared-pool")
        self.refused: list[str] = []

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        writer = _writer_in(fn, *args)
        if writer is not None:
            self.refused.append(writer)
            raise AssertionError(f"{writer} was queued on the shared pool")
        return super().submit(fn, *args, **kwargs)


def _run_with(tripwire: _StateWriteTripwire, make: Callable[[], Any]) -> Any:
    """Await ``make()`` on a fresh loop whose default executor is *tripwire*."""

    async def _main() -> Any:
        asyncio.get_running_loop().set_default_executor(tripwire)
        return await make()

    return asyncio.run(_main())


def _recording(result: Any = None) -> tuple[list[str], Callable[..., Any]]:
    """A writer stand-in that records the thread it ran on and returns *result*."""
    threads: list[str] = []

    def _record(*_args: Any, **_kwargs: Any) -> Any:
        threads.append(threading.current_thread().name)
        return result

    return threads, _record


@pytest.fixture
def state_pool():
    """``backend.state_pool`` with no pool built, and none left running behind it."""
    from kiro_crew.apps.builtins.aws_control.backend import state_pool as module

    module.stop_state_pool()
    yield module
    pool = module._pool
    module.stop_state_pool()
    if pool is not None:
        pool.shutdown(wait=True)


# The routes and the nightly loop


_LABEL = {"id": "a" * 32, "label": "my laptop"}

#: case -> (route, request body, writer, its expected call, the route's answer)
_SETTINGS_WRITES: dict[str, tuple[str, dict[str, Any], str, Any, dict[str, Any]]] = {
    "nightly": (
        "/backup/{account}/nightly",
        {"enabled": True},
        "set_nightly",
        mock.call(ACCOUNT, True),
        {"nightly": True},
    ),
    "nightly-sessions": (
        "/backup/{account}/nightly-sessions",
        {"enabled": True},
        "set_nightly_sessions",
        mock.call(ACCOUNT, True),
        {"nightlySessions": True},
    ),
    "retention": (
        "/backup/{account}/retention",
        {"keep": 5},
        "set_retention_keep",
        mock.call(ACCOUNT, 5),
        {"retentionKeep": 5},
    ),
    "layer-b": (
        "/backup/{account}/layer-b",
        {"enabled": True},
        "set_sessions_layer_b",
        mock.call(ACCOUNT, True),
        {"sessionsIncludeLayerB": True},
    ),
    "layer-b-scope": (
        "/backup/{account}/layer-b",
        {"enabled": True, "scope": "cli+conversations"},
        "set_sessions_layer_b",
        mock.call(ACCOUNT, True, scope="cli+conversations"),
        {"sessionsIncludeLayerB": True, "sessionsLayerBScope": "cli+conversations"},
    ),
    "label": (
        "/install/label",
        {"label": "my laptop"},
        "set_install_label",
        mock.call("my laptop"),
        {"install": _LABEL},
    ),
}


@pytest.mark.parametrize("case", list(_SETTINGS_WRITES))
def test_a_settings_write_never_runs_on_the_shared_pool(case: str) -> None:
    route, body, writer, expected, answer = _SETTINGS_WRITES[case]
    handler = _registered()[("POST", route)]
    match_info = {"account": ACCOUNT} if "{account}" in route else None
    request = _request("POST", route.format(account=ACCOUNT), match_info=match_info)
    request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    threads, record = _recording(_LABEL if writer == "set_install_label" else None)
    tripwire = _StateWriteTripwire()
    p1, p2, p3 = _enabled_owner_env()
    with (
        p1,
        p2,
        p3,
        _consent_ok(),
        _drive_found(),
        mock.patch.object(backup_mod, "layer_b_grant_covers_conversations", return_value=True),
        mock.patch.object(backup_mod, writer, side_effect=record) as setter,
    ):
        response = _run_with(tripwire, lambda: handler(request))  # type: ignore[operator]
    assert tripwire.refused == []
    assert setter.call_args_list == [expected]
    assert len(threads) == 1 and _POOL_THREAD.fullmatch(threads[0]), threads
    assert response.status == 200
    assert _payload(response) == answer


def _no_working_key(scheduled: bool) -> list[Any]:
    """No key resolves; a nightly is (or is not) turned on for some account."""
    return [
        mock.patch.object(
            hooks.accounts_mod, "resolve_default_account_profile", AsyncMock(return_value=None)
        ),
        mock.patch.object(backup_mod, "nightly_enabled_any_account", return_value=scheduled),
    ]


def _a_drive_lookup_that_raises() -> list[Any]:
    """A key resolves and a snapshot is due, then the drive lookup raises."""
    return [
        mock.patch.object(
            hooks.accounts_mod,
            "resolve_default_account_profile",
            AsyncMock(return_value=("p", "us-west-2")),
        ),
        mock.patch.object(
            aws_consent,
            "probe_identity",
            AsyncMock(return_value=aws_consent.Identity(ok=True, account=ACCOUNT)),
        ),
        mock.patch.object(backup_mod, "due_for_nightly", return_value=True),
        mock.patch.object(backup_mod, "due_for_sessions_nightly", return_value=False),
        mock.patch.object(aws_consent, "refuse_and_log", AsyncMock(return_value=True)),
        mock.patch.object(
            backup_mod.storage, "find_drive", side_effect=RuntimeError("tagging API error")
        ),
        mock.patch.object(backup_mod, "nightly_run_witness", return_value=("proc", 3)),
        mock.patch.object(backup_mod, "sel"),
    ]


#: case -> (the wake's stubs, each backup function it writes through -> its result).
#: The setup failure writes through ``_nightly_setup_failure``, so its record shows
#: where that writer ran.
_NIGHTLY_WRITES: dict[str, tuple[Callable[[], list[Any]], dict[str, Any]]] = {
    "no-key-skip": (lambda: _no_working_key(True), {"record_nightly_no_key_skip": True}),
    "clear-skip": (lambda: _no_working_key(False), {"clear_nightly_no_key_skip": None}),
    "setup-failure": (
        _a_drive_lookup_that_raises,
        {"clear_nightly_no_key_skip": None, "record_nightly_failure": None},
    ),
}


@pytest.mark.parametrize("case", list(_NIGHTLY_WRITES))
def test_a_nightly_state_write_never_runs_on_the_shared_pool(case: str) -> None:
    stubs, writes = _NIGHTLY_WRITES[case]
    sdk = mock.Mock()
    sdk.start_async = AsyncMock(return_value="run-123")
    threads: dict[str, list[str]] = {}
    tripwire = _StateWriteTripwire()
    with contextlib.ExitStack() as stack:
        for stub in stubs():
            stack.enter_context(stub)
        for name, result in writes.items():
            threads[name], record = _recording(result)
            stack.enter_context(mock.patch.object(backup_mod, name, side_effect=record))
        _run_with(tripwire, lambda: hooks._run_once(sdk))
    assert tripwire.refused == []
    for name, ran_on in threads.items():
        assert len(ran_on) == 1 and _POOL_THREAD.fullmatch(ran_on[0]), (name, ran_on)
    sdk.start_async.assert_not_called()


# The pool itself

_CALLER = contextvars.ContextVar("_CALLER", default="none")


def test_the_callers_context_reaches_the_state_write(state_pool) -> None:
    async def _drive() -> tuple[str, str]:
        _CALLER.set("route")
        return await state_pool.run_state_write(
            lambda: (_CALLER.get(), threading.current_thread().name)
        )

    seen, thread = asyncio.run(_drive())
    assert seen == "route"
    assert _POOL_THREAD.fullmatch(thread), thread


def test_the_state_pool_is_built_off_the_loop_bounded_and_named(state_pool) -> None:
    builds: list[tuple[tuple[int, str], int]] = []

    def _blocking_pool(max_workers: int, thread_name_prefix: str) -> ThreadPoolExecutor:
        builds.append(((max_workers, thread_name_prefix), threading.get_ident()))
        return ThreadPoolExecutor(max_workers=1, thread_name_prefix=thread_name_prefix)

    async def _drive() -> tuple[int, list[str]]:
        results = await asyncio.gather(
            state_pool.run_state_write(lambda: "first"),
            state_pool.run_state_write(lambda: "second"),
        )
        return threading.get_ident(), list(results)

    with mock.patch.object(state_pool, "blocking_pool", _blocking_pool):
        loop_thread, results = asyncio.run(_drive())
    assert results == ["first", "second"]
    assert [args for args, _ in builds] == [(4, "aws-control-state")]
    assert builds[0][1] != loop_thread


def test_a_pool_that_cannot_be_built_runs_the_write_as_before(state_pool, caplog) -> None:
    def _refused(*_args: Any) -> ThreadPoolExecutor:
        raise RuntimeError("can't start new thread")

    caplog.set_level(logging.WARNING, logger=state_pool.logger.name)
    tripwire = _StateWriteTripwire()
    with mock.patch.object(state_pool, "blocking_pool", _refused):
        result, thread = _run_with(
            tripwire,
            lambda: state_pool.run_state_write(
                lambda: ("written", threading.current_thread().name)
            ),
        )
    assert result == "written"
    assert thread.startswith("shared-pool_"), thread
    assert state_pool._pool is None
    warnings = [
        r
        for r in caplog.records
        if r.name == state_pool.logger.name and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1


class _QueuedPool(Executor):
    """A pool that queues every call and runs none until it is shut down.

    Its ``shutdown`` does what a thread pool's does with the queue: runs each queued
    call when ``cancel_futures`` is False, and cancels them when it is True.
    """

    def __init__(self) -> None:
        self.queued: list[tuple[Future[Any], Callable[[], Any]]] = []
        self.shutdowns: list[tuple[bool, bool]] = []

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        future: Future[Any] = Future()
        self.queued.append((future, functools.partial(fn, *args, **kwargs)))
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.shutdowns.append((wait, cancel_futures))
        queued, self.queued = self.queued, []
        for future, call in queued:
            if cancel_futures:
                future.cancel()
            elif future.set_running_or_notify_cancel():
                future.set_result(call())


def test_shutdown_lets_a_queued_write_land_and_the_next_start_rebuilds(state_pool) -> None:
    pools: list[_QueuedPool] = []

    def _blocking_pool(max_workers: int, thread_name_prefix: str) -> _QueuedPool:
        pools.append(_QueuedPool())
        return pools[-1]

    async def _stop() -> None:
        state_pool.stop_state_pool()

    async def _drive() -> str:
        await state_pool.start_state_pool()
        # The write is queued before the stop runs: gather starts its tasks in order,
        # and the write yields at the queued future before the stop task starts.
        landed, _ = await asyncio.gather(state_pool.run_state_write(lambda: "landed"), _stop())
        await state_pool.start_state_pool()
        return landed

    with mock.patch.object(state_pool, "blocking_pool", _blocking_pool):
        landed = asyncio.run(_drive())
    assert landed == "landed"
    assert pools[0].shutdowns == [(False, False)]
    assert len(pools) == 2
    assert state_pool._pool is pools[1]


def test_a_write_that_raises_after_it_ran_is_not_run_again(state_pool) -> None:
    runs: list[str] = []

    def _fails() -> None:
        runs.append(threading.current_thread().name)
        raise RuntimeError("the write failed")

    with pytest.raises(RuntimeError, match="the write failed"):
        asyncio.run(state_pool.run_state_write(_fails))
    assert len(runs) == 1 and _POOL_THREAD.fullmatch(runs[0]), runs


# Who uses the pool, and which offloads remain


def _imports_state_pool(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[-1] == "state_pool":
                return True
            if any(alias.name == "state_pool" for alias in node.names):
                return True
        elif isinstance(node, ast.Import):
            if any(alias.name.split(".")[-1] == "state_pool" for alias in node.names):
                return True
    return False


def test_only_the_routes_and_the_nightly_loop_use_the_state_pool() -> None:
    # The backup job thread holds the lock the pooled writes wait on, so nothing it
    # runs (the facade and its parts) may queue on the pool and wait for the answer.
    importers = sorted(
        path.relative_to(APP_ROOT).as_posix()
        for path in APP_ROOT.rglob("*.py")
        if path.relative_to(APP_ROOT).parts[0] != "tests"
        and _imports_state_pool(ast.parse(path.read_text(encoding="utf-8")))
    )
    # routes.py names it for type checkers only, beside every other name the routes
    # facade serves from outside its family.
    assert importers == [
        "backend/routes.py",
        "backend/routes_parts/backups.py",
        "hooks.py",
    ]


#: The state writes, by file and the callee each hands to ``run_state_write``.
_POOLED = sorted(
    [
        ("hooks.py", "_nightly_setup_failure"),
        ("hooks.py", "backup_mod.clear_nightly_no_key_skip"),
        ("hooks.py", "backup_mod.clear_nightly_no_key_skip"),
        ("hooks.py", "backup_mod.record_nightly_no_key_skip"),
        ("backend/routes_parts/backups.py", "backup_mod.set_install_label"),
        ("backend/routes_parts/backups.py", "backup_mod.set_retention_keep"),
        ("backend/routes_parts/backups.py", "backup_mod.set_sessions_layer_b"),
        ("backend/routes_parts/backups.py", "backup_mod.set_sessions_layer_b"),
        ("backend/routes_parts/backups.py", "setter"),
    ]
)

#: The reads that take the lock only to store the app's identity when none is stored
#: yet, which stay on ``asyncio.to_thread``.
_IDENTITY_READS = sorted(
    [
        ("backend/routes_parts/backups.py", "backup_mod.install_identity"),
        ("backend/routes_parts/backups.py", "backup_mod.list_remote_backups"),
        ("backend/routes_parts/backups.py", "backup_mod.restore_download"),
    ]
)


def _callee(node: ast.expr) -> str:
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "partial" and node.args:
        return ast.unparse(node.args[0])
    return ast.unparse(node)


def test_the_lock_reaching_offloads_are_the_pinned_sets() -> None:
    pooled: list[tuple[str, str]] = []
    offloaded: list[tuple[str, str]] = []
    for rel in ("hooks.py", "backend/routes_parts/backups.py"):
        tree = ast.parse((APP_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            spelled = ast.unparse(node.func)
            if spelled == "run_state_write":
                pooled.append((rel, _callee(node.args[0])))
            elif spelled == "asyncio.to_thread":
                offloaded.append((rel, _callee(node.args[0])))
    assert sorted(pooled) == _POOLED
    writers = {callee for _, callee in _POOLED}
    assert [site for site in offloaded if site[1] in writers] == []
    assert sorted(site for site in offloaded if site in _IDENTITY_READS) == _IDENTITY_READS
