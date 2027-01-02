"""A stop signal and a backend spawn that has a child no record names yet.

A spawn publishes its record and its pidfile row a moment after it launches the child. A
gateway that stops in that moment must neither leave the child behind nor miss it: the
spawn refuses to launch once a stop is signalled, ends a child it already has, and the
stop waits until it has done so. No real process: the child is a ``Popen`` stand-in.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from apps_backend_coverage_helpers import _isolated_module_state  # noqa: F401
from apps_backend_coverage_helpers import spawn_root_fixture  # noqa: F401
from apps_backend_coverage_helpers import _FakeProc, _manifest

import kiro_crew.apps.backend as bmod
from kiro_crew import shutdown_event
from kiro_crew.apps import boot_start, hooks_integration
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, wait_until

#: How a stop reaches a spawn in flight: the signal the boot wave hands its spawns, the
#: gateway's own, an in-place restart's, which gives no signal to the process, or a stop of
#: the app, which takes the spawn's slot.
_STOPS = ("the start's", "the gateway's", "the restart's", "the app's")


class _Spawn:
    """One ``_start_app_backend`` call whose child and stop signal the test controls."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, stop: str) -> None:
        self._stop, self._signal = stop, threading.Event()
        self.child = _FakeProc(pid=4242)
        self.launched: list[int] = []
        self.killed: list[int] = []
        self.on_launch: Any = lambda: None
        monkeypatch.setattr(bmod, "get_app_manifest", lambda _n: _manifest("server.py"))
        monkeypatch.setattr(bmod, "popen_limited", self._popen)
        monkeypatch.setattr(bmod, "_own_spawned_tree", lambda *_a: True)
        monkeypatch.setattr(bmod, "_proc_start_time", lambda pid: f"start-{pid}")
        monkeypatch.setattr(bmod, "_start_health_supervisor", lambda *_a: None)
        monkeypatch.setattr(bmod, "_signal_backend_tree", self._kill)
        monkeypatch.setattr(bmod, "_SPAWN_SURVIVAL_INTERVAL", 0.01)

    def _popen(self, *_a: Any, **_kw: Any) -> _FakeProc:
        self.launched.append(self.child.pid)
        self.on_launch()
        return self.child

    def _kill(self, _name: str, proc: _FakeProc, *_a: Any) -> None:
        self.killed.append(proc.pid)
        proc.returncode = -15

    def stop(self) -> None:
        if self._stop == "the start's":
            self._signal.set()
        elif self._stop == "the gateway's":
            shutdown_event.set()
        elif self._stop == "the restart's":
            boot_start.request_stop()
        else:
            bmod.stop_app_backend("app")

    def run(self) -> Any:
        def _run() -> Any:
            if self._stop == "the start's":
                bmod._spawn_stopping.set(self._signal.is_set)
            return bmod._start_app_backend("app")

        return contextvars.copy_context().run(_run)


