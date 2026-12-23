"""Coverage tests for ``kiro_crew.dashboard.server``'s startup path.

Pins the body of :func:`~kiro_crew.dashboard.server.start_dashboard`: the wiring order
and the route, middleware and hook inventory. Helpers are in
``test_dashboard_server_coverage.py``.

``_start_site`` is stubbed, so no host port is bound (AUTOSDE ``no-test-side-effects``
blocks even ``port=0``). Every other step that reaches outside the process is replaced,
including the Playwright migration, which writes the REAL ``~/.kiro/settings/mcp.json``.
"""

from __future__ import annotations

import asyncio
import errno
import functools
import importlib
import json
import logging
import os
import socket
import stat
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import BaseTestServer, TestClient, TestServer

from kiro_crew.apps.builtins import BUILTIN_NAMES
from kiro_crew.dashboard import server as srv
from kiro_crew.testing.wait import async_wait_until, await_until

# ``start_dashboard`` imports every built-in app package on its first call, and some
# of them bind ``config_dir`` by name at import time. The tests below patch
# ``loader.config_dir`` with a lambda; a package first imported under that patch keeps
# the lambda after teardown and points later tests in the worker at a dead tmp dir.
# Import them here, before any patch, so they bind the real function.
for _builtin_name in BUILTIN_NAMES:
    try:
        importlib.import_module(f"kiro_crew.apps.builtins.{_builtin_name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"kiro_crew.apps.builtins.{_builtin_name}":
            raise

requires_unix_socket = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX"),
    reason="unix sockets are POSIX-only; Windows has no AF_UNIX bind for aiohttp",
)


# ── _remove_stale_unix_socket ───────────────────────────────────────────
#
# The pre-bind self-heal. It is the one filesystem unlink on the startup path
# that runs against a path an operator can have replaced, so each arm is a
# distinct safety decision rather than a variation on one.


class TestRemoveStaleUnixSocket:
    def test_absent_path_is_not_an_error(self, tmp_path: Path, caplog) -> None:
        """A missing socket file is the normal first-boot case, not a failure."""
        caplog.set_level(logging.WARNING, logger=srv.logger.name)
        srv._remove_stale_unix_socket(tmp_path / "never-existed.sock")
        assert [r.getMessage() for r in caplog.records if r.name == srv.logger.name] == []
        assert list(tmp_path.iterdir()) == []

    def test_a_regular_file_is_left_in_place(self, tmp_path: Path, caplog) -> None:
        """Only a socket inode may be removed.

        Anything else at the path is someone else's file: unlinking it would
        make a mis-pointed config path silently destroy operator data, so the
        bind is allowed to fail instead.
        """
        victim = tmp_path / "not-a-socket"
        victim.write_text("operator data", encoding="utf-8", newline="\n")

        with caplog.at_level("WARNING", logger=srv.logger.name):
            srv._remove_stale_unix_socket(victim)

        assert victim.read_text(encoding="utf-8") == "operator data"
        assert "is not a socket" in caplog.text

    def test_a_directory_is_left_in_place(self, tmp_path: Path) -> None:
        """A directory is not a socket either — and unlink would raise on it."""
        victim = tmp_path / "dir-in-the-way"
        victim.mkdir()

        srv._remove_stale_unix_socket(victim)

        assert victim.is_dir()

    @requires_unix_socket
    def test_a_real_stale_socket_is_unlinked(self, short_sock_dir: Path) -> None:
        """The arm that lets a restart rebind: a real socket inode is removed.

        Asserted against a real ``AF_UNIX`` inode rather than a mocked
        ``os.stat``, because the whole decision is ``S_ISSOCK`` on the real
        mode bits.
        """
        path = short_sock_dir / "stale.sock"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(path))
            assert stat.S_ISSOCK(os.stat(path).st_mode)

            srv._remove_stale_unix_socket(path)
        finally:
            sock.close()

        assert not path.exists()

    @requires_unix_socket
    def test_an_unlink_failure_is_logged_and_swallowed(
        self, short_sock_dir: Path, monkeypatch, caplog
    ) -> None:
        """A refused unlink must degrade to TCP-only, not abort startup.

        The unlink can fail on a read-only or permission-restricted data home;
        raising here would take the whole gateway down over an optional
        transport.
        """
        path = short_sock_dir / "stale.sock"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(path))
            monkeypatch.setattr(
                Path,
                "unlink",
                lambda _self, **_kw: (_ for _ in ()).throw(
                    OSError(errno.EACCES, "permission denied")
                ),
            )

            with caplog.at_level("WARNING", logger=srv.logger.name):
                srv._remove_stale_unix_socket(path)
        finally:
            sock.close()

        assert "could not remove stale dashboard socket" in caplog.text


# ── _register_unix_socket_cleanup ───────────────────────────────────────


class TestRegisterUnixSocketCleanup:
    """The holder is read LAZILY at shutdown, which is the whole point.

    The hook must be registered before ``runner.setup()`` freezes the signal
    lists, but the socket path only becomes known after the site starts — so a
    hook that captured the value eagerly would always see ``None``.
    """

    @pytest.mark.asyncio
    async def test_no_socket_means_nothing_is_removed(self) -> None:
        """Windows and every degraded-to-TCP boot land here."""
        app = web.Application()
        holder: dict[str, Path | None] = {"path": None}
        srv._register_unix_socket_cleanup(app, holder)
        removed: list[Path] = []

        async with TestClient(TestServer(app)):
            pass

        assert removed == []

    @requires_unix_socket
    @pytest.mark.asyncio
    async def test_the_socket_named_after_registration_is_removed(
        self, short_sock_dir: Path
    ) -> None:
        """A clean shutdown must not leave a socket file behind.

        Each stale file costs the next client a refused connect before its TCP
        fallback, so this is the difference between a clean restart and one that
        looks broken to every internal caller.
        """
        path = short_sock_dir / "dash.sock"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(path))
        sock.close()
        app = web.Application()
        holder: dict[str, Path | None] = {"path": None}

        srv._register_unix_socket_cleanup(app, holder)
        # Only now is the path known — exactly the ordering the lazy read exists
        # for.
        holder["path"] = path

        async with TestClient(TestServer(app)):
            assert path.exists()

        assert not path.exists()


# ── start_dashboard ─────────────────────────────────────────────────────


def _fake_reserved_socket(port: int = 18321, host: str = "127.0.0.1") -> MagicMock:
    """An inert stand-in for the boot path's reserved (bound, unlistening) socket.

    No real bind happens (no-test-side-effects): the double answers the two
    reads the boot path makes — getsockname for the evidence export, close on
    the failure guards.
    """
    sock = MagicMock()
    sock.getsockname.return_value = (host, port)
    return sock


class _FakeSockSite:
    """Inert web.SockSite double: accepts the runner+socket, serves nothing."""

    def __init__(self, runner: Any, sock: Any, **_kw: Any) -> None:  # noqa: ARG002
        self._runner = runner

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


def _neutralise_outside_process_work(monkeypatch) -> dict[str, Any]:
    """Replace every startup step that reaches outside this process.

    Returns the spies. Kept in one helper because a missing entry fails nothing: it
    silently spawns a subprocess or writes the operator's real config.
    """
    import kiro_crew.apps.dev_mode as dev_mode
    import kiro_crew.kiro_prerequisite as kiro_prereq

    spies: dict[str, Any] = {
        # Spawns a real backend process per enabled app.
        "start_enabled_app_backends": MagicMock(return_value=[]),
        # Writes into the apps dir and re-materialises builtin manifests.
        "register_builtin_apps": MagicMock(),
        # Rewrites the operator's REAL ~/.kiro/settings/mcp.json — the one step
        # here whose target is outside KIROCREW_HOME.
        "cleanup_migrated_builtin": MagicMock(),
        "on_gateway_startup": AsyncMock(),
        "on_gateway_shutdown": AsyncMock(),
    }
    for name, spy in spies.items():
        monkeypatch.setattr(srv, name, spy)

    # Probes Kiro readiness by spawning sandboxed CLI subprocesses.
    prereq = MagicMock()
    prereq.close = AsyncMock()
    # start_dashboard awaits the boot-time identity-baseline seed; a bare
    # MagicMock attribute is not awaitable.
    prereq.seed_sessions_baseline = AsyncMock(return_value=True)
    monkeypatch.setattr(kiro_prereq, "KiroPrerequisiteService", MagicMock(return_value=prereq))
    spies["kiro_prerequisite"] = prereq

    # A filesystem watcher on the apps tree.
    monkeypatch.setattr(dev_mode, "init_dev_mode_watcher", AsyncMock())
    monkeypatch.setattr(dev_mode, "stop_dev_mode_watcher", AsyncMock())

    # Background pollers: the terminal reaper shells out to ``ps``, the MCP
    # probe launches every configured MCP server, and the title poller drives
    # live PTYs. All three are fire-and-forget tasks, so a real one would
    # outlive the test.
    async def _noop() -> None:
        return None

    for name in ("_bg_mcp_probe", "reap_orphaned_terminals", "poll_terminal_titles"):
        monkeypatch.setattr(srv.handlers, name, MagicMock(side_effect=lambda *_a, **_k: _noop()))

    return spies


