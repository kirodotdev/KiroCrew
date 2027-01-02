"""The private desktop's owner (``private_desktop``), driven through fake programs.

The owner runs its real thread, its real generation folders under ``tmp_path`` and its
real peer guard registration; what it reaches outside itself goes through
:class:`private_desktop.Ports`, replaced by the fake world of
``computer_use_private_desktop_helpers``. Every wait is on the owner's own condition,
bounded by ``default_timeout()``. Its folders are tested in the ``_folders`` sibling.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from computer_use_atspi_fake import FakeAtspiBus
from computer_use_private_desktop_helpers import (  # noqa: F401 -- fixtures are requested by name
    _APP,
    _BASE,
    _DISPLAY,
    _HELPERS,
    _PROGRAMS,
    _SECRET,
    _app_env,
    _barrier,
    _closed,
    _running,
    _start,
    _stop,
    _wait,
    _World,
    owner_fixture,
    world_fixture,
)

from kiro_crew import (
    _process_group_supervisor,
    dbus_client,
    pre_exec_stops,
    session_pid,
    session_pid_tracking,
    supervised_tree,
)
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import enable_state, lifecycle_hooks
from kiro_crew.computer_use import private_desktop as pd
from kiro_crew.computer_use import private_desktop_host as host
from kiro_crew.computer_use import private_desktop_spawn as spawn
from kiro_crew.computer_use import x11_wire
from kiro_crew.computer_use.types import PLATFORM_LINUX, PLATFORM_MACOS
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(
    not hasattr(select, "poll") or sys.platform == "win32", reason="the owner polls pipes"
)


# Starts.


def test_one_start_serves_every_caller_at_once(world: _World, owner: pd.Owner) -> None:
    answers: list[pd.Snapshot] = []
    threads = [threading.Thread(target=lambda: answers.append(_start(owner))) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(default_timeout())
    assert [a.state for a in answers] == [pd.STATE_RUNNING] * 8
    assert world.names() == _HELPERS
    assert [a[0] for a in world.audits] == [pd.OUTCOME_START]
    assert answers[0].display == _DISPLAY


def test_each_helper_starts_in_root_with_only_the_desktops_environment(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    gen_root = _running(owner).root
    for item in world.spawned:
        assert item.cwd == "/" and item.exec_path is None
        joined = "\n".join(item.env.values())
        assert _SECRET not in joined and "/home/someone" not in joined
        assert item.env["HOME"].startswith(gen_root + os.sep)
    xvfb, bus, launcher = world.spawned
    assert len(xvfb.pass_fds) == 2 and len(bus.pass_fds) == 1 and launcher.pass_fds == ()
    assert "DISPLAY" not in xvfb.env and launcher.env["DISPLAY"] == f":{_DISPLAY}"


def test_the_tree_spawn_is_tied_to_this_process_and_discards_output(monkeypatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(pd, "spawn_supervised", lambda argv, **kw: calls.append((argv, kw)))
    pd._spawn_tree(["/usr/bin/Xvfb"], env={}, pass_fds=(5,), exec_path=None, cwd="/")
    [(argv, kwargs)] = calls
    assert argv == ["/usr/bin/Xvfb"]
    assert kwargs == {
        "env": {},
        "pass_fds": (5,),
        "log": subprocess.DEVNULL,
        "exec_path": None,
        "parent_death": True,
        "cwd": "/",
    }


def test_the_display_is_guarded_and_checked_before_it_is_published(world, owner) -> None:
    seen: list[tuple[str, bool]] = []
    world.on_check = lambda: seen.append(
        (owner._snapshot.state, x11_wire._peer_guard(_DISPLAY) is not None)
    )
    assert _start(owner).state == pd.STATE_RUNNING
    assert seen == [(pd.STATE_STARTING, True)]
    _stop(world, owner)
    assert x11_wire._peer_guard(_DISPLAY) is None


def test_a_start_reads_starting_from_the_moment_it_is_asked(world, owner, monkeypatch) -> None:
    entered, go = threading.Event(), threading.Event()

    def available(**_kw: object) -> host.Availability:
        entered.set()
        assert go.wait(default_timeout())
        return world.available

    monkeypatch.setattr(owner._ports, "availability", available)
    with owner._lock:
        owner._pending_start = pd.TRIGGER_OWNER  # asked, not yet taken by the owner thread
    assert (owner.status().state, owner.status().reason) == (pd.STATE_STARTING, pd.TEXT_STARTING)
    owner._post(("start",))
    assert entered.wait(default_timeout())  # taken: the host check runs
    assert owner._pending_start is None and owner.status().state == pd.STATE_STARTING
    go.set()
    assert _wait(owner, lambda s: s.state == pd.STATE_RUNNING).display == _DISPLAY


def test_a_start_that_raises_ends_failed_rather_than_starting(world, owner, monkeypatch) -> None:
    monkeypatch.setattr(owner._ports, "availability", None)  # calling it raises TypeError
    assert (_start(owner).state, owner.status().reason) == (pd.STATE_FAILED, "TypeError")
    assert world.spawned == []


def test_the_guard_passes_only_the_pinned_xvfb_while_it_runs(world, owner, monkeypatch) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    guard = x11_wire._peer_guard(_DISPLAY)
    assert guard is not None
    xvfb_main = world.spawned[0].proc.pid + 1
    sock = SimpleNamespace()
    peers = {"pid": xvfb_main}
    monkeypatch.setattr(
        pd.platform_compat, "unix_socket_peer_credentials", lambda _s: (peers["pid"], 0)
    )
    assert guard(sock) is True
    peers["pid"] = xvfb_main + 5
    assert guard(sock) is False
    peers["pid"] = xvfb_main
    os.write(world.ends[xvfb_main], b"x")
    assert guard(sock) is False


def test_a_failed_display_check_ends_every_tree_and_says_why(world, owner) -> None:
    def refuse() -> None:
        raise spawn.StartFailed("the screen is wrong")

    world.on_check = refuse
    answer = _start(owner)
    assert (answer.state, answer.reason) == (pd.STATE_FAILED, "the screen is wrong")
    assert world.names() == ["xvfb"] and world.every_control_closed()
    assert [e for e in os.listdir(world.leaf) if e.startswith("g")] == []
    assert x11_wire._peer_guard(_DISPLAY) is None
    assert [a[0] for a in world.audits] == [pd.OUTCOME_CRASH]


def test_turning_the_key_off_during_a_start_never_publishes_it(world, owner) -> None:
    world.on_check = lambda: setattr(world, "wanted", False)
    assert _start(owner).state != pd.STATE_RUNNING
    # Off is the block's, for the key alone (private_desktop_setup.view); the owner says idle.
    assert owner.status().state == pd.STATE_IDLE
    assert [a[0] for a in world.audits] == [pd.OUTCOME_STOP]
    assert world.every_control_closed() and owner.session_env(_BASE).get("DISPLAY") is None


def test_a_stopping_gateway_never_publishes_a_start_in_progress(world, owner) -> None:
    world.on_check = lambda: setattr(owner, "_fenced", True)
    answer = _start(owner)
    assert (answer.state, answer.reason) == (pd.STATE_FAILED, pd.TEXT_STOPPING)
    assert world.names() == ["xvfb"] and world.every_control_closed()


def test_a_start_asked_for_after_the_fence_spawns_nothing(world, owner) -> None:
    world.on_check = lambda: setattr(owner, "_fenced", True)
    assert _start(owner).reason == pd.TEXT_STOPPING
    with owner._changed:
        answers = owner._answers
    owner.request_start(pd.TRIGGER_OWNER)
    with owner._changed:
        assert owner._changed.wait_for(lambda: owner._answers > answers, default_timeout())
        assert owner._snapshot.reason == pd.TEXT_STOPPING
    assert world.names() == ["xvfb"]


def test_after_cleanup_nothing_starts(world, owner) -> None:
    owner.shutdown()
    assert owner.armed()
    assert (_start(owner).state, _start(owner).reason) == (
        pd.STATE_UNAVAILABLE,
        pd.TEXT_NOT_RUNNING,
    )
    owner.request_start(pd.TRIGGER_OWNER)
    with pytest.raises(pd.Refused):
        owner.spawn_app(_APP, {})
    assert world.spawned == []


def test_an_unarmed_owner_answers_at_once(world) -> None:
    """Only a gateway arms its owner, so another process is told whose desktop it is."""
    unarmed = pd.Owner(world.ports())
    assert not unarmed.armed()
    assert (_start(unarmed).state, _start(unarmed).reason) == (
        pd.STATE_UNAVAILABLE,
        pd.ERR_GATEWAY_ONLY,
    )
    with pytest.raises(pd.Refused):
        unarmed.spawn_app(_APP, {})
    assert world.spawned == []


def test_a_read_a_save_and_the_monitor_never_start_it(world, owner) -> None:
    for trigger in (pd.TRIGGER_SAVE, pd.TRIGGER_MONITOR, pd.TRIGGER_SHUTDOWN):
        owner.request_start(trigger)
        owner.request_reconcile(trigger)
    assert owner.status().state == pd.STATE_IDLE
    _barrier(owner)
    assert world.spawned == []


def test_a_host_the_check_refuses_never_starts(world, owner) -> None:
    world.available = host.Availability(False, host.REFUSED_ROOT, host.ERR_ROOT, programs=_PROGRAMS)
    answer = _start(owner)
    assert (answer.state, answer.reason) == (pd.STATE_UNAVAILABLE, host.ERR_ROOT)
    world.live_error = True
    world.available = host.Availability(True, programs=_PROGRAMS)
    answer = _start(owner)
    assert answer.reason == host.ERR_UNCONFINED_SESSION
    assert world.spawned == []


def test_the_accessibility_bus_is_the_address_its_owner_gives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session bus is asked whether the launcher owns its name, then its address."""
    gen = spawn.Generation(str(tmp_path), "0123abcd")
    address = f"unix:path={gen.run}/at-spi/bus_0,guid=0123456789abcdef"
    session = FakeAtspiBus(a11y_address=address)
    monkeypatch.setattr(dbus_client, "connect", lambda *_args, **_kwargs: session)
    assert pd._a11y_ready(gen, "unix:path=/nowhere/bus", 0.0) == address
    assert [call[3] for call in session.calls] == ["NameHasOwner", "GetAddress"]
    assert session.closed