@pytest.fixture(params=_STOPS)
def spawn(request: Any, spawn_root: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    (spawn_root / "server.py").write_text("x = 1\n", encoding="utf-8")
    boot_start.arm(())
    yield _Spawn(monkeypatch, request.param)
    shutdown_event.clear()


def test_a_spawn_overtaken_by_a_stop_launches_nothing(
    spawn: _Spawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An app that installs its dependencies first reaches its launch minutes later, when
    the gateway may be past waiting for anything."""

    def _provisioned(argv: list[str], **_kw: Any) -> tuple[list[str], None]:
        spawn.stop()
        return list(argv), None

    monkeypatch.setattr(bmod, "wrap_argv", _provisioned)
    assert spawn.run() is None
    assert spawn.launched == []
    assert "app" not in bmod._processes and "app" not in bmod._allocated_ports


def test_a_stop_while_the_child_is_watched_ends_it_at_once(
    spawn: _Spawn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the next poll, not at the end of the window: the clock never reaches it."""
    naps: list[float] = []

    def _nap(secs: float) -> None:
        naps.append(secs)
        assert len(naps) < 5, "the withdrawn spawn sat out its survival window"

    monkeypatch.setattr(
        bmod, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=_nap, time=lambda: 0.0)
    )
    spawn.on_launch = spawn.stop
    assert spawn.run() is None
    assert len(naps) == 1
    assert (spawn.launched, spawn.killed) == ([4242], [4242])
    assert "app" not in bmod._processes
    assert bmod._read_pidfile() == {}
    assert bmod._launches == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("sweep", ["_stop_spawned_backends", "stop_spawned_backends_at_exit"])
async def test_a_sweep_reads_the_backends_once_no_child_is_unrecorded(
    spawn_root: Any, monkeypatch: pytest.MonkeyPatch, sweep: str
) -> None:
    """Both sweeps at gateway shutdown stop what the process table names. A child launched
    but not published yet is in no table, and the hard exit would leave it running with no
    pidfile row to find it by."""
    (spawn_root / "server.py").write_text("x = 1\n", encoding="utf-8")
    spawn = _Spawn(monkeypatch, "none")
    launched, watched = threading.Event(), threading.Event()
    spawn.on_launch = launched.set
    monkeypatch.setattr(bmod, "_survived_spawn", lambda *_a: watched.wait(FALLBACK_TIMEOUT_SECS))
    stopped: list[str] = []
    monkeypatch.setattr(hooks_integration, "stop_app_backend", lambda n: bool(stopped.append(n)))
    wait_for_launches = hooks_integration.wait_for_launches

    def _waiting(timeout: float) -> list[str]:
        # The sweep has begun, and nothing is on record: only now may the spawn go on.
        assert bmod.spawned_backend_names() == []
        assert list(bmod._launches.values()) == ["app"]
        watched.set()
        return wait_for_launches(timeout)

    monkeypatch.setattr(hooks_integration, "wait_for_launches", _waiting)
    monkeypatch.setattr(boot_start, "LAUNCH_SETTLE_SECS", FALLBACK_TIMEOUT_SECS)
    spawning = asyncio.create_task(asyncio.to_thread(bmod._start_app_backend, "app"))
    try:
        await await_until(asyncio.create_task(asyncio.to_thread(wait_until, launched.is_set)))
        await await_until(asyncio.create_task(getattr(hooks_integration, sweep)()))
    finally:
        watched.set()
        await await_until(spawning)
    assert stopped == ["app"]


@pytest.mark.asyncio
async def test_a_restart_leaves_no_child_without_a_pidfile_row(
    spawn_root: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exec keeps the pid and runs no cleanup hook. The next image finds an earlier
    backend by its pidfile row alone, so one it cannot find keeps its port and the app's
    secret for good, beside the one that image starts."""
    (spawn_root / "server.py").write_text("x = 1\n", encoding="utf-8")
    boot_start.arm([{"name": "app"}])
    spawn = _Spawn(monkeypatch, "none")
    launched = threading.Event()
    spawn.on_launch = launched.set
    monkeypatch.setattr(bmod, "_port_is_listening", lambda _port: False)
    # The survival window never ends, and its first poll comes once the stop was asked for.
    clock = SimpleNamespace(
        monotonic=lambda: 0.0, sleep=lambda _s: wait_until(boot_start.stopping), time=lambda: 0.0
    )
    monkeypatch.setattr(bmod, "time", clock)
    monkeypatch.setattr(boot_start, "LAUNCH_SETTLE_SECS", FALLBACK_TIMEOUT_SECS)
    spawning = asyncio.create_task(asyncio.to_thread(bmod._start_app_backend, "app"))
    await await_until(asyncio.create_task(asyncio.to_thread(wait_until, launched.is_set)))
    await await_until(asyncio.create_task(boot_start.stop_before_exec()))
    assert (bmod._launches, spawn.killed) == ({}, [4242])
    assert await await_until(spawning) is None
    assert bmod._read_pidfile() == {}


def test_an_apps_start_hands_its_stop_signal_to_the_spawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed start stops its own apps without the gateway's signal."""
    stop = threading.Event()
    seen: list[tuple[bool, bool]] = []

    def _start(_name: str) -> None:
        before = bmod._spawn_withdrawn()
        stop.set()
        seen.append((before, bmod._spawn_withdrawn()))

    monkeypatch.setattr(bmod, "start_app_backend", _start)
    assert bmod._start_backends(["app"], stopping=lambda _n: stop.is_set()) == []
    assert seen == [(False, True)]
    assert not bmod._spawn_withdrawn(), "the signal is that one spawn's"