async def _start_dashboard(
    tmp_path: Path, monkeypatch, *, real_listener: bool = False, **kwargs: Any
) -> Any:
    """Run the real ``start_dashboard`` without binding a listener.

    ``_start_site`` is the only bind on the path, so stubbing it is what keeps
    this from starting a service; everything else runs for real against the
    ``tmp_path`` data home. Returns ``(runner, state, spies)``.

    *real_listener* keeps the real reservation and ``SockSite``, on a port the kernel
    picks, for a test whose subject is the address the boot binds.
    """
    import kiro_crew.config.loader as _loader
    import kiro_crew.dashboard.state as _st

    monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
    monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
    # The boot calls ``init_hooks_system`` with this module's MagicMock cron
    # service and binds the result to two process globals nothing unbinds; a
    # later module on the same worker that revokes an app trust would then
    # await that MagicMock (the eleventh sweep's ten flaky 409s). Pin them
    # here so monkeypatch puts back what this test found -- the leaker's own
    # contract, alongside the rootdir conftest's snapshot/restore floor.
    from kiro_crew.apps import hooks_integration as _hooks

    monkeypatch.setattr(_hooks, "_lifecycle_dispatcher", None)
    monkeypatch.setattr(_hooks, "_route_registry", None)
    # The boot warm marks the gate's app-own-server sets warmed, after which every
    # app refresh on this worker republishes them in the background; put the mark
    # and the three sets back so a later gate test that sets them by hand keeps them.
    from kiro_crew import hooks as _gate
    from kiro_crew.apps import builtin_adoption_gate as _adoption_gate

    monkeypatch.setattr(_adoption_gate, "_warmed", _adoption_gate._warmed)
    for name in ("_BUILTIN_APP_NAMES", "_BUILTIN_APP_MCP_SERVERS", "_BUILTIN_APP_AGENTS"):
        monkeypatch.setattr(_gate, name, getattr(_gate, name))
    # POSIX-only extra transport; irrelevant to the wiring under test and it
    # would bind a real socket in the data home.
    monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
    # Inert TCP doubles (no-test-side-effects): a real reservation + SockSite
    # would open a host listener from a unit test. The fake socket answers the
    # boot path's getsockname reads; the SockSite double accepts start/stop.
    if not real_listener:
        monkeypatch.setattr(
            srv, "_reserve_dashboard_port", AsyncMock(return_value=_fake_reserved_socket())
        )
        monkeypatch.setattr(srv.web, "SockSite", _FakeSockSite)
    spies = _neutralise_outside_process_work(monkeypatch)
    # start_dashboard mutates os.environ directly (the bound-port evidence
    # below) -- real, deliberate production behavior, not a bug. monkeypatch has
    # no visibility into a raw os.environ.update(), so snapshot+restore the
    # concrete keys it can touch here instead. `delenv(raising=False)` on an ABSENT key registers no undo,
    # so a value production writes afterwards would survive teardown; setenv
    # to "" first records the absence and restores it, and start_dashboard
    # overwrites the placeholder before anything reads it.
    for _leak_key in (
        # The port-reservation boot path exports the reserved socket's name as
        # bound-port evidence before the app-backend pass -- same raw
        # os.environ write, same snapshot+restore need.
        "KIROCREW_BOUND_PORT",
        "KIROCREW_BOUND_HOST",
    ):
        _prior = os.environ.get(_leak_key)
        monkeypatch.setenv(_leak_key, "" if _prior is None else _prior)
        if _prior is None:
            monkeypatch.delenv(_leak_key, raising=False)

    sessions = MagicMock(count=0)
    sessions.remove = AsyncMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.any_active_turn = MagicMock(return_value=False)
    runner, state = await srv.start_dashboard(
        sessions=sessions,
        crons=MagicMock(
            list_jobs=MagicMock(return_value=[]),
            list_jobs_async=AsyncMock(return_value=[]),
            status=MagicMock(return_value={}),
        ),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        port=0,
        **kwargs,
    )
    return runner, state, spies