def test_an_accessibility_bus_nobody_owns_yet_is_never_asked_its_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Until the launcher owns its name the start waits, and a passed deadline ends it."""
    gen = spawn.Generation(str(tmp_path), "0123abcd")
    session = FakeAtspiBus(a11y_owned=False)
    monkeypatch.setattr(dbus_client, "connect", lambda *_args, **_kwargs: session)
    with pytest.raises(spawn.StartFailed, match="did not start in time"):
        pd._a11y_ready(gen, "unix:path=/nowhere/bus", 0.0)
    assert [call[3] for call in session.calls] == ["NameHasOwner"]
    assert session.closed


def test_a_launcher_that_keeps_its_bus_outside_is_refused_for_good(
    world, owner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = tmp_path / "at-spi-bus-launcher"
    launcher.write_bytes(b"#!/bin/sh\n")
    world.available = host.Availability(
        True, programs=dataclasses.replace(_PROGRAMS, launcher=str(launcher))
    )
    asked: list[str] = []

    def availability(**kwargs: Any) -> host.Availability:
        asked.append(kwargs["refused_launcher"])
        return world.available

    def abstract(gen: spawn.Generation, _bus: str, _deadline: float) -> str:
        return spawn.a11y_address("unix:abstract=/tmp/dbus-x,guid=00", gen)

    monkeypatch.setattr(owner._ports, "availability", availability)
    monkeypatch.setattr(owner._ports, "a11y_ready", abstract)
    assert owner.offer().open and asked == [""]
    answer = _start(owner, pd.TRIGGER_OWNER)
    reason = host.ERR_A11Y_BUS_OUTSIDE.format(path=str(launcher))
    assert (answer.state, answer.reason) == (pd.STATE_UNAVAILABLE, reason)
    assert world.names() == _HELPERS and world.every_control_closed()
    assert [e for e in os.listdir(world.leaf) if e.startswith("g")] == []
    assert [a[0] for a in world.audits] == [pd.OUTCOME_CRASH]
    owner.offer()
    assert asked[-1] == host.file_identity(str(launcher)) != ""


def test_a_key_that_is_off_never_starts(world, owner) -> None:
    world.wanted = False
    assert _start(owner).state == pd.STATE_IDLE
    assert world.spawned == []
    # With Computer Use on, nothing the owner says names a cause: the key is off.
    assert (owner.status().state, owner.status().reason) == (pd.STATE_IDLE, "")


def test_computer_use_off_with_the_key_on_reads_idle_until_it_is_on_again(world, owner) -> None:
    """The owner never says off: off is the saved key's alone. Computer Use off leaves
    the desktop idle with that cause, and turning it on leaves no stale state behind."""
    world.wanted = world.computer_use_on = False
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_IDLE
    assert world.spawned == []
    off = owner.status()
    assert (off.state, off.reason) == (pd.STATE_IDLE, pd.TEXT_COMPUTER_USE_OFF)
    world.wanted = world.computer_use_on = True
    owner.request_reconcile(pd.TRIGGER_SAVE)
    _barrier(owner)
    on = owner.status()
    assert (on.state, on.reason) == (pd.STATE_IDLE, "")
    assert world.spawned == []


def test_a_start_with_computer_use_off_keeps_the_switch_on_and_stoppable(
    world, owner, monkeypatch
) -> None:
    """Start saves the key while Computer Use is off: the block reads on, not running,
    and once Computer Use is on it waits for the next call, so Settings can stop it."""
    from kiro_crew.computer_use import desktop_session
    from kiro_crew.computer_use import private_desktop_setup as pds
    from kiro_crew.computer_use import setup

    saved: list[dict] = []
    monkeypatch.setattr(enable_state, "save_state", lambda state: saved.append(dict(state)))
    monkeypatch.setattr(pd, "gateway_owner", lambda: owner)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    world.wanted = world.computer_use_on = False
    assert pds.start(lambda: {"enabled": False}) == ""
    keystone = saved[-1]
    _barrier(owner)

    def read(enabled: bool) -> "tuple[dict, dict]":
        found = pds.view(keystone)
        assert found is not None and found.on
        doc = setup.build_status(
            platform=PLATFORM_LINUX,
            keystone_enabled=enabled,
            locked=False,
            session=desktop_session.SessionInfo(desktop_session.KIND_NONE, "", False),
            private=found,
        )
        return found.block, doc

    block, doc = read(False)
    assert block["state"] == pd.STATE_IDLE and block["reason"] == pd.TEXT_COMPUTER_USE_OFF
    assert (doc["state"], doc["private_desktop"]["state"]) == ("disabled", pd.STATE_IDLE)
    keystone["enabled"] = True
    world.wanted = world.computer_use_on = True
    owner.request_reconcile(pd.TRIGGER_SAVE)
    _barrier(owner)
    block, doc = read(True)
    assert (block["state"], block["reason"]) == (pd.STATE_IDLE, "")
    assert (doc["state"], doc["user_action"]) == ("not_configured", pd.TEXT_NOT_STARTED)
    assert world.spawned == []


# The latch.


def test_three_starts_latch_until_the_owner_starts_it(world, owner) -> None:
    def refuse() -> None:
        raise spawn.StartFailed("no")

    world.on_check = refuse
    for _ in range(pd.LATCH_STARTS):
        assert _start(owner).state == pd.STATE_FAILED
    answer = _start(owner)
    assert (answer.state, answer.reason) == (pd.STATE_LATCHED, pd.TEXT_LATCHED)
    assert world.names() == ["xvfb"] * pd.LATCH_STARTS
    world.now = pd.LATCH_WINDOW_SECS * 2
    assert _start(owner).state == pd.STATE_LATCHED
    world.on_check = None
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING


def test_starts_older_than_the_window_do_not_latch(world, owner) -> None:
    def refuse() -> None:
        raise spawn.StartFailed("no")

    world.on_check = refuse
    for _ in range(pd.LATCH_STARTS):
        assert _start(owner).state == pd.STATE_FAILED
    world.now = pd.LATCH_WINDOW_SECS
    world.on_check = None
    assert _start(owner).state == pd.STATE_RUNNING


def test_owner_starts_never_count_toward_the_latch(world, owner) -> None:
    def refuse() -> None:
        raise spawn.StartFailed("no")

    world.on_check = refuse
    for _ in range(pd.LATCH_STARTS + 1):
        assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_FAILED
    for _ in range(pd.LATCH_STARTS):
        assert _start(owner).state == pd.STATE_FAILED
    assert _start(owner).state == pd.STATE_LATCHED


def test_the_owners_start_clears_the_starts_that_latched_it(world, owner) -> None:
    def refuse() -> None:
        raise spawn.StartFailed("no")

    world.on_check = refuse
    for _ in range(pd.LATCH_STARTS):
        assert _start(owner).state == pd.STATE_FAILED
    world.on_check = None
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
    _stop(world, owner)
    assert _start(owner).state == pd.STATE_RUNNING


def test_the_owners_start_takes_over_a_pending_one(world, owner) -> None:
    entered, release = threading.Event(), threading.Event()

    def refuse() -> None:
        raise spawn.StartFailed("no")

    def hold_then_refuse() -> None:
        entered.set()
        assert release.wait(default_timeout())
        world.on_check = None
        refuse()

    world.on_check = refuse
    for _ in range(pd.LATCH_STARTS - 1):
        assert _start(owner).state == pd.STATE_FAILED
    world.on_check = hold_then_refuse
    owner.request_start(pd.TRIGGER_DISPATCH)
    assert entered.wait(default_timeout())
    owner.request_start(pd.TRIGGER_DISPATCH)
    owner.request_start(pd.TRIGGER_OWNER)
    release.set()
    answer = _wait(owner, lambda s: s.state in (pd.STATE_RUNNING, pd.STATE_LATCHED))
    assert answer.state == pd.STATE_RUNNING


# Deaths and stops.


def test_a_helper_that_ends_fails_the_desktop_and_ends_every_tree(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    gen = _running(owner)
    owner.spawn_app(_APP, _app_env(owner))
    world.end(world.spawned[1].proc.pid + 1)
    answer = _wait(owner, lambda s: s.state == pd.STATE_FAILED)
    assert answer.reason == pd.ERR_HELPER_ENDED
    _barrier(owner)
    assert world.every_control_closed() and not os.path.exists(gen.root)
    assert world.resets == 1
    assert [a[0] for a in world.audits] == [pd.OUTCOME_START, pd.OUTCOME_CRASH]
    assert not owner.owns(_app_env(owner)) and owner.session_env(_BASE).get("DISPLAY") is None


def test_a_supervisor_that_ends_fails_the_desktop_too(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    world.end(world.spawned[2].proc.pid)
    assert _wait(owner, lambda s: s.state == pd.STATE_FAILED).reason == pd.ERR_HELPER_ENDED


def test_an_app_that_exits_leaves_the_desktop_running(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    owner.spawn_app(_APP, _app_env(owner))
    assert owner.status().apps == 1
    world.end(world.spawned[3].proc.pid, code=0)
    answer = _wait(owner, lambda s: s.apps == 0)
    assert answer.state == pd.STATE_RUNNING
    assert _closed(world.spawned[3].control)


def test_an_app_killed_by_a_signal_fails_the_desktop(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    owner.spawn_app(_APP, _app_env(owner))
    world.end(world.spawned[3].proc.pid, code=-9)
    assert _wait(owner, lambda s: s.state == pd.STATE_FAILED).reason == pd.ERR_HELPER_ENDED


def test_a_stop_that_cannot_end_a_tree_is_stuck_until_its_session_empties(world, owner) -> None:
    world.stuck = True
    assert _start(owner).state == pd.STATE_RUNNING
    sessions = {item.proc.pid for item in world.spawned}
    world.alive_sessions = set(sessions)
    _stop(world, owner)
    answer = _wait(owner, lambda s: s.state == pd.STATE_STUCK)
    assert answer.reason == pd.TEXT_STUCK
    assert world.audits[-1][0] == pd.OUTCOME_STUCK
    world.stuck = False
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_STUCK
    assert len(world.spawned) == 3
    world.alive_sessions = set()
    owner.request_reconcile(pd.TRIGGER_MONITOR)
    _wait(owner, lambda s: s.state == pd.STATE_IDLE)
    assert _start(owner).state == pd.STATE_RUNNING


@pytest.mark.parametrize("how", ["app-exited", "app-killed", "helper-ended", "unreadable"])
def test_a_stop_keeps_the_folder_while_a_session_runs_or_cannot_be_read(world, owner, how) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    gen = _running(owner)
    owner.spawn_app(_APP, _app_env(owner))
    pid = world.spawned[3 if how.startswith("app") else 0].proc.pid
    # What a supervisor started outlives it, or its session cannot be read.
    (world.unknown if how == "unreadable" else world.alive_sessions).add(pid)
    if how == "app-exited":
        world.end(pid, code=0)
        assert _wait(owner, lambda s: s.apps == 0).state == pd.STATE_RUNNING
    if how in ("app-exited", "unreadable"):
        _stop(world, owner)
    else:
        world.end(pid, code=-9 if how == "app-killed" else 0)
    assert _wait(owner, lambda s: s.state == pd.STATE_STUCK).reason == pd.TEXT_STUCK
    assert world.audits[-1][0] == pd.OUTCOME_STUCK and world.every_control_closed()
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_STUCK and len(world.spawned) == 4
    assert os.path.isdir(gen.root)
    world.alive_sessions, world.unknown = set(), set()
    owner.request_reconcile(pd.TRIGGER_MONITOR)
    _wait(owner, lambda s: s.state == pd.STATE_IDLE)
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
    assert not os.path.exists(gen.root)


def _fifo_read(read_end: int, timeout_ms: int) -> "bytes | None":
    """What the FIFO's holders wrote, ``b""`` once every one closed it, or ``None``."""
    watcher = select.poll()
    watcher.register(read_end, select.POLLIN | select.POLLHUP)
    return os.read(read_end, 4096) if watcher.poll(timeout_ms) else None


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not supervised_tree.can_stop_a_tree(),
    reason="a real supervised tree needs Linux pidfd support",
)
@pytest.mark.xdist_group(name="supervised_child_trees")
def test_a_real_app_child_that_outlives_its_killed_supervisor_keeps_the_desktop_stuck(
    world: _World, tmp_path: Path
) -> None:
    """The app runs under the real supervisor, pidfd and ``/proc``; the helpers are fakes.
    Its child holds a FIFO's write end, so end of file there says every holder ended."""
    real: set[int] = set()

    def spawn_tree(argv, *, env, pass_fds, exec_path, cwd):
        if exec_path is None:
            return world.spawn(argv, env=env, pass_fds=pass_fds, exec_path=exec_path, cwd=cwd)
        made = pd._spawn_tree(argv, env=env, pass_fds=pass_fds, exec_path=exec_path, cwd=cwd)
        real.add(made[0].pid)
        return made

    ports = dataclasses.replace(world.ports(), spawn_tree=spawn_tree)
    ports.pidfd_open = lambda pid: (
        _process_group_supervisor._pidfd_open(pid) if pid in real else world.pidfd_open(pid)
    )
    ports.census = lambda pid, **kw: spawn.census(pid) if pid in real else world.census(pid)
    bound_ms = int(default_timeout() * 1000)
    fifo = tmp_path / "holders"
    os.mkfifo(fifo, 0o600)
    read_end = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    owner = pd.Owner(ports)
    owner.arm()
    try:
        assert _start(owner).state == pd.STATE_RUNNING
        gen = _running(owner)
        script = f"exec 3>'{fifo}'; /bin/sleep 600 & echo r >&3; wait"
        owner.spawn_app(f"/bin/sh\0sh\0-c\0{script}", _app_env(owner))
        supervisor = owner._running.apps[0].proc  # type: ignore[union-attr]
        try:
            assert _fifo_read(read_end, bound_ms) == b"r\n"
            supervisor.kill()  # parent death then takes the shell, never its child
            assert _wait(owner, lambda s: s.state == pd.STATE_STUCK).reason == pd.TEXT_STUCK
            assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_STUCK
            assert os.path.isdir(gen.root) and _fifo_read(read_end, 0) is None
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(supervisor.pid, signal.SIGKILL)  # the child still holds the group id
        assert _fifo_read(read_end, bound_ms) == b""
        owner.request_reconcile(pd.TRIGGER_MONITOR)
        _wait(owner, lambda s: s.state == pd.STATE_IDLE)
        assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
        assert not os.path.exists(gen.root)
    finally:
        owner.shutdown()
        os.close(read_end)


def test_a_save_that_turns_the_key_off_stops_the_desktop(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    world.wanted = False
    owner.request_reconcile(pd.TRIGGER_SAVE)
    _wait(owner, lambda s: s.state == pd.STATE_IDLE)
    _barrier(owner)
    assert world.audits[-1][:2] == (pd.OUTCOME_STOP, pd.TRIGGER_SAVE)
    assert world.every_control_closed()


def test_the_monitor_stops_it_when_the_host_check_fails(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    world.available = host.Availability(False, host.REFUSED_MISSING, "gone")
    owner.request_reconcile(pd.TRIGGER_MONITOR)
    assert _wait(owner, lambda s: s.state == pd.STATE_IDLE).reason == "gone"


def test_a_program_that_left_its_group_fails_the_desktop(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    world.strays = {world.spawned[2].proc.pid}
    owner.request_reconcile(pd.TRIGGER_MONITOR)
    assert _wait(owner, lambda s: s.state == pd.STATE_FAILED).reason == pd.ERR_STRAYS


def test_a_start_with_a_stray_never_publishes(world, owner) -> None:
    world.strays = {UNALLOCATABLE_PID + 30}
    answer = _start(owner)
    assert (answer.state, answer.reason) == (pd.STATE_FAILED, pd.ERR_STRAYS)


def test_the_owner_never_signals_and_never_writes_the_environment(
    world, owner, monkeypatch
) -> None:
    def refuse(*_args: object) -> None:
        raise AssertionError("the owner signalled a process")

    monkeypatch.setattr(os, "kill", refuse)
    monkeypatch.setattr(os, "killpg", refuse)
    before = dict(os.environ)
    assert _start(owner).state == pd.STATE_RUNNING
    owner.spawn_app(_APP, _app_env(owner))
    world.end(world.spawned[0].proc.pid + 1)
    _wait(owner, lambda s: s.state == pd.STATE_FAILED)
    assert _start(owner).reason == pd.TEXT_STOPPED
    assert _start(owner).state == pd.STATE_RUNNING
    owner.shutdown()
    assert dict(os.environ) == before


@pytest.mark.parametrize("how", ["check", "pin"])
def test_a_failed_start_that_cannot_end_a_tree_is_stuck(world, owner, how) -> None:
    def refuse(*_pid: int) -> int:
        world.alive_sessions.update(item.proc.pid for item in world.spawned)
        raise spawn.StartFailed("no") if how == "check" else OSError("not pinned")

    world.stuck = how == "check"  # a failed check leaves a supervisor; a failed pin, a session
    world.on_check = refuse
    owner._ports.pidfd_open = world.pidfd_open if world.stuck else refuse
    answer = _start(owner)
    assert (answer.state, answer.reason) == (pd.STATE_STUCK, pd.TEXT_STUCK)
    assert world.audits[-1][0] == pd.OUTCOME_STUCK


@pytest.mark.parametrize("in_use", ["", "/etc/at-spi2/accessibility.conf"], ids=["none", "other"])
def test_a_launcher_reading_another_config_never_publishes(world, owner, in_use) -> None:
    world.a11y_in_use = in_use
    answer = _start(owner)
    assert answer.state == pd.STATE_FAILED and "config" in answer.reason
    assert world.every_control_closed()


# Apps.


def test_apps_start_in_their_home_with_the_desktops_environment(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    gen = _running(owner)
    assert owner.spawn_app(_APP, _app_env(owner)) == pd.CELLS[0]
    app = world.spawned[3]
    assert (app.exec_path, app.argv, app.cwd) == ("/usr/bin/gedit", ["gedit"], gen.home)
    assert app.env["DISPLAY"] == f":{_DISPLAY}" and app.env["XAUTHORITY"] == gen.xauthority
    assert app.env["AT_SPI_BUS_ADDRESS"].startswith(f"unix:path={gen.run}")
    assert _SECRET not in "\n".join(app.env.values())


def test_an_app_on_it_is_told_to_publish_and_a_browser_by_its_own_switch(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    for target in (_APP, "/usr/lib/firefox/firefox\0firefox"):
        owner.spawn_app(target, _app_env(owner))
    gedit, firefox = world.spawned[3:]
    assert "GNOME_ACCESSIBILITY" not in gedit.env
    assert firefox.env.get("GNOME_ACCESSIBILITY") == "1"
    for app in (gedit, firefox):
        assert app.env["QT_LINUX_ACCESSIBILITY_ALWAYS_ON"] == "1"


def test_each_app_goes_to_the_emptiest_cell(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    env = _app_env(owner)
    cells = [owner.spawn_app(_APP, env) for _ in range(5)]
    assert cells == [*pd.CELLS, pd.CELLS[0]]


def test_the_thirteenth_app_is_refused(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    env = _app_env(owner)
    for _ in range(pd.MAX_APPS):
        owner.spawn_app(_APP, env)
    with pytest.raises(pd.Refused, match="12 apps"):
        owner.spawn_app(_APP, env)
    assert world.names().count("app") == pd.MAX_APPS


def test_an_app_for_an_earlier_start_is_refused(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    old = _app_env(owner)
    _stop(world, owner)
    assert _start(owner).reason == pd.TEXT_STOPPED
    assert _start(owner).state == pd.STATE_RUNNING
    with pytest.raises(pd.Refused) as refused:
        owner.spawn_app(_APP, old)
    assert str(refused.value) == pd.ERR_STALE
    assert not owner.owns(_BASE) and owner.owns(_app_env(owner))


@pytest.mark.parametrize(
    "target",
    [
        "/usr/bin/flatpak\0flatpak\0run\0org.gnome.Calculator",
        "/usr/bin/snap\0/snap/bin/firefox",
    ],
    ids=["flatpak", "snap"],
)
def test_a_flatpak_or_snap_app_is_refused(world, owner, target: str) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    with pytest.raises(pd.Refused) as refused:
        owner.spawn_app(target, _app_env(owner))
    assert str(refused.value) == pd.ERR_OWN_SANDBOX
    assert world.names() == _HELPERS


def test_a_display_that_fails_the_probe_stops_the_desktop(world, owner, monkeypatch) -> None:
    assert _start(owner).state == pd.STATE_RUNNING

    def foreign(*_args: object, **_kwargs: object) -> None:
        raise x11_wire.X11ForeignSocket("not ours")

    monkeypatch.setattr(x11_wire, "connect_socket", foreign)
    with pytest.raises(pd.Refused) as refused:
        owner.spawn_app(_APP, _app_env(owner))
    assert str(refused.value) == pd.ERR_PROBE
    assert owner.status().state == pd.STATE_FAILED and world.names() == _HELPERS


@pytest.mark.parametrize(
    "refusal, missing", [(host.REFUSED_MISSING, True), (host.REFUSED_UNCONFINED_SESSION, False)]
)
def test_only_a_missing_program_waits_for_the_person(
    world, owner, monkeypatch, refusal: str, missing: bool
) -> None:
    from kiro_crew.computer_use.linux_driver import LinuxBackend

    monkeypatch.setattr(enable_state, "load_state", lambda: {"virtual_desktop": True})
    monkeypatch.setattr(pd, "peek_shared", lambda: owner)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    works = world.available
    world.available = host.Availability(False, refusal, "why")
    assert _start(owner).state == pd.STATE_FAILED
    assert owner.status().missing is missing
    assert pd.no_desktop_here(LinuxBackend()) is missing
    # Installed since: the next call starts it.
    world.available = works
    assert _start(owner).state == pd.STATE_RUNNING
    assert pd.no_desktop_here(LinuxBackend()) is False


# The offer.


def test_the_offer_is_read_once_per_window_and_says_what_is_missing(world) -> None:
    reads: list[int] = []
    no_desktop = {"value": True}

    def found() -> bool:
        reads.append(1)
        return no_desktop["value"]

    ports = world.ports()
    ports.no_desktop = found
    made = pd.Owner(ports)
    world.available = host.Availability(False, host.REFUSED_MISSING, "missing", ("Xvfb",))
    first = made.offer()
    assert first.open and first.text == pd.TEXT_OFFER_MISSING
    no_desktop["value"] = False
    world.now = pd.OFFER_CACHE_SECS - 1
    assert made.offer() is first and len(reads) == 1
    world.now = pd.OFFER_CACHE_SECS
    later = made.offer()
    assert len(reads) == 2 and not later.open and later.text == ""


@pytest.mark.parametrize(
    "refusal, open_",
    [
        (host.REFUSED_FOLDER_CHANGED, True),
        (host.REFUSED_UNCONFINED_SESSION, True),
        (host.REFUSED_ROOT, False),
        (host.REFUSED_NO_SANDBOX, False),
    ],
)
def test_a_host_refused_for_good_is_never_offered(refusal: str, open_: bool) -> None:
    offer = pd.Offer(True, host.Availability(False, refusal, "why"))
    assert (offer.open, offer.text) == (open_, pd.TEXT_OFFER if open_ else "")
    assert not pd.Offer(False, host.Availability(True)).open


def test_a_fresh_offer_reads_the_host_again_inside_the_window(world) -> None:
    reads: list[int] = []

    def found() -> bool:
        reads.append(1)
        return True

    ports = world.ports()
    ports.no_desktop = found
    made = pd.Owner(ports)
    first = made.offer()
    assert made.offer() is first and len(reads) == 1
    again = made.offer(fresh=True)
    assert again is not first and len(reads) == 2
    assert made.offer() is again and len(reads) == 2


def test_a_window_the_driver_reads_ends_the_offer_too(world) -> None:
    no_desktop = {"value": True}
    ports = world.ports()
    ports.no_desktop = lambda: no_desktop["value"]
    made = pd.Owner(ports)
    assert made.offer().open
    no_desktop["value"] = False
    pd.window_seen()
    assert not made.offer().open


def test_acts_that_each_read_a_window_first_look_for_no_desktop_and_check_no_host(world) -> None:
    asked: list[str] = []

    def availability(**_kw: object) -> host.Availability:
        asked.append("host")
        return world.available

    ports = world.ports()
    ports.clock = time.monotonic
    ports.no_desktop = lambda: bool(asked.append("desktop"))
    ports.availability = availability
    made = pd.Owner(ports)
    for _ in range(3):
        pd.window_seen()
        assert not made.offer().open
    assert asked == []


def test_a_window_of_the_private_desktop_is_no_sign_of_a_desktop_once_it_stopped(
    world, owner
) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    pd.window_seen()
    _stop(world, owner)
    assert owner.offer().open


@pytest.mark.parametrize("fresh", [False, True])
def test_a_window_read_during_a_look_for_an_offer_outdates_it(world, fresh: bool) -> None:
    def look() -> bool:
        pd.window_seen()
        return True

    ports = world.ports()
    ports.no_desktop = look
    assert not pd.Owner(ports).offer(fresh=fresh).open


def test_a_later_fresh_look_is_not_replaced_by_an_earlier_one(world) -> None:
    ports = world.ports()
    made = pd.Owner(ports)

    def slow() -> bool:
        # A fresh look begins and ends while this one runs, and finds a desktop.
        world.now += 1
        ports.no_desktop = lambda: False
        assert not made.offer(fresh=True).no_desktop
        return True

    ports.no_desktop = slow
    assert not made.offer().no_desktop
    assert not made.offer().no_desktop


def test_the_host_check_alone_never_looks_for_a_desktop(world) -> None:
    def never() -> bool:
        raise AssertionError("looked for a desktop")

    def broken(**_kwargs: object) -> host.Availability:
        raise RuntimeError("the check failed")

    ports = world.ports()
    ports.no_desktop = never
    world.available = host.Availability(False, host.REFUSED_MISSING, "missing", ("Xvfb",))
    made = pd.Owner(ports)
    assert made.availability() == world.available
    ports.availability = broken
    assert not made.availability().ok


def test_an_offer_that_cannot_be_read_is_closed(world) -> None:
    def broken() -> bool:
        raise RuntimeError("discovery failed")

    ports = world.ports()
    ports.no_desktop = broken
    assert not pd.Owner(ports).offer().open


def test_the_start_number_changes_when_a_start_ends(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    first = owner.start_number()
    _stop(world, owner)
    assert owner.start_number() != first


# Pinning.


def _stat(root: Path, pid: int, *, ppid: int, ticks: int) -> None:
    folder = root / str(pid)
    folder.mkdir(exist_ok=True)
    fields = ["0"] * 30
    fields[15] = str(ticks)  # field 22, start time
    (folder / "stat").write_text(f"{pid} (x) S {ppid} {pid} {pid} {' '.join(fields)}\n")


@pytest.mark.parametrize(
    "before, after, pinned",
    [(10, (10, 5), True), (10, (10, 6), False), (10, (1, 5), False), (11, (10, 5), False)],
    ids=["same", "new-start", "reparented", "not-the-child"],
)
def test_a_main_process_is_pinned_only_when_it_stayed_the_same(
    tmp_path: Path, before: int, after: tuple[int, int], pinned: bool
) -> None:
    pid = UNALLOCATABLE_PID + 1
    _stat(tmp_path, pid, ppid=before, ticks=5)

    def opener(_pid: int) -> int:
        _stat(tmp_path, pid, ppid=after[0], ticks=after[1])
        return os.open(os.devnull, os.O_RDONLY)

    if pinned:
        os.close(pd._pin(pid, 10, proc_root=tmp_path, opener=opener))
    else:
        with pytest.raises(spawn.StartFailed):
            pd._pin(pid, 10, proc_root=tmp_path, opener=opener)


def test_a_start_pins_through_the_raw_call_where_the_interpreter_has_no_wrapper(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Python built without ``os.pidfd_open`` on a kernel that has the call: the host check
    accepts it, because the supervisor's opener makes the raw call, so the owner's own
    opener must make it too. Every supervisor and main process is pinned that way, and the
    start runs."""
    monkeypatch.delattr(os, "pidfd_open", raising=False)
    raw: list[int] = []

    def syscall(number: int, *args: object) -> int:
        assert number == _process_group_supervisor._SYS_PIDFD_OPEN
        assert args[1:] == (0,)
        raw.append(int(args[0]))  # type: ignore[call-overload]
        return world.pidfd_open(raw[-1])

    monkeypatch.setattr(_process_group_supervisor, "_syscall", syscall)
    owner = pd.Owner(dataclasses.replace(world.ports(), pidfd_open=pd.Ports().pidfd_open))
    owner.arm()
    try:
        assert _start(owner).state == pd.STATE_RUNNING
    finally:
        owner.shutdown()
    supervisors = {item.proc.pid for item in world.spawned}
    assert supervisors and supervisors <= set(raw)
    assert {pid + 1 for pid in supervisors if pid + 1 in raw}, "no main process was pinned"


# Registration.


class _App:
    def __init__(self) -> None:
        self.on_startup: list = []
        self.on_cleanup: list = []


async def _run_hooks(hooks: list, app: _App) -> None:
    for hook in hooks:
        await hook(app)


def _sandbox_subscriptions() -> list[Any]:
    from kiro_crew.config import live

    return [
        s for s in live.watch().subscriptions() if s.name == lifecycle_hooks.SANDBOX_SUBSCRIPTION
    ]


def test_register_adds_no_private_desktop_hook_off_linux(monkeypatch) -> None:
    monkeypatch.setattr(lifecycle_hooks, "_register_display_hold", lambda _app: None)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    app = _App()
    lifecycle_hooks.register(app)
    assert app.on_startup == [] and app.on_cleanup == []


def test_the_gateway_startup_does_no_private_desktop_work(world, monkeypatch) -> None:
    """Startup is in-memory wiring: no import of the owner's module, no folder, no thread."""
    monkeypatch.setattr(lifecycle_hooks, "_register_display_hold", lambda _app: None)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(host, "leaf_path", lambda: world.leaf)
    monkeypatch.delitem(sys.modules, lifecycle_hooks.PRIVATE_DESKTOP_MODULE)
    app = _App()
    lifecycle_hooks.register(app)
    asyncio.run(_run_hooks(app.on_startup, app))
    try:
        assert lifecycle_hooks.in_gateway()
        assert lifecycle_hooks.PRIVATE_DESKTOP_PRE_EXEC_NAME in pre_exec_stops._stops
        assert len(enable_state._save_listeners) == 1 and len(_sandbox_subscriptions()) == 1
        # A save and a sandbox change before any use reach no owner and load nothing.
        enable_state._save_listeners[0]({})
        _sandbox_subscriptions()[0].callback()(None)
        assert lifecycle_hooks.PRIVATE_DESKTOP_MODULE not in sys.modules
        assert not world.leaf.exists()
        assert "computer-use-private-desktop" not in {t.name for t in threading.enumerate()}
    finally:
        asyncio.run(_run_hooks(app.on_cleanup, app))
    assert not lifecycle_hooks.in_gateway()
    assert lifecycle_hooks.PRIVATE_DESKTOP_PRE_EXEC_NAME not in pre_exec_stops._stops
    assert enable_state._save_listeners == [] and _sandbox_subscriptions() == []
    assert lifecycle_hooks.PRIVATE_DESKTOP_MODULE not in sys.modules


def test_the_gateway_owner_starts_on_first_use_and_stops_before_a_restart_and_at_cleanup(
    world, monkeypatch
) -> None:
    monkeypatch.setattr(lifecycle_hooks, "_register_display_hold", lambda _app: None)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    ports = world.ports()
    ports.gateway = lifecycle_hooks.in_gateway
    made = pd.Owner(ports)
    monkeypatch.setattr(pd, "_shared", made)
    app = _App()
    lifecycle_hooks.register(app)
    assert pd.gateway_owner() is None
    asyncio.run(_run_hooks(app.on_startup, app))
    assert pd.gateway_owner() is made
    assert not made.armed() and not world.leaf.exists()
    assert made.status().state == pd.STATE_IDLE and not made.armed()
    assert _start(made).state == pd.STATE_RUNNING
    assert made.armed() and world.leaf.is_dir()
    stop = pre_exec_stops._stops[lifecycle_hooks.PRIVATE_DESKTOP_PRE_EXEC_NAME]
    asyncio.run(stop())
    assert not made._alive() and not lifecycle_hooks.in_gateway()
    assert world.every_control_closed()
    asyncio.run(_run_hooks(app.on_cleanup, app))
    assert pd.peek_shared() is None and pd.gateway_owner() is None


def test_an_owner_starts_its_thread_only_in_the_gateway(world) -> None:
    ports = world.ports()
    gateway = {"on": False}
    ports.gateway = lambda: gateway["on"]
    ports.no_desktop = lambda: True
    made = pd.Owner(ports)
    try:
        made.request_start(pd.TRIGGER_OWNER)
        assert made.offer().open and made.availability().ok
        assert (_start(made).state, _start(made).reason) == (
            pd.STATE_UNAVAILABLE,
            pd.ERR_GATEWAY_ONLY,
        )
        assert not made.armed() and world.spawned == []
        gateway["on"] = True
        assert made.status().state == pd.STATE_IDLE and not made.armed()
        made.availability()
        assert made.armed() and world.spawned == []
    finally:
        made.shutdown()


@pytest.mark.parametrize("first_use", ["ensure", "request_start", "offer", "availability"])
def test_each_first_use_in_the_gateway_starts_the_owner(world, first_use: str) -> None:
    ports = world.ports()
    ports.gateway = lambda: True
    ports.no_desktop = lambda: True
    made = pd.Owner(ports)
    try:
        if first_use == "ensure":
            _start(made)
        elif first_use == "request_start":
            made.request_start(pd.TRIGGER_OWNER)
        elif first_use == "offer":
            made.offer()
        else:
            made.availability()
        assert made.armed() and made._alive()
    finally:
        made.shutdown()


def test_an_offer_beside_a_desktop_session_starts_no_owner(world) -> None:
    ports = world.ports()
    ports.gateway = lambda: True
    ports.no_desktop = lambda: False
    made = pd.Owner(ports)
    assert not made.offer().open
    assert not made.armed() and not world.leaf.exists()


def test_an_owner_that_cannot_start_leaves_nothing_open_and_tries_again(world, monkeypatch) -> None:
    ports = world.ports()
    ports.gateway = lambda: True
    failing = {"on": True}
    real_clock = ports.clock

    def clock() -> float:
        if failing["on"]:
            raise RuntimeError("the clock failed")
        return real_clock()

    ports.clock = clock
    leaves: list[int] = []
    pipes: list[int] = []
    closed: list[int] = []
    me = threading.get_ident()
    real_open_leaf, real_pipe, real_close = pd._open_leaf, os.pipe, pd._close

    def open_leaf(leaf: Path) -> "tuple[int, tuple[int, int] | None]":
        found = real_open_leaf(leaf)
        leaves.append(found[0])
        return found

    def pipe() -> tuple[int, int]:
        made_pipe = real_pipe()
        if threading.get_ident() == me:
            pipes.extend(made_pipe)
        return made_pipe

    def close(fd: int) -> None:
        if threading.get_ident() == me:
            closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(pd, "_open_leaf", open_leaf)
    monkeypatch.setattr(pd, "_close", close)
    monkeypatch.setattr(os, "pipe", pipe)
    made = pd.Owner(ports)
    assert made.availability() == world.available
    assert not made.armed() and leaves and leaves[0] >= 0
    assert len(pipes) == 2 and closed == [leaves[0], *pipes]
    assert (made._leaf_fd, made._leaf_identity, made._wake_r, made._wake_w) == (-1, None, -1, -1)
    failing["on"] = False
    try:
        assert _start(made).state == pd.STATE_RUNNING
        assert made.armed() and len(leaves) == 2
    finally:
        made.shutdown()


def test_the_test_floor_puts_back_the_gateway_mark_and_the_owner(world) -> None:
    """A later test on the same worker starts with no gateway and no owner a read made."""
    from conftest_resets_computer_use import _fresh_computer_use_gateway_facts

    made = pd.Owner(world.ports())
    made.arm()
    pd._shared = made
    lifecycle_hooks._set_gateway(True)
    guard = _fresh_computer_use_gateway_facts()
    next(guard)
    assert pd.peek_shared() is None and not lifecycle_hooks.in_gateway()
    assert not made._alive() and pd.current_start() == -1
    assert next(guard, None) is None


def test_both_entrypoints_register_computer_use_through_one_seam(monkeypatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(
        lifecycle_hooks, "_register_display_hold", lambda _app: called.append("display")
    )
    monkeypatch.setattr(
        lifecycle_hooks, "_register_private_desktop", lambda _app: called.append("desktop")
    )
    lifecycle_hooks.register(_App())
    assert called == ["display", "desktop"]
    root = Path(pd.__file__).resolve().parents[1] / "dashboard"
    for path in (root / "server.py", root / "server_runtime" / "api_entrypoint.py"):
        text = path.read_text(encoding="utf-8")
        assert text.count("_cu_lifecycle_hooks.register(app)") == 1, path


# The keystone's save listeners.


def test_a_save_listener_hears_each_save_with_a_copy(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(enable_state, "computer_use_state_path", lambda: tmp_path / "cu.json")
    heard: list[dict] = []

    def broken(_state: dict) -> None:
        raise RuntimeError("listener bug")

    remove_broken = enable_state.add_save_listener(broken)
    remove = enable_state.add_save_listener(heard.append)
    try:
        state = {"enabled": True, "virtual_desktop": True}
        enable_state.save_state(state)
        assert heard == [state] and heard[0] is not state
    finally:
        remove()
        remove_broken()
    enable_state.save_state({"enabled": False})
    assert len(heard) == 1 and enable_state._save_listeners == []


def test_a_listener_is_removed_only_by_its_own_unregister() -> None:
    def first(_state: dict) -> None:
        return None

    def second(_state: dict) -> None:
        return None

    remove_first = enable_state.add_save_listener(first)
    remove_second = enable_state.add_save_listener(second)
    remove_first()
    remove_first()
    assert enable_state._save_listeners == [second]
    remove_second()
    assert enable_state._save_listeners == []


# The agent runtimes a gateway recorded.


def test_recorded_session_pids_names_this_gateways_children_only(monkeypatch, tmp_path) -> None:
    ledger = tmp_path / "kiro_session_pids.txt"
    ledger.write_bytes(b"10:11\n10:12:tok\n20:21\n10:x\nbad\n10:\xff\n")
    monkeypatch.setattr(session_pid, "_session_pid_file_path", lambda: ledger)
    assert session_pid_tracking.recorded_session_pids(10) == frozenset({11, 12})
    assert session_pid_tracking.retained_gateway_pids() == frozenset({10, 20})


def test_an_unreadable_ledger_raises_rather_than_naming_nothing(monkeypatch, tmp_path) -> None:
    ledger = tmp_path / "kiro_session_pids.txt"
    ledger.write_bytes(b"10:11\n")
    monkeypatch.setattr(session_pid, "_session_pid_file_path", lambda: ledger)

    def unreadable(_path: Path) -> str:
        raise OSError("unreadable")

    monkeypatch.setattr(session_pid, "_read_pid_file_text", unreadable)
    with pytest.raises(OSError):
        session_pid_tracking.recorded_session_pids(10)


# What a call sees around a stop.


def test_the_first_call_after_a_stop_hears_of_it_and_the_next_one_starts_it(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    _stop(world, owner)
    answer = _start(owner)
    assert (answer.state, answer.reason) == (pd.STATE_IDLE, pd.TEXT_STOPPED)
    assert world.names() == _HELPERS
    assert _start(owner).state == pd.STATE_RUNNING
    assert world.names() == _HELPERS * 2


def test_a_stop_of_a_start_no_call_ran_on_is_not_told(world, owner) -> None:
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
    _stop(world, owner)
    assert _start(owner).state == pd.STATE_RUNNING


def test_the_live_view_neither_starts_the_desktop_nor_takes_the_stop_notice(
    world, owner, monkeypatch
) -> None:
    from kiro_crew.computer_use import gate, live_source, service
    from kiro_crew.computer_use.linux_driver import LinuxBackend
    from kiro_crew.computer_use.types import OBS_SCREENSHOT, AppRef, SnapshotRequest

    monkeypatch.setattr(enable_state, "load_state", lambda: {"virtual_desktop": True})
    monkeypatch.setattr(enable_state, "is_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr(
        gate, "permitted_observation_channels", lambda **_k: frozenset({OBS_SCREENSHOT})
    )
    monkeypatch.setattr(pd, "get_shared", lambda: owner)
    monkeypatch.setattr(pd, "peek_shared", lambda: owner)
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    assert _start(owner).state == pd.STATE_RUNNING
    _stop(world, owner)
    svc = service.ComputerUseService(backend=LinuxBackend())
    app, budget = AppRef(name="gedit", pid=UNALLOCATABLE_PID), SnapshotRequest(max_nodes=50)
    for _poll in range(3):
        frame = svc.live_frame(app, budget, session_key="dashboard:main")
        # Paused, not stopped: the desktop starts again with the agent's next call.
        assert frame.reason == live_source.REASON_WINDOW_UNAVAILABLE
    assert world.names() == _HELPERS
    assert _start(owner).reason == pd.TEXT_STOPPED


def test_nothing_reads_the_desktop_as_running_while_it_is_torn_down(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    env = _app_env(owner)
    entered, release = threading.Event(), threading.Event()
    xvfb = world.spawned[0].proc
    real_wait = xvfb.wait

    def wait(timeout: "float | None" = None) -> int:
        entered.set()
        assert release.wait(default_timeout())
        return real_wait(timeout)

    xvfb.wait = wait
    world.available = host.Availability(False, host.REFUSED_MISSING, "gone")
    owner.request_reconcile(pd.TRIGGER_MONITOR)
    assert entered.wait(default_timeout())
    try:
        assert (owner.status().state, owner.status().reason) == (pd.STATE_IDLE, "gone")
        assert not owner.owns(env) and owner.session_env(_BASE).get("DISPLAY") is None
        assert _start(owner).reason == pd.TEXT_STOPPED
    finally:
        release.set()
    _barrier(owner)
    assert world.every_control_closed()


def test_an_app_the_owner_did_not_take_in_time_never_starts(world, owner, monkeypatch) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    env = _app_env(owner)
    entered, release = threading.Event(), threading.Event()
    available = owner._ports.availability

    def busy(**kwargs: Any) -> host.Availability:
        entered.set()
        assert release.wait(default_timeout())
        return available(**kwargs)

    monkeypatch.setattr(owner._ports, "availability", busy)
    owner.request_reconcile(pd.TRIGGER_MONITOR)
    assert entered.wait(default_timeout())
    monkeypatch.setattr(pd, "SPAWN_APP_SECS", 0)
    try:
        with pytest.raises(pd.Refused) as refused:
            owner.spawn_app(_APP, env)
        assert str(refused.value) == pd.TEXT_STARTING
    finally:
        release.set()
    monkeypatch.setattr(pd, "SPAWN_APP_SECS", default_timeout())
    _barrier(owner)
    assert "app" not in world.names() and owner.status().apps == 0


def test_the_registry_is_started_on_the_accessibility_bus(world) -> None:
    seen: list[str] = []
    ports = world.ports()
    ports.start_registry = lambda bus, _deadline: seen.append(bus)
    made = pd.Owner(ports)
    made.arm()
    try:
        assert _start(made).state == pd.STATE_RUNNING
        assert seen == [f"unix:path={_running(made).run}/at-spi/bus_{_DISPLAY}"]
    finally:
        made.shutdown()


def test_the_wake_pipe_is_written_and_closed_only_under_its_lock(world, monkeypatch) -> None:
    made = pd.Owner(world.ports())
    made.arm()
    wake = {made._wake_r, made._wake_w}
    writes: list[bool] = []
    closes: list[bool] = []
    real_write, real_close = os.write, pd._close

    def write(fd: int, data: bytes) -> int:
        if fd in wake or fd < 0:
            writes.append(made._wake_lock.locked())
        return real_write(fd, data)

    def close(fd: int) -> None:
        if fd in wake:
            closes.append(made._wake_lock.locked())
        real_close(fd)

    monkeypatch.setattr(pd.os, "write", write)
    monkeypatch.setattr(pd, "_close", close)
    made.request_reconcile(pd.TRIGGER_MONITOR)
    made.shutdown()
    assert writes == [True, True] and closes == [True, True]
    made.request_reconcile(pd.TRIGGER_MONITOR)
    assert writes == [True, True]


def test_a_change_to_the_sandbox_config_reads_the_running_predicate_at_once(
    world, monkeypatch
) -> None:
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_LINUX)
    made = pd.Owner(world.ports())
    made.arm()
    monkeypatch.setattr(pd, "_shared", made)
    app = _App()
    lifecycle_hooks._register_private_desktop(app)

    async def run() -> None:
        await _run_hooks(app.on_startup, app)
        (sub,) = _sandbox_subscriptions()
        assert sub.prefixes == lifecycle_hooks.SANDBOX_CONFIG_PATHS
        assert _start(made).state == pd.STATE_RUNNING
        world.available = host.Availability(False, host.REFUSED_NO_SANDBOX, "no sandbox")
        sub.callback()(None)
        _barrier(made)
        assert world.audits[-1][:2] == (pd.OUTCOME_STOP, pd.TRIGGER_CONFIG)
        await _run_hooks(app.on_cleanup, app)

    asyncio.run(run())
    assert _sandbox_subscriptions() == []


def test_a_save_of_the_keystone_reads_the_running_predicate_at_once(
    world, monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(enable_state, "computer_use_state_path", lambda: tmp_path / "cu.json")
    made = pd.Owner(world.ports())
    made.arm()
    monkeypatch.setattr(pd, "_shared", made)
    app = _App()
    lifecycle_hooks._register_private_desktop(app)

    async def run() -> None:
        await _run_hooks(app.on_startup, app)
        assert _start(made).state == pd.STATE_RUNNING
        world.wanted = False
        enable_state.save_state({"enabled": True, "virtual_desktop": False})
        _barrier(made)
        assert world.audits[-1][:2] == (pd.OUTCOME_STOP, pd.TRIGGER_SAVE)
        await _run_hooks(app.on_cleanup, app)

    asyncio.run(run())
    assert enable_state._save_listeners == []


def test_a_stop_not_yet_told_is_still_told_after_an_unused_start_stops(world, owner) -> None:
    assert _start(owner).state == pd.STATE_RUNNING
    _stop(world, owner)
    assert _start(owner, pd.TRIGGER_OWNER).state == pd.STATE_RUNNING
    _stop(world, owner)
    assert _start(owner).reason == pd.TEXT_STOPPED