class _RunningAppServer(BaseTestServer):
    """A loopback listener over an AppRunner that ``start_dashboard`` ALREADY set up.

    ``TestServer(runner.app)`` would run every ``on_startup`` hook a second time. A
    ``ServerRunner`` over the existing protocol factory leaves the lifecycle alone.
    """

    def __init__(self, runner: web.AppRunner, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._app_runner = runner

    @property
    def app(self) -> web.Application:
        return self._app_runner.app

    async def _make_runner(self, **kwargs: Any) -> web.ServerRunner:
        server = self._app_runner.server
        assert server is not None, "the dashboard runner has not been set up"
        return web.ServerRunner(server, **kwargs)


@asynccontextmanager
async def _dashboard(tmp_path: Path, monkeypatch, **kwargs: Any) -> Any:
    """A fully wired dashboard app, torn down through the real cleanup path.

    ``runner.cleanup()`` runs every ``on_cleanup`` hook. The task sweep afterwards is
    harness hygiene: four perpetual loops have no cleanup hook (production exits) and
    would leak into the next test. See also :func:`_release_process_handles`.
    """
    runner, state, spies = await _start_dashboard(tmp_path, monkeypatch, **kwargs)
    try:
        yield runner, state, spies
    finally:
        await runner.cleanup()
        await _cancel_stray_tasks()
        _release_process_handles(state)


def _release_process_handles(state: Any) -> None:
    """Close the file descriptors ``start_dashboard`` opens for the process lifetime.

    Production closes them by exiting: the crash-dump fd (raw ``os.open``, closed at the
    OS level only after the watchdog's ``stop()``) and the knowledge store's SQLite
    connections. The store keeps one connection PER THREAD and ``close()`` frees only the
    caller's, so ``KnowledgeStore._close_all_for_tests`` is used.
    """
    watchdog = getattr(state, "_loop_watchdog", None)
    if watchdog is not None:
        watchdog.stop()
        dump_file = getattr(watchdog, "_dump_file", None)
        if dump_file is not None and not dump_file.closed:
            os.close(dump_file.fileno())
    store = getattr(state, "_knowledge_store", None)
    if store is not None:
        store._close_all_for_tests()


#: Bound on each of the two waits of :func:`_cancel_stray_tasks`: for the cancelled
#: tasks to end, then for the loop's default executor to join.
#: A tmp-path store's one-time builds and orphan sweep finish in well under a
#: second. The regression test below makes two bounded waits on this value back
#: to back (for the job to start, then the join), so its worst case is about
#: 50 s plus the boot and the wait helper's final read. Every failure path
#: therefore stays under the suite's ``--timeout=120`` and fails by name instead
#: of at the runner's kill. Distinct from the rootdir conftest's own, shorter
#: join bound.
_HARNESS_EXECUTOR_JOIN_SECS = 25.0


def _pool_threads(pool: Any) -> Any:
    """Return a ``ThreadPoolExecutor``'s worker threads, or ``()`` for no pool.

    Reads the private ``_threads`` set. A missing attribute fails by name, since an empty
    default would make every "pool thread alive" check pass vacuously.
    """
    if pool is None:
        return ()
    assert hasattr(pool, "_threads"), (
        f"{type(pool).__name__} has no '_threads' attribute, so this harness can no "
        "longer tell whether a default-pool thread is still running; update "
        "_pool_threads for this Python version"
    )
    return pool._threads


def _tasks_left(tasks: Any) -> str:
    """The tasks that did not end after their cancel, each with where it is suspended."""
    lines = [
        f"{len(tasks)} task(s) still ran {_HARNESS_EXECUTOR_JOIN_SECS:.0f}s after their cancel:"
    ]
    for task in sorted(tasks, key=lambda t: t.get_name()):
        frames = [f"{f.f_code.co_filename}:{f.f_lineno}" for f in task.get_stack()]
        lines.append(f"  {task.get_name()} {task.get_coro()!r} at {' < '.join(frames) or '?'}")
    return "\n".join(lines)


async def _cancel_stray_tasks() -> None:
    """Cancel every task other than the caller's own, await them, then join the executor.

    Cancelling a ``to_thread`` task leaves its thread running, and closing its SQLite
    connection mid-``execute`` crashes the xdist worker. So the executor is joined before
    anything is closed. The latch and pool reference are then cleared for a fresh pool.
    """
    stray = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for task in stray:
        task.cancel()
    if stray:
        done, left = await asyncio.wait(stray, timeout=_HARNESS_EXECUTOR_JOIN_SECS)
        for task in done:
            if not task.cancelled():
                task.exception()  # read, so asyncio logs no "never retrieved"
        if left:
            held = _tasks_left(left)
            # Also past pytest's capture: the loop's own close awaits the same tasks with no
            # bound, and a run killed there reports nothing it captured.
            print(held, file=sys.__stderr__, flush=True)
            raise AssertionError(held)
    # ``timeout`` is on BaseEventLoop's signature, not AbstractEventLoop's stub.
    loop = cast(asyncio.BaseEventLoop, asyncio.get_running_loop())
    executor = getattr(loop, "_default_executor", None)
    if executor is None:
        return
    await loop.shutdown_default_executor(timeout=_HARNESS_EXECUTOR_JOIN_SECS)
    for name, reset in (("_executor_shutdown_called", False), ("_default_executor", None)):
        if hasattr(loop, name):
            setattr(loop, name, reset)
    still_running = [t.name for t in _pool_threads(executor) if t.is_alive()]
    assert not still_running, (
        f"default-executor threads {still_running} were still running "
        f"{_HARNESS_EXECUTOR_JOIN_SECS:.0f}s after their tasks were cancelled; they keep "
        "running into later tests on this worker, and closing the knowledge store's "
        "connections now would close them under a live query"
    )


def _record_states(monkeypatch) -> list[Any]:
    """Record every ``DashboardState`` the boot builds, for a boot that raises.

    A failing ``start_dashboard`` has already opened store connections but returns no
    state, so the recorded one goes to :func:`_release_process_handles`.
    """
    built: list[Any] = []
    real_state = srv.DashboardState

    def _recording(*args: Any, **kwargs: Any) -> Any:
        state = real_state(*args, **kwargs)
        built.append(state)
        return state

    monkeypatch.setattr(srv, "DashboardState", _recording)
    return built


class TestReserveDashboardPort:
    @staticmethod
    def _assert_kernel_confirms_listening(sock: socket.socket) -> None:
        """Assert *sock* is in LISTEN posture, however this kernel reports it.

        macOS defines ``SO_ACCEPTCONN`` but refuses it with ENOPROTOOPT, so fall back to a
        ``connect()``/``accept()`` round trip.
        """
        if hasattr(socket, "SO_ACCEPTCONN"):
            try:
                assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 0
                return
            except OSError:
                pass  # constant defined, query unsupported (macOS)
        client = socket.socket(sock.family, socket.SOCK_STREAM)
        accepted: socket.socket | None = None
        try:
            client.settimeout(1)
            client.connect(sock.getsockname())
            accepted, _ = sock.accept()
        finally:
            if accepted is not None:
                accepted.close()
            client.close()

    @staticmethod
    def _ipv6_loopback_is_assignable() -> bool:
        """Whether this host can ASSIGN ``::1``, not merely whether CPython knows IPv6.

        ``socket.has_ipv6`` is a BUILD flag; Linux CI containers lack ``::1``. Same errno pair
        as ``instances/port_allocator.py``. Other errnos propagate, so ``EMFILE`` cannot
        skip the assertion.
        """
        unusable = {errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT}
        try:
            probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        except OSError as exc:
            if exc.errno in {errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT}:
                return False
            raise
        try:
            probe.bind(("::1", 0))
        except OSError as exc:
            if exc.errno in unusable:
                return False
            raise
        finally:
            probe.close()
        return True

    def test_bind_once_matches_kernel_listener_posture(self) -> None:
        """The reserved socket keeps the hardening required by SockSite."""
        import inspect

        ipv4_sock = srv._bind_once("127.0.0.1", 0)
        ipv6_sock: socket.socket | None = None
        try:
            self._assert_kernel_confirms_listening(ipv4_sock)

            if os.name == "posix":
                # POSIX guarantees only "nonzero when set" — BSD kernels
                # (macOS) report the option's bitmask value, not 1.
                assert ipv4_sock.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR) != 0

            if hasattr(socket, "IPPROTO_IPV6") and self._ipv6_loopback_is_assignable():
                ipv6_sock = srv._bind_once("::1", 0)
                assert ipv6_sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) != 0

            # Unconditional, and deliberately beside the SO_EXCLUSIVEADDRUSE sibling
            # below: the live assertion above runs only where `::1` is assignable, and
            # the ordinary Linux shards are not such a host. Without a pin that every
            # lane evaluates, deleting `server.py`'s
            # `setsockopt(IPPROTO_IPV6, IPV6_V6ONLY, 1)` would red nothing -- the hosted
            # `backend-test-ipv6` lane runs a bounded five-case population out of three
            # other files, so it does not cover this one either.
            assert "IPV6_V6ONLY" in inspect.getsource(srv._bind_once)
            assert "SO_EXCLUSIVEADDRUSE" in inspect.getsource(srv._bind_once)
        finally:
            if ipv6_sock is not None:
                ipv6_sock.close()
            ipv4_sock.close()

    def test_the_ipv6_probe_reports_absent_when_the_address_cannot_be_assigned(
        self, monkeypatch
    ) -> None:
        """A container with IPv6 compiled in but no ``::1`` -- the shape that broke CI."""

        class _Unassignable:
            def __init__(self, *_a: object) -> None: ...

            def bind(self, _addr: object) -> None:
                raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")

            def close(self) -> None: ...

        monkeypatch.setattr(socket, "socket", _Unassignable)
        assert srv  # the module under test is the one imported above
        assert not TestReserveDashboardPort._ipv6_loopback_is_assignable()

    def test_the_ipv6_probe_reports_absent_when_the_family_is_unsupported(
        self, monkeypatch
    ) -> None:
        def _no_family(*_a: object) -> object:
            raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")

        monkeypatch.setattr(socket, "socket", _no_family)
        assert not TestReserveDashboardPort._ipv6_loopback_is_assignable()

    def test_the_ipv6_probe_propagates_an_errno_that_answers_nothing(self, monkeypatch) -> None:
        """``EMFILE`` means the probe could not RUN. Reading it as "no IPv6 here" would
        skip the assertion on a host that has ``::1``, which is the failure this guard
        exists to prevent."""

        class _OutOfDescriptors:
            def __init__(self, *_a: object) -> None: ...

            def bind(self, _addr: object) -> None:
                raise OSError(errno.EMFILE, "Too many open files")

            def close(self) -> None: ...

        monkeypatch.setattr(socket, "socket", _OutOfDescriptors)
        with pytest.raises(OSError) as caught:
            TestReserveDashboardPort._ipv6_loopback_is_assignable()
        assert caught.value.errno == errno.EMFILE

    def test_the_ipv6_assertion_runs_wherever_the_address_is_assignable(self, monkeypatch) -> None:
        """Negative control for the guard: it must not have become an unconditional skip.

        With ``IPV6_V6ONLY`` UNSET, the body must raise when the probe says True and pass
        when it says False. Host-independent.
        """
        bound: list[tuple[str, int]] = []
        real_bind_once = srv._bind_once

        class _V6OnlyUnset:
            family = socket.AF_INET

            def getsockopt(self, level: int, opt: int) -> int:
                if (level, opt) == (socket.IPPROTO_IPV6, socket.IPV6_V6ONLY):
                    return 0
                return 1

            def close(self) -> None: ...

        # `functools.wraps` sets `__wrapped__`, which `inspect.getsource` follows, so the
        # body's own source assertions still read the REAL `_bind_once` rather than this
        # recorder.
        @functools.wraps(real_bind_once)
        def _record(host: str, port: int) -> object:
            bound.append((host, port))
            return _V6OnlyUnset()

        monkeypatch.setattr(srv, "_bind_once", _record)
        monkeypatch.setattr(
            TestReserveDashboardPort,
            "_assert_kernel_confirms_listening",
            staticmethod(lambda _s: None),
        )

        monkeypatch.setattr(
            TestReserveDashboardPort, "_ipv6_loopback_is_assignable", staticmethod(lambda: True)
        )
        with pytest.raises(AssertionError):
            TestReserveDashboardPort().test_bind_once_matches_kernel_listener_posture()
        assert ("::1", 0) in bound

        bound.clear()
        monkeypatch.setattr(
            TestReserveDashboardPort, "_ipv6_loopback_is_assignable", staticmethod(lambda: False)
        )
        TestReserveDashboardPort().test_bind_once_matches_kernel_listener_posture()
        assert ("::1", 0) not in bound
        assert ("127.0.0.1", 0) in bound

    def test_bind_once_sets_exclusive_ownership_on_windows(self, monkeypatch) -> None:
        """The Windows branch sets SO_EXCLUSIVEADDRUSE to a NONZERO value, live.

        The source-string assertion above pins the constant's presence but
        stays green if the option is set to 0 (which disables exclusivity).
        This drives the real _bind_once under a faked Windows platform with a
        recording socket, and asserts the option is actually enabled.
        """
        recorded: list[tuple[int, int, int]] = []

        class _RecordingSocket:
            def __init__(self, family: int, type_: int) -> None:
                self.family = family

            def setsockopt(self, level: int, opt: int, value: int) -> None:
                recorded.append((level, opt, value))

            def bind(self, addr: object) -> None:
                pass

            def listen(self, backlog: int) -> None:
                pass

            def close(self) -> None:
                pass

        exclusive_opt = 12345  # sentinel: Linux's socket module lacks the real one
        monkeypatch.setattr(srv.os, "name", "nt")
        monkeypatch.setattr(srv.socket, "SO_EXCLUSIVEADDRUSE", exclusive_opt, raising=False)
        monkeypatch.setattr(srv.socket, "socket", _RecordingSocket)
        srv._bind_once("127.0.0.1", 0)
        exclusive_calls = [v for (_lvl, opt, v) in recorded if opt == exclusive_opt]
        assert exclusive_calls, "SO_EXCLUSIVEADDRUSE was never set on the Windows path"
        assert all(
            v != 0 for v in exclusive_calls
        ), "SO_EXCLUSIVEADDRUSE set to 0 disables exclusive ownership"


class TestStartDashboardWiring:
    @pytest.mark.asyncio
    async def test_backends_spawn_with_the_reserved_ports_evidence_exported(
        self, tmp_path, monkeypatch
    ) -> None:
        """The reserved socket's REAL name is exported before the spawn pass.

        ``apps.backend`` fails closed on ``KIROCREW_BOUND_PORT``. The port is reserved before
        the spawn pass, so a squatter cannot hold the port backends trust (fixed or auto).
        """
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.state as _st

        seen: list[str | None] = []
        real_port = 43121

        monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            srv,
            "_reserve_dashboard_port",
            AsyncMock(return_value=_fake_reserved_socket(port=real_port)),
        )
        monkeypatch.setattr(srv.web, "SockSite", _FakeSockSite)
        monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
        spies = _neutralise_outside_process_work(monkeypatch)
        spies["start_enabled_app_backends"].side_effect = lambda: (
            seen.append(os.environ.get("KIROCREW_BOUND_PORT")),
            [],
        )[1]
        for _leak_key in (
            "KIROCREW_BOUND_PORT",
            "KIROCREW_BOUND_HOST",
        ):
            _prior = os.environ.get(_leak_key)
            monkeypatch.setenv(_leak_key, "" if _prior is None else _prior)
            if _prior is None:
                monkeypatch.delenv(_leak_key, raising=False)
        # Stale inherited evidence (an in-process restart / exporting parent):
        # the reservation export must SUPERSEDE it, never leak it to the pass.
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "55555")

        sessions = MagicMock(count=0)
        sessions.remove = AsyncMock()
        sessions.get_pid = MagicMock(return_value=None)
        sessions.any_active_turn = MagicMock(return_value=False)
        runner, state = await srv.start_dashboard(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            port=0,
        )
        try:
            assert seen == [str(real_port)], (
                "the spawn pass must observe the reserved socket's own port "
                f"({real_port}), not inherited or configured evidence; it saw "
                f"{seen!r}"
            )
        finally:
            await runner.cleanup()
            await _cancel_stray_tasks()
            _release_process_handles(state)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("relay_enabled", "locked", "expected"),
        [(True, False, True), (False, False, False), (True, True, False)],
        ids=["on", "off", "locked"],
    )
    async def test_the_relay_ingress_follows_the_relay_switch(
        self, tmp_path, monkeypatch, relay_enabled, locked, expected
    ) -> None:
        """``tunnel.relay_enabled`` builds the app's relay ingress on, never past the lock."""
        import dataclasses

        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.state as _st
        from kiro_crew import edition_locks
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.kiro_relay.ingress import RELAY_INGRESS_APP_KEY

        cfg = KiroCrewConfig()
        cfg.tunnel = dataclasses.replace(cfg.tunnel, relay_enabled=relay_enabled)
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        if locked:
            # The LTS lock on the ``tunnel`` control alone, without the
            # edition's policy and login boot.
            monkeypatch.setattr(edition_locks, "local_enable_locked", lambda c: c == "tunnel")
        monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            srv, "_reserve_dashboard_port", AsyncMock(return_value=_fake_reserved_socket())
        )
        monkeypatch.setattr(srv.web, "SockSite", _FakeSockSite)
        monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
        _neutralise_outside_process_work(monkeypatch)
        sessions = MagicMock(count=0)
        sessions.remove = AsyncMock()
        sessions.get_pid = MagicMock(return_value=None)
        sessions.any_active_turn = MagicMock(return_value=False)
        runner, state = await srv.start_dashboard(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            port=0,
        )
        try:
            assert runner.app[RELAY_INGRESS_APP_KEY].enabled is expected
        finally:
            await runner.cleanup()
            await _cancel_stray_tasks()
            _release_process_handles(state)

    @pytest.mark.asyncio
    async def test_ipv6_loopback_bind_exports_v6_host_evidence(self, tmp_path, monkeypatch) -> None:
        """A ::1 bind exports ::1 as the callback host, never IPv4 loopback.

        With KIROCREW_BIND=::1 the IPv4 port stays seizable, so a 127.0.0.1 origin would
        route backend secrets to whoever grabs it.
        """
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.state as _st

        seen: list[str | None] = []

        monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            srv,
            "_reserve_dashboard_port",
            AsyncMock(return_value=_fake_reserved_socket(port=43122, host="::1")),
        )
        monkeypatch.setattr(srv.web, "SockSite", _FakeSockSite)
        monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
        spies = _neutralise_outside_process_work(monkeypatch)
        spies["start_enabled_app_backends"].side_effect = lambda: (
            seen.append(os.environ.get("KIROCREW_BOUND_HOST")),
            [],
        )[1]
        for _leak_key in (
            "KIROCREW_BOUND_PORT",
            "KIROCREW_BOUND_HOST",
        ):
            _prior = os.environ.get(_leak_key)
            monkeypatch.setenv(_leak_key, "" if _prior is None else _prior)
            if _prior is None:
                monkeypatch.delenv(_leak_key, raising=False)

        sessions = MagicMock(count=0)
        sessions.remove = AsyncMock()
        sessions.get_pid = MagicMock(return_value=None)
        sessions.any_active_turn = MagicMock(return_value=False)
        runner, state = await srv.start_dashboard(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            port=0,
        )
        try:
            assert seen == ["::1"], (
                "an IPv6-loopback bind must export ::1 as host evidence; the "
                f"spawn pass saw {seen!r}"
            )
        finally:
            await runner.cleanup()
            await _cancel_stray_tasks()
            _release_process_handles(state)

    @pytest.mark.asyncio
    async def test_a_failed_port_reservation_spawns_no_backends(
        self, tmp_path, monkeypatch
    ) -> None:
        """No backend exists before the gateway owns its port.

        The reservation is what makes the exported origin trustworthy: if the
        port cannot be bound (a foreign holder kept it), the boot must die
        WITHOUT having spawned children — a backend spawned first would present
        its X-App-Secret to whatever answers at the origin it was handed.
        """
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.state as _st

        monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(srv, "_reserve_dashboard_port", AsyncMock(side_effect=SystemExit(1)))
        monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
        spies = _neutralise_outside_process_work(monkeypatch)
        for _leak_key in (
            "KIROCREW_BOUND_PORT",
            "KIROCREW_BOUND_HOST",
        ):
            _prior = os.environ.get(_leak_key)
            monkeypatch.setenv(_leak_key, "" if _prior is None else _prior)
            if _prior is None:
                monkeypatch.delenv(_leak_key, raising=False)

        sessions = MagicMock(count=0)
        sessions.remove = AsyncMock()
        sessions.get_pid = MagicMock(return_value=None)
        sessions.any_active_turn = MagicMock(return_value=False)
        try:
            with pytest.raises(SystemExit):
                await srv.start_dashboard(
                    sessions=sessions,
                    crons=MagicMock(
                        list_jobs=MagicMock(return_value=[]),
                        list_jobs_async=AsyncMock(return_value=[]),
                        status=MagicMock(return_value={}),
                    ),
                    lessons=MagicMock(load_all=MagicMock(return_value=[])),
                    port=18321,
                )
            spies["start_enabled_app_backends"].assert_not_called()
        finally:
            await _cancel_stray_tasks()

    @staticmethod
    async def _start_dashboard_for_failure(
        tmp_path: Path,
        monkeypatch,
        *,
        reserved_socket: MagicMock,
        backend_start_side_effect: Any | None = None,
    ) -> None:
        """Reach a selected post-reservation failure without host side effects."""
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.state as _st

        monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
        monkeypatch.setattr(
            srv,
            "_reserve_dashboard_port",
            AsyncMock(return_value=reserved_socket),
        )
        monkeypatch.setattr(srv.web, "SockSite", _FakeSockSite)
        spies = _neutralise_outside_process_work(monkeypatch)
        if backend_start_side_effect is not None:
            spies["start_enabled_app_backends"].side_effect = backend_start_side_effect
        for _leak_key in (
            "KIROCREW_BOUND_PORT",
            "KIROCREW_BOUND_HOST",
        ):
            _prior = os.environ.get(_leak_key)
            monkeypatch.setenv(_leak_key, "" if _prior is None else _prior)
            if _prior is None:
                monkeypatch.delenv(_leak_key, raising=False)

        sessions = MagicMock(count=0)
        sessions.remove = AsyncMock()
        sessions.get_pid = MagicMock(return_value=None)
        sessions.any_active_turn = MagicMock(return_value=False)
        await srv.start_dashboard(
            sessions=sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]),
                list_jobs_async=AsyncMock(return_value=[]),
                status=MagicMock(return_value={}),
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            port=0,
        )

    @pytest.mark.asyncio
    async def test_a_failed_runner_setup_closes_the_socket_and_sweeps_backends(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A failure in the middle startup span releases every claimed resource."""
        reserved_socket = _fake_reserved_socket()
        runner = SimpleNamespace(
            setup=AsyncMock(side_effect=asyncio.CancelledError("setup cancelled")),
            cleanup=AsyncMock(),
        )
        sweep = AsyncMock()
        monkeypatch.setattr(srv, "build_hardened_runner", MagicMock(return_value=runner))
        monkeypatch.setattr(srv, "_stop_spawned_backends", sweep)

        try:
            with pytest.raises(asyncio.CancelledError, match="setup cancelled"):
                await self._start_dashboard_for_failure(
                    tmp_path,
                    monkeypatch,
                    reserved_socket=reserved_socket,
                )
            runner.cleanup.assert_awaited_once_with()
            sweep.assert_awaited_once_with()
            reserved_socket.close.assert_called_once_with()
        finally:
            await _cancel_stray_tasks()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("which", ["primary", "entry"])
    async def test_a_listener_closed_before_its_guard_was_armed_stops_the_start(
        self, tmp_path: Path, monkeypatch, which: str
    ) -> None:
        """The start publishes nothing and releases what it holds.

        The gateway's own listener exits with status 69; an entry listener stops the
        start as an entry port that cannot be bound does.
        """
        from kiro_crew.dashboard import entry_gate
        from kiro_crew.dashboard.listener_guard import LISTENER_LOST_EXIT_CODE

        reserved_socket = _fake_reserved_socket()
        runner = SimpleNamespace(setup=AsyncMock(), cleanup=AsyncMock())
        sweep = AsyncMock()
        published = MagicMock()
        states: list[Any] = []
        monkeypatch.setattr(srv, "build_hardened_runner", MagicMock(return_value=runner))
        monkeypatch.setattr(srv, "_stop_spawned_backends", sweep)
        monkeypatch.setattr(srv, "_write_instance_credentials", published)
        monkeypatch.setattr(srv, "_kick_crewmate_prune", published)
        order: list[str] = []
        runner.cleanup.side_effect = lambda: order.append("cleanup")

        def _guard(name: str) -> SimpleNamespace:
            return SimpleNamespace(stop=lambda: order.append(name))

        def _closed(state: Any) -> str:
            # The guards a Windows start would have armed by now, oldest first.
            state._listener_guard = _guard("primary")
            state._entry_listener_guards = [_guard("entry 127.0.0.1"), _guard("entry ::1")]
            states.append(state)
            return which

        monkeypatch.setattr(srv, "_listener_closed_before_arming", _closed)
        expected = SystemExit if which == "primary" else entry_gate.EntryPortError

        try:
            with pytest.raises(expected) as stopped:
                await self._start_dashboard_for_failure(
                    tmp_path,
                    monkeypatch,
                    reserved_socket=reserved_socket,
                )
            if which == "primary":
                assert stopped.value.code == LISTENER_LOST_EXIT_CODE == 69
            assert len(states) == 1
            # Every guard is stopped, newest first, before the cleanup's first await.
            assert order == ["entry ::1", "entry 127.0.0.1", "primary", "cleanup"]
            published.assert_not_called()
            assert states[0]._listener_bound_port == 0
            runner.cleanup.assert_awaited_once_with()
            sweep.assert_awaited_once_with()
            reserved_socket.close.assert_called_once_with()
        finally:
            await _cancel_stray_tasks()

    @pytest.mark.asyncio
    async def test_a_wrong_entry_port_stops_the_start_before_any_backend_or_serve(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A dashboard.entry_port that can never be served stops the boot first.

        The gateway's own port is the wrong value here, a refusal on every platform.
        """
        from kiro_crew.dashboard import entry_gate

        reserved_socket = _fake_reserved_socket()
        (tmp_path / "config.json").write_text(
            json.dumps({"dashboard": {"entry_port": reserved_socket.getsockname()[1]}})
        )
        build_runner = MagicMock()
        monkeypatch.setattr(srv, "build_hardened_runner", build_runner)
        spawn = MagicMock(return_value=[])
        try:
            with pytest.raises(entry_gate.EntryPortError):
                await self._start_dashboard_for_failure(
                    tmp_path,
                    monkeypatch,
                    reserved_socket=reserved_socket,
                    backend_start_side_effect=spawn,
                )
            spawn.assert_not_called()
            build_runner.assert_not_called()
            reserved_socket.close.assert_called_once_with()
        finally:
            await _cancel_stray_tasks()

    @pytest.mark.asyncio
    async def test_a_partial_spawn_failure_sweeps_recorded_backends(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A spawn pass that raises after one child is recorded still sweeps it."""
        import kiro_crew.apps.backend as backend_mod

        reserved_socket = _fake_reserved_socket()
        swept_names: list[list[str]] = []

        async def _sweep() -> None:
            swept_names.append(backend_mod.spawned_backend_names())

        sweep = AsyncMock(side_effect=_sweep)
        monkeypatch.setattr(srv, "_stop_spawned_backends", sweep)

        def _partial_spawn() -> list[str]:
            monkeypatch.setitem(
                backend_mod._processes,
                "partial-app",
                backend_mod.AppProcess(
                    app_name="partial-app",
                    pid=123,
                    proc=MagicMock(),
                ),
            )
            assert "partial-app" in backend_mod.spawned_backend_names()
            raise RuntimeError("spawn boom")

        try:
            with pytest.raises(RuntimeError, match="spawn boom"):
                await self._start_dashboard_for_failure(
                    tmp_path,
                    monkeypatch,
                    reserved_socket=reserved_socket,
                    backend_start_side_effect=_partial_spawn,
                )
            sweep.assert_awaited_once_with()
            assert swept_names and "partial-app" in swept_names[0]
            reserved_socket.close.assert_called_once_with()
        finally:
            await _cancel_stray_tasks()

    @pytest.mark.asyncio
    async def test_a_failed_listen_stops_the_spawned_backends(self, tmp_path, monkeypatch) -> None:
        """A boot that cannot start serving sweeps its spawned backends.

        Backends spawn after the reservation, so their origin is real — but a
        gateway whose SockSite fails to start will never answer at it. The
        boot must run runner.cleanup() (whose _hooks_shutdown sweep stops this
        process's backends) before propagating.
        """
        import kiro_crew.config.loader as _loader
        import kiro_crew.dashboard.state as _st

        monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
        monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(srv, "_start_unix_site", AsyncMock(return_value=None))
        monkeypatch.setattr(
            srv,
            "_reserve_dashboard_port",
            AsyncMock(return_value=_fake_reserved_socket()),
        )
        monkeypatch.setattr(srv.web, "SockSite", MagicMock(side_effect=RuntimeError("listen boom")))
        spies = _neutralise_outside_process_work(monkeypatch)
        states = _record_states(monkeypatch)
        for _leak_key in (
            "KIROCREW_BOUND_PORT",
            "KIROCREW_BOUND_HOST",
        ):
            _prior = os.environ.get(_leak_key)
            monkeypatch.setenv(_leak_key, "" if _prior is None else _prior)
            if _prior is None:
                monkeypatch.delenv(_leak_key, raising=False)

        sessions = MagicMock(count=0)
        sessions.remove = AsyncMock()
        sessions.get_pid = MagicMock(return_value=None)
        sessions.any_active_turn = MagicMock(return_value=False)
        try:
            with pytest.raises(RuntimeError, match="listen boom"):
                await srv.start_dashboard(
                    sessions=sessions,
                    crons=MagicMock(
                        list_jobs=MagicMock(return_value=[]),
                        list_jobs_async=AsyncMock(return_value=[]),
                        status=MagicMock(return_value={}),
                    ),
                    lessons=MagicMock(load_all=MagicMock(return_value=[])),
                    port=0,
                )
            # runner.cleanup() dispatches on_cleanup, whose _hooks_shutdown
            # awaits on_gateway_shutdown -- the observable proof the sweep ran.
            spies["on_gateway_shutdown"].assert_awaited()
        finally:
            await _cancel_stray_tasks()
            for state in states:
                _release_process_handles(state)

    @pytest.mark.asyncio
    async def test_the_app_is_wired_and_reports_ready(self, tmp_path, monkeypatch) -> None:
        """Readiness is published at the boot-to-ready boundary, last.

        ``state.ready`` is the flag the desktop app waits on, so it must be true
        only once every startup step above it has completed.
        """
        async with _dashboard(tmp_path, monkeypatch) as (runner, state, _spies):
            assert state.ready is True
            assert runner.app["state"] is state
            assert runner.app["port"] == 0
            assert state.resume_channel_agents is None

    @staticmethod
    def _seed_closed_note(tmp_path: Path) -> list[tuple[str, str | None]]:
        """Store what an earlier run left: its closed-port note and two others.

        Returns the two notes a start must keep, as ``(source, key)``.
        """
        from kiro_crew.dashboard import entry_gate

        rows = [
            ("system", entry_gate.CLOSED_KEY, "critical"),
            ("system", "config-syntax", "critical"),
            ("system", None, "default"),
        ]
        (tmp_path / "notifications.jsonl").write_text(
            "".join(
                json.dumps(
                    {
                        "id": f"note-{index}",
                        "ts": "2026-11-25T00:00:00+00:00",
                        "source": source,
                        "channel": "system.agent",
                        "priority": priority,
                        "title": f"note {index}",
                        "body": "",
                        **({} if key is None else {"key": key}),
                    }
                )
                + "\n"
                for index, (source, key, priority) in enumerate(rows)
            )
        )
        return [(source, key) for source, key, _priority in rows[1:]]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("entry_port", [0, 18443])
    async def test_a_start_removes_the_closed_port_note_of_an_earlier_run(
        self, entry_port, tmp_path, monkeypatch
    ) -> None:
        """The port is open again, or the owner set it to 0: the old note is gone.

        The entry listeners are not bound here; the start is past the entry port
        either way, and every other note is kept.
        """
        from kiro_crew.dashboard import entry_gate
        from kiro_crew.dashboard.state import _load_notifications

        kept = self._seed_closed_note(tmp_path)
        (tmp_path / "config.json").write_text(json.dumps({"dashboard": {"entry_port": entry_port}}))
        opened = AsyncMock(return_value=[])
        monkeypatch.setattr(entry_gate, "start", opened)
        async with _dashboard(tmp_path, monkeypatch) as (_runner, state, _spies):
            assert opened.await_args.args[2] == entry_port
            assert state.ready is True
            assert [(n["source"], n.get("key")) for n in state._notification_log] == kept
            assert [(n["source"], n.get("key")) for n in _load_notifications()] == kept

    @pytest.mark.asyncio
    async def test_a_closed_port_note_that_cannot_be_removed_does_not_stop_the_start(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.dashboard import entry_gate
        from kiro_crew.dashboard.state import DashboardState

        kept = self._seed_closed_note(tmp_path)
        monkeypatch.setattr(
            DashboardState,
            "dismiss_notification",
            AsyncMock(side_effect=OSError("read-only data home")),
        )
        async with _dashboard(tmp_path, monkeypatch) as (_runner, state, _spies):
            assert state.ready is True
            assert [(n["source"], n.get("key")) for n in state._notification_log] == [
                ("system", entry_gate.CLOSED_KEY),
                *kept,
            ]

    @pytest.mark.asyncio
    async def test_the_knowledge_store_is_built_off_the_loop(self, tmp_path, monkeypatch) -> None:
        """Its constructor prepares and opens SQLite files, which must not run on the loop.

        Route registration reads the lazy store, so the boot builds it on a
        worker first; this records which thread ran the constructor.
        """
        import kiro_crew.dashboard.state as _st

        loop_thread = threading.get_ident()
        built_on: list[int] = []
        real_open = _st.KnowledgeStore.open_recovering

        def _recording_open(*args: Any, **kwargs: Any) -> Any:
            built_on.append(threading.get_ident())
            return real_open(*args, **kwargs)

        monkeypatch.setattr(_st.KnowledgeStore, "open_recovering", _recording_open)
        async with _dashboard(tmp_path, monkeypatch) as (_runner, state, _spies):
            assert state._knowledge_store is not None
        assert len(built_on) == 1
        assert built_on[0] != loop_thread

    @pytest.mark.asyncio
    async def test_every_app_backend_starts_in_one_wave_before_setup(
        self, tmp_path, monkeypatch
    ) -> None:
        """One wave, before ``runner.setup()``, so startup hooks find their backend running.

        Under the reservation it already sees ``KIROCREW_BOUND_PORT`` (pinned by
        ``test_backends_spawn_with_the_reserved_ports_evidence_exported``), so a bound-port
        backend such as Dev Fleet needs no second wave after the bind.
        """
        seen: dict[str, int] = {}
        real_setup = web.AppRunner.setup

        async def _setup(self_runner):
            seen["waves_before_setup"] = srv.start_enabled_app_backends.call_count
            return await real_setup(self_runner)

        monkeypatch.setattr(web.AppRunner, "setup", _setup)
        async with _dashboard(tmp_path, monkeypatch) as (_runner, _state, spies):
            assert seen == {"waves_before_setup": 1}
            assert spies["start_enabled_app_backends"].call_count == 1
            assert not hasattr(srv, "start_deferred_app_backends")

    @pytest.mark.asyncio
    async def test_gateway_launch_can_defer_restored_channel_agents(
        self, tmp_path, monkeypatch
    ) -> None:
        prepared = asyncio.get_running_loop().create_future()
        prepared.set_result(None)
        schedule_memory = MagicMock(return_value=prepared)
        async with _dashboard(
            tmp_path,
            monkeypatch,
            defer_channel_agent_resume=True,
            schedule_memory_preparation=schedule_memory,
        ) as (_runner, state, _spies):
            assert callable(state.resume_channel_agents)
            assert state.memory_startup_task is prepared
            assert state.ready is True
            schedule_memory.assert_called_once_with(state)

    @pytest.mark.asyncio
    async def test_memory_preparation_is_published_before_session_restore_runs(
        self, tmp_path, monkeypatch
    ) -> None:
        """Memory preparation overlaps the restore instead of following it."""
        prepared = asyncio.get_running_loop().create_future()
        prepared.set_result(None)
        seen: dict[str, Any] = {}

        async def _restore(state, cfg) -> None:
            seen["task_at_restore"] = state.memory_startup_task
            seen["ready_at_restore"] = state.ready

        monkeypatch.setattr(srv, "_restore_dashboard_sessions", _restore)
        schedule_memory = MagicMock(return_value=prepared)
        async with _dashboard(
            tmp_path, monkeypatch, schedule_memory_preparation=schedule_memory
        ) as (_runner, state, _spies):
            assert seen == {"task_at_restore": prepared, "ready_at_restore": False}
            assert state.memory_startup_task is prepared
            schedule_memory.assert_called_once_with(state)

    @pytest.mark.asyncio
    async def test_the_mcp_and_dashboard_routes_are_both_mounted(
        self, tmp_path, monkeypatch
    ) -> None:
        """The dashboard serves the MCP surface as well as its own routes.

        A missing MCP route here is invisible in a browser and breaks every MCP
        tool call, so the inventory is asserted rather than inferred from the
        shared ``_register_mcp_routes`` helper being called.
        """
        async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
            routes = {
                (route.method, route.resource.canonical)
                for route in runner.app.router.routes()
                if route.resource is not None
            }

        for expected in (
            ("POST", "/api/spawn"),
            ("GET", "/api/crons"),
            ("POST", "/api/send-message"),
            ("GET", "/api/notifications"),
            ("GET", "/api/status"),
            ("GET", "/api/ws"),
        ):
            assert expected in routes, f"missing route: {expected}"

    @pytest.mark.asyncio
    async def test_the_middleware_chain_is_ordered_outermost_first(
        self, tmp_path, monkeypatch
    ) -> None:
        """Ordering is a security property, not a style choice.

        The deny-audit boundary must wrap the ``Host`` barrier, so every refused rebinding
        attempt is recorded by position rather than by each deny site calling the helper.
        """
        async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
            names = [getattr(mw, "__name__", type(mw).__name__) for mw in runner.app.middlewares]

        assert "host_validation_middleware" in names
        assert "sel_audit_middleware" in names
        assert names.index("host_validation_middleware") < names.index("sel_audit_middleware")
        assert "deny_audit_middleware" in names, "the pre-audit deny boundary is not installed"
        assert names.index("deny_audit_middleware") < names.index("host_validation_middleware")

    @pytest.mark.asyncio
    async def test_a_disallowed_host_is_refused_by_the_real_chain(
        self, tmp_path, monkeypatch
    ) -> None:
        """DNS-rebinding barrier, through the app's own middleware stack.

        Driven over the already-running app's handler rather than against the
        production listener: the same middlewares are installed on the app, and
        only an ephemeral loopback port is bound.
        """
        async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
            async with TestClient(_RunningAppServer(runner)) as client:
                resp = await client.get("/api/status", headers={"Host": "evil.example.com"})
                assert resp.status == 403
                assert "Host header not allowed" in await resp.text()

    @pytest.mark.asyncio
    async def test_security_headers_are_applied_to_a_real_response(
        self, tmp_path, monkeypatch
    ) -> None:
        """The header middleware is wired, not merely defined.

        Checked on a real response because ``_apply_security_headers`` is
        reached through the middleware chain — a header set on a helper nobody
        calls protects nothing.
        """
        async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
            async with TestClient(_RunningAppServer(runner)) as client:
                resp = await client.get("/api/status")
                csp = resp.headers["Content-Security-Policy"]
                assert "frame-ancestors 'self'" in csp
                assert resp.headers["X-Content-Type-Options"] == "nosniff"
                assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"

    @pytest.mark.asyncio
    async def test_lifecycle_hooks_are_registered_by_name(self, tmp_path, monkeypatch) -> None:
        """Every long-lived subsystem must have a teardown hook.

        Selected BY NAME, so a new hook cannot repoint a positional assertion. The tunnel
        hook must come first among product hooks: behind the instances teardown it can be
        starved by the shutdown deadline. Index 0 is aiohttp's own ``CleanupContext``.
        """
        async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
            cleanup = [hook.__name__ for hook in runner.app.on_cleanup]
            startup = [hook.__name__ for hook in runner.app.on_startup]

        later_hooks = (
            "_instances_shutdown",
            "_connections_warm_shutdown",
            "_prevent_sleep_shutdown",
            "_status_sink_shutdown",
            "_contrib_shutdown",
            "_kiro_prerequisite_shutdown",
            "_watchdog_shutdown",
            "_unlink_unix_socket",
        )
        for name in ("_tunnel_shutdown", *later_hooks):
            assert name in cleanup, f"missing on_cleanup hook: {name}"
        tunnel_at = cleanup.index("_tunnel_shutdown")
        for name in later_hooks:
            assert tunnel_at < cleanup.index(name), f"{name} would starve the tunnel teardown"
        for name in (
            "_instances_startup",
            "_contrib_startup",
            "_hooks_startup",
        ):
            assert name in startup, f"missing on_startup hook: {name}"
        # The warm scavenge is deliberately ABSENT from on_startup: those hooks run
        # inside runner.setup(), before the listener binds, so the scavenge is kicked
        # explicitly after _start_site instead (no-new-work-on-gateway-boot-path).
        assert "_connections_warm_startup" not in startup

    @pytest.mark.asyncio
    async def test_a_cross_origin_post_is_refused(self, tmp_path, monkeypatch) -> None:
        """The CSRF barrier is installed on the real chain.

        A state-changing request from a page the operator merely visited must not
        reach a handler: loopback is not a trust boundary, so the Origin check is
        what stands between any local web page and the gateway's own API.
        """
        async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
            async with TestClient(_RunningAppServer(runner)) as client:
                resp = await client.post(
                    "/api/notifications/clear",
                    json={},
                    headers={"Origin": "https://evil.example.com"},
                )
                assert resp.status == 403

    @pytest.mark.asyncio
    async def test_a_configured_url_joins_the_csrf_origin_set(self, tmp_path, monkeypatch) -> None:
        """A published URL widens the CSRF allowlist — but only behind token auth.

        ``dashboard.url`` means non-loopback reach; widening without token auth would accept
        unauthenticated state-changing requests from that origin.
        """
        url = "http://dash.example.com:5476"
        async with _dashboard(tmp_path, monkeypatch, dashboard_url=url, local_only=False) as (
            runner,
            _state,
            _spies,
        ):
            assert any(getattr(mw, "_is_token_auth", False) for mw in runner.app.middlewares)
            assert url in runner.app["allowed_origins"]

    @pytest.mark.asyncio
    async def test_cleanup_stops_the_tunnel_it_never_started(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """With the tunnel disabled no manager exists, so the provider is stopped directly.

        The on-demand link path starts a tunnel on the provider without a manager, so the
        hook must not bail out on ``state.tunnel_manager is None``.
        """
        provider = SimpleNamespace(stop=AsyncMock(), enabled=lambda: False)
        monkeypatch.setattr(
            srv,
            "current_context",
            lambda: SimpleNamespace(
                tunnel=provider,
                telemetry=SimpleNamespace(record_event=lambda *_a, **_k: None),
                dashboard=SimpleNamespace(start_services=AsyncMock(), stop_services=AsyncMock()),
            ),
        )

        runner, state, _spies = await _start_dashboard(tmp_path, monkeypatch)
        assert state.tunnel_manager is None
        await runner.cleanup()
        await _cancel_stray_tasks()
        _release_process_handles(state)

        provider.stop.assert_awaited()

    @staticmethod
    def _tunnel_enabled_context(monkeypatch) -> None:
        """Force the enable gate open so the tunnel setup call is reached.

        Driven through the context provider rather than by writing
        ``tunnel.enabled`` into the config, because ``start_dashboard`` ORs the
        two and the provider arm needs no config-cache handling.
        """
        monkeypatch.setattr(
            srv,
            "current_context",
            lambda: SimpleNamespace(
                tunnel=SimpleNamespace(stop=AsyncMock(), enabled=lambda: True),
                telemetry=SimpleNamespace(record_event=lambda *_a, **_k: None),
                dashboard=SimpleNamespace(start_services=AsyncMock(), stop_services=AsyncMock()),
            ),
        )

    @pytest.mark.asyncio
    async def test_no_tunnel_reaches_the_tunnel_gate(self, tmp_path: Path, monkeypatch) -> None:
        """A ``--no-tunnel`` process must not get a tunnel manager on its state.

        The flag is checked ahead of the enable gate, and read from process state because
        ``slack.allowlist`` opens a second door that never reaches ``setup_tunnel``.
        """
        from kiro_crew.tunnel import set_publish_disabled

        self._tunnel_enabled_context(monkeypatch)
        set_publish_disabled(True)
        try:
            runner, state, _spies = await _start_dashboard(tmp_path, monkeypatch)
            try:
                assert state.tunnel_manager is None
            finally:
                await runner.cleanup()
                await _cancel_stray_tasks()
                _release_process_handles(state)
        finally:
            set_publish_disabled(False)

    @pytest.mark.asyncio
    async def test_an_ordinary_gateway_still_asks_for_its_tunnel(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Without the flag the tunnel gate is still asked.

        Asserted at the call: ``setup_tunnel`` also returns None here for lack of token auth.
        """
        from kiro_crew.tunnel import set_publish_disabled

        self._tunnel_enabled_context(monkeypatch)
        set_publish_disabled(False)
        spy = AsyncMock(return_value=None)
        monkeypatch.setattr(srv, "setup_tunnel", spy)

        runner, state, _spies = await _start_dashboard(tmp_path, monkeypatch)
        try:
            spy.assert_awaited_once()
            assert spy.await_args.kwargs["allowed_origins"] == runner.app["allowed_origins"]
            assert state.tunnel_manager is None
        finally:
            await runner.cleanup()
            await _cancel_stray_tasks()
            _release_process_handles(state)


class TestGatewayShutdownIsGuaranteed:
    """A hung/raising reconciler
    stop must not skip on_gateway_shutdown() -- that sweep tears down app
    backends, so skipping it strands spawned processes past gateway exit."""

    @pytest.mark.asyncio
    async def test_on_gateway_shutdown_runs_even_if_stopping_the_poller_raises(
        self, tmp_path, monkeypatch
    ) -> None:
        async def _boom() -> None:
            raise RuntimeError("reconciler stop blew up")

        monkeypatch.setattr(srv, "stop_hook_reconciler", _boom)
        runner, state, spies = await _start_dashboard(tmp_path, monkeypatch)
        try:
            # cleanup dispatches _hooks_shutdown; the finally must still sweep.
            await runner.cleanup()
            spies["on_gateway_shutdown"].assert_awaited_once_with()
        finally:
            await _cancel_stray_tasks()
            _release_process_handles(state)


@pytest.mark.asyncio
async def test_a_task_that_swallows_its_cancel_fails_the_sweep_by_name(monkeypatch) -> None:
    """The sweep's wait is bounded, and names each task left and the line it waits on."""
    monkeypatch.setitem(globals(), "_HARNESS_EXECUTOR_JOIN_SECS", 0.05)
    release, waits = asyncio.Event(), asyncio.Event()

    async def _stubborn() -> None:
        while not release.is_set():
            try:
                waits.set()
                await release.wait()
            except asyncio.CancelledError:
                continue

    task = asyncio.create_task(_stubborn(), name="stubborn-loop")
    await await_until(waits)
    try:
        with pytest.raises(AssertionError, match=r"1 task\(s\) still ran.*\n.*stubborn-loop"):
            await _cancel_stray_tasks()
    finally:
        release.set()
        await await_until(task)


# Reservation ladder: Windows TIME_WAIT patience (no-live-holder EADDRINUSE)


@pytest.mark.asyncio
async def test_windows_time_wait_no_holder_stretches_the_reservation_ladder(
    monkeypatch: Any,
) -> None:
    """On Windows, EADDRINUSE with NO live holder out-waits TIME_WAIT.

    SO_EXCLUSIVEADDRUSE refuses a port in TIME_WAIT, which has no process to reclaim, so
    NO_HOLDER stretches the budget to _TIME_WAIT_BUDGET_SECS (TcpTimedWaitDelay).
    """
    from kiro_crew.dashboard.port_reclaim import NO_HOLDER

    fails = 10  # more than the short ladder's retries below

    real_bind_once = srv._bind_once
    calls: list[int] = []

    def flaky_bind(host: str, port: int) -> socket.socket:
        calls.append(1)
        if len(calls) <= fails:
            raise OSError(errno.EADDRINUSE, "address in use (TIME_WAIT remnant)")
        return real_bind_once(host, port)

    monkeypatch.setattr(srv, "_bind_once", flaky_bind)
    monkeypatch.setattr(srv.os, "name", "nt")
    sock = await srv._reserve_dashboard_port(
        "127.0.0.1",
        0,
        retries=3,
        delay=0.001,
        reclaim=AsyncMock(return_value=NO_HOLDER),
    )
    try:
        assert len(calls) == fails + 1  # survived past the 3-attempt ladder
    finally:
        sock.close()


@pytest.mark.asyncio
async def test_live_holder_keeps_the_short_reservation_ladder_on_windows(
    monkeypatch: Any,
) -> None:
    """A live foreign holder still fails fast on Windows.

    The TIME_WAIT stretch is scoped to the no-holder signature: when a real
    process owns the port, waiting four minutes cannot help and the short
    ladder's prompt SystemExit (with its actionable message) is the right
    outcome.
    """
    from kiro_crew.dashboard.port_reclaim import FOREIGN_HOLDER

    calls: list[int] = []

    def always_in_use(host: str, port: int) -> socket.socket:
        calls.append(1)
        raise OSError(errno.EADDRINUSE, "address in use (live holder)")

    monkeypatch.setattr(srv, "_bind_once", always_in_use)
    monkeypatch.setattr(srv.os, "name", "nt")
    with pytest.raises(SystemExit):
        await srv._reserve_dashboard_port(
            "127.0.0.1",
            0,
            retries=3,
            delay=0.001,
            reclaim=AsyncMock(return_value=FOREIGN_HOLDER),
        )
    assert len(calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome_name", ["UNAVAILABLE", "RECLAIM_FAILED"])
async def test_non_time_wait_outcomes_keep_the_short_ladder_on_windows(
    monkeypatch: Any, outcome_name: str
) -> None:
    """Only NO_HOLDER stretches the Windows ladder — nothing else.

    For UNAVAILABLE and RECLAIM_FAILED, waiting four minutes cannot free the port and
    would only stall boot.
    """
    from kiro_crew.dashboard import port_reclaim

    outcome = getattr(port_reclaim, outcome_name)
    calls: list[int] = []

    def always_in_use(host: str, port: int) -> socket.socket:
        calls.append(1)
        raise OSError(errno.EADDRINUSE, "address in use")

    monkeypatch.setattr(srv, "_bind_once", always_in_use)
    monkeypatch.setattr(srv.os, "name", "nt")
    # Shrink the stretch budget so a wrongly-stretched ladder shows up as a
    # call-count difference in milliseconds instead of a four-minute stall.
    monkeypatch.setattr(srv, "_TIME_WAIT_BUDGET_SECS", 0.006)
    with pytest.raises(SystemExit):
        await srv._reserve_dashboard_port(
            "127.0.0.1",
            0,
            retries=3,
            delay=0.001,
            reclaim=AsyncMock(return_value=outcome),
        )
    assert len(calls) == 3


# ── the harness's own teardown order ────────────────────────────────────


class TestTheHarnessJoinsStoreJobsBeforeClosing:
    """The teardown closes the store's connections only after the default pool has joined.

    A close under a live ``execute`` on the orphan-reclaim thread is a segfault that
    kills the xdist worker.
    """

    @pytest.mark.asyncio
    async def test_a_build_held_across_the_join_has_returned_before_the_close(
        self, tmp_path, monkeypatch
    ) -> None:
        """Hold the job until the harness starts joining the pool, then check at each close.

        The job is released only by the pool's ``shutdown``. While any default-pool thread
        is alive the close spy frees the build and skips the real close, so a broken harness
        is a named failure, not a segfault.
        """
        import concurrent.futures

        from kiro_crew.knowledge.store import KnowledgeStore

        entered = threading.Event()
        release = threading.Event()
        done = threading.Event()
        job_errors: list[BaseException] = []
        joined_at_close: list[bool] = []
        pools: list[Any] = []
        real_build = KnowledgeStore.ensure_fts_index_current
        real_close = KnowledgeStore._close_all_for_tests
        real_shutdown = concurrent.futures.ThreadPoolExecutor.shutdown
        loop = asyncio.get_running_loop()

        def _held_build(store: KnowledgeStore) -> None:
            try:
                entered.set()
                if not release.wait(_HARNESS_EXECUTOR_JOIN_SECS):
                    job_errors.append(
                        TimeoutError(
                            f"the harness did not join the default pool within "
                            f"{_HARNESS_EXECUTOR_JOIN_SECS:.0f}s, so the held build was never released"
                        )
                    )
                real_build(store)
            except BaseException as exc:  # noqa: BLE001 - recorded, asserted below
                job_errors.append(exc)
            finally:
                done.set()

        def _shutdown(self: Any, *args: Any, **kwargs: Any) -> Any:
            # Only the loop's default pool: the join is what releases the job.
            if self is getattr(loop, "_default_executor", None):
                pools.append(self)
                release.set()
            return real_shutdown(self, *args, **kwargs)

        def _pool_running() -> bool:
            # The pool the join shut down, or the live one if the harness never joined.
            pool = pools[0] if pools else getattr(loop, "_default_executor", None)
            return not done.is_set() or any(t.is_alive() for t in _pool_threads(pool))

        def _spy_close(store: KnowledgeStore) -> None:
            running = _pool_running()
            joined_at_close.append(not running)
            if running:
                # The harness reached the close while a default-pool thread is alive,
                # which the assertion below reports. Free the held build and leave the
                # connections open: a close now would land under a live ``execute``,
                # the crash this test is about.
                release.set()
                return None
            return real_close(store)

        monkeypatch.setattr(KnowledgeStore, "ensure_fts_index_current", _held_build)
        monkeypatch.setattr(KnowledgeStore, "_close_all_for_tests", _spy_close)
        monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "shutdown", _shutdown)
        runner, state, _spies = await _start_dashboard(tmp_path, monkeypatch)
        try:
            await async_wait_until(
                entered.is_set,
                timeout=_HARNESS_EXECUTOR_JOIN_SECS,
                describe=lambda: "the boot never reached the knowledge store's one-time builds",
            )
            await runner.cleanup()
            await _cancel_stray_tasks()
        finally:
            _release_process_handles(state)
        assert joined_at_close and all(joined_at_close), (
            f"the harness reached the knowledge store's close while the default pool's "
            f"jobs were still running (pool joined at each close: {joined_at_close!r})"
        )
        assert not job_errors, f"the held build failed under the harness: {job_errors!r}"

    def test_a_pool_without_its_thread_set_fails_by_name(self) -> None:
        """A pool missing ``_threads`` is a named failure, never an empty thread list."""
        import concurrent.futures

        assert _pool_threads(None) == ()
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            pool.submit(lambda: None).result()
            assert list(_pool_threads(pool)), "a pool that ran a job has a worker thread"
            threads = pool._threads
            del pool._threads
            try:
                with pytest.raises(AssertionError, match="no '_threads' attribute"):
                    _pool_threads(pool)
            finally:
                pool._threads = threads
        finally:
            pool.shutdown(wait=True)
