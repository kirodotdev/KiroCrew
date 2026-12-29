"""The shutdown signal handlers and the bounded exit in ``gateway_runtime/exit_path.py``.

``_install_shutdown_signal_handlers`` puts one handler on SIGINT, SIGTERM and, while
it is at its default, SIGHUP. The first signal cancels any wheel apply in flight and
sets the shared shutdown event;
the second claims the exit and hands it to one non-daemon ``kc-force-exit``
thread, which drains the SEL audit queue, reaps orphaned sessions, drains the
session's log, queued trace spans and the member event log, drains SEL again and
then the ``gateway.log`` queue, none of which may stop the exit by raising. These tests capture the installed handler and
drive each path with every effect replaced, joining that thread. ``_shutdown_and_exit``
runs every drain and exits once even when the graceful teardown and the drains
fail, and parks instead once a force exit is claimed; ``os._exit`` is replaced,
so the test process never exits.
"""

from __future__ import annotations

import asyncio
import functools
import io
import logging
import signal
import subprocess
import sys
import threading
import time
import weakref
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_gateway_helpers import _HungUpTerminal

from kiro_crew import cli as cli_mod
from kiro_crew import eventlog_hooks
from kiro_crew import session as session_mod
from kiro_crew import skill_usage
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.slack import gateway as gw
from kiro_crew.slack import sent_log
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    default_timeout,
)
from kiro_crew.tracing import provider as tracing_provider


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch):
    found = SimpleNamespace(
        compat=MagicMock(name="platform_compat"),
        event=MagicMock(name="shutdown_event"),
        cleanup=MagicMock(name="cleanup_orphaned_sessions"),
        drain=MagicMock(name="drain_for_shutdown"),
        session_log=MagicMock(name="crew_log drain_for_shutdown"),
        stop_log=MagicMock(name="_stop_log_queue_listener"),
        flush=MagicMock(name="flush_audit_queue"),
    )
    monkeypatch.setattr(gw, "platform_compat", found.compat)
    monkeypatch.setattr(gw, "shutdown_event", found.event)
    monkeypatch.setattr(gw, "flush_audit_queue", found.flush)
    monkeypatch.setattr(session_mod, "cleanup_orphaned_sessions", found.cleanup)
    monkeypatch.setattr(eventlog_hooks, "drain_for_shutdown", found.drain)
    monkeypatch.setattr(crew_log_emit, "drain_for_shutdown", found.session_log)
    monkeypatch.setattr(cli_mod, "_stop_log_queue_listener", found.stop_log)
    # The real threading module, with every thread and timer the handler starts
    # recorded: the force-exit thread can finish before a test could find it by
    # enumerating live threads.
    found.threads = []
    found.timers = []

    def _thread(*args: Any, **kwargs: Any) -> threading.Thread:
        thread = threading.Thread(*args, **kwargs)
        found.threads.append(thread)
        return thread

    def _timer(*args: Any, **kwargs: Any) -> threading.Timer:
        timer = threading.Timer(*args, **kwargs)
        found.timers.append(timer)
        return timer

    monkeypatch.setattr(
        gw, "threading", SimpleNamespace(Event=threading.Event, Thread=_thread, Timer=_timer)
    )
    yield found
    # Retire whatever a test started, so no deadline timer fires into a later
    # test and no drain thread outlives this one.
    for timer in found.timers:
        timer.cancel()
        if timer.is_alive():
            timer.join(5.0)
    for thread in found.threads:
        if thread.is_alive():
            thread.join(5.0)


#: Windows has no SIGHUP, and there the install handles SIGINT and SIGTERM only.
_HANGUP = getattr(signal, "SIGHUP", None)
_needs_sighup = pytest.mark.skipif(_HANGUP is None, reason="Windows has no SIGHUP")


def _install(
    monkeypatch: pytest.MonkeyPatch, orch: Any = None, *, hangup: Any = signal.SIG_DFL
) -> dict[Any, Any]:
    """Install the handlers on the running loop and return them by signal.

    *hangup* is the SIGHUP disposition the install reads: ``SIG_DFL`` for a gateway
    started in the foreground, ``SIG_IGN`` for one started under ``nohup``.
    """
    handlers: dict[Any, Any] = {}
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop,
        "add_signal_handler",
        lambda sig, cb, *args: handlers.__setitem__(sig, functools.partial(cb, *args)),
    )
    if orch is None:
        orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    real_getsignal = signal.getsignal
    # Process-wide, so it ends with the install, its only reader here.
    with pytest.MonkeyPatch.context() as during_install:
        during_install.setattr(
            signal,
            "getsignal",
            lambda signum: hangup if signum == _HANGUP else real_getsignal(signum),
        )
        orch._install_shutdown_signal_handlers()
    return handlers


def _join_force_exit(seams: SimpleNamespace) -> threading.Thread:
    """Wait for the one force-exit thread the second signal started to finish.

    A first Ctrl+C also starts the thread that writes its user-stop mark; it is not
    the exit, so it is set aside here.
    """
    exits = [t for t in seams.threads if t.name != "kc-ctrl-c-mark"]
    assert len(exits) == 1, f"expected one force-exit thread, got {seams.threads}"
    (thread,) = exits
    assert thread.name == "kc-force-exit"
    thread.join(10.0)
    assert not thread.is_alive(), "the force-exit thread did not finish"
    return thread


@pytest.mark.asyncio
async def test_every_stop_signal_shares_one_handler(monkeypatch, seams) -> None:
    handlers = _install(monkeypatch)
    stops = {signal.SIGINT, signal.SIGTERM} | ({_HANGUP} if _HANGUP is not None else set())
    assert set(handlers) == stops
    assert {handler.func for handler in handlers.values()} == {handlers[signal.SIGINT].func}
    for sig, handler in handlers.items():
        assert handler.args == (sig,)


@_needs_sighup
@pytest.mark.asyncio
async def test_an_inherited_hangup_ignore_is_kept(monkeypatch, seams) -> None:
    """Started under ``nohup``, a hangup leaves the gateway running."""
    handlers = _install(monkeypatch, hangup=signal.SIG_IGN)
    assert set(handlers) == {signal.SIGINT, signal.SIGTERM}


@_needs_sighup
@pytest.mark.asyncio
async def test_a_hangup_stops_like_sigterm_and_a_repeat_is_ignored(monkeypatch, seams) -> None:
    """A closed terminal or a killed tmux session runs the graceful stop. The hangup
    is not a Ctrl+C the user chose, and the second one the shell's exit delivers
    must not turn it into a force exit."""
    event = threading.Event()
    monkeypatch.setattr(gw, "shutdown_event", event)
    log = MagicMock(name="logger")
    monkeypatch.setattr(gw, "logger", log)
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    handlers = _install(monkeypatch, orch)
    assert _HANGUP in handlers

    handlers[_HANGUP]()
    assert event.is_set()
    handlers[_HANGUP]()

    assert not orch._force_exit_claimed.is_set()
    assert seams.threads == [] and seams.timers == []
    seams.compat.hard_exit.assert_not_called()
    log.warning.assert_called_once()
    assert "SIGHUP" in log.warning.call_args.args


@pytest.mark.asyncio
async def test_a_repeat_sigterm_while_stopping_is_ignored_and_logged_once(
    monkeypatch, seams
) -> None:
    """A service manager can deliver SIGTERM twice during one stop (systemd's
    control-group kill plus a forwarded one). The repeat must not cut the
    graceful shutdown short: no force exit, no drain thread, one log line."""
    event = threading.Event()
    monkeypatch.setattr(gw, "shutdown_event", event)
    log = MagicMock(name="logger")
    monkeypatch.setattr(gw, "logger", log)
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    handlers = _install(monkeypatch, orch)

    handlers[signal.SIGTERM]()
    handlers[signal.SIGTERM]()
    handlers[signal.SIGTERM]()

    assert event.is_set()
    assert not orch._force_exit_claimed.is_set()
    assert seams.threads == [] and seams.timers == []
    seams.compat.hard_exit.assert_not_called()
    seams.flush.assert_not_called()
    assert log.warning.call_count == 1
    # A stop still owns any apply, on every signal.
    assert seams.compat.cancel_wheel_applies_in_flight.call_count == 3


@pytest.mark.asyncio
async def test_ctrl_c_still_force_exits_a_sigterm_shutdown(monkeypatch, seams) -> None:
    """Only a repeat SIGTERM is ignored: Ctrl-C stays the escape from a stuck stop."""
    monkeypatch.setattr(gw, "logger", MagicMock(name="logger"))
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    handlers = _install(monkeypatch, orch)

    handlers[signal.SIGTERM]()
    handlers[signal.SIGTERM]()
    handlers[signal.SIGINT]()

    assert orch._force_exit_claimed.is_set()
    _join_force_exit(seams)
    seams.compat.hard_exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_the_force_exit_runs_every_force_exit_stop(monkeypatch, seams) -> None:
    """``os._exit`` skips the pre-exec stops: a child they end gets a blocking stop here."""
    from kiro_crew import pre_exec_stops

    monkeypatch.setattr(gw, "logger", MagicMock(name="logger"))
    monkeypatch.setattr(pre_exec_stops, "_force_exit_stops", {})
    ran: list[str] = []
    pre_exec_stops.register_force_exit_stop("child", lambda: ran.append("child"))
    pre_exec_stops.register_force_exit_stop("broken", lambda: 1 / 0)
    handlers = _install(monkeypatch)

    handlers[signal.SIGINT]()
    handlers[signal.SIGINT]()

    _join_force_exit(seams)
    assert ran == ["child"]
    seams.compat.hard_exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_the_force_exit_runs_the_pre_exec_stops_on_the_loop(monkeypatch, seams) -> None:
    """A browser harness or an instance tunnel outlives ``hard_exit`` too: its pre-exec
    stop runs on the gateway's loop, which still turns, before the exit."""
    from kiro_crew import pre_exec_stops

    monkeypatch.setattr(gw, "logger", MagicMock(name="logger"))
    loop = asyncio.get_running_loop()
    ran_on: list[asyncio.AbstractEventLoop] = []

    async def _stop() -> None:
        ran_on.append(asyncio.get_running_loop())
        seams.compat.hard_exit.assert_not_called()

    pre_exec_stops.register_pre_exec_stop("Supervised child", _stop)
    handlers = _install(monkeypatch)

    handlers[signal.SIGINT]()
    handlers[signal.SIGINT]()

    # Joined off the loop: the stop it runs needs this loop to turn.
    exits = [t for t in seams.threads if t.name == "kc-force-exit"]
    assert len(exits) == 1
    await asyncio.to_thread(exits[0].join, FALLBACK_TIMEOUT_SECS)
    assert not exits[0].is_alive()
    assert ran_on == [loop]
    seams.compat.hard_exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_force_exit_stops_on_the_loop_thread_skip_the_loop_ones(monkeypatch) -> None:
    """Run inline on the loop's own thread, waiting on that loop would block it: the
    blocking stops still run, the loop ones are left to the graceful exit."""
    from kiro_crew import pre_exec_stops

    monkeypatch.setattr(pre_exec_stops, "_force_exit_stops", {})
    stop = AsyncMock(name="pre-exec stop")
    monkeypatch.setattr(pre_exec_stops, "_stops", {"child": stop})
    ran: list[str] = []
    pre_exec_stops.register_force_exit_stop("blocking", lambda: ran.append("blocking"))

    pre_exec_stops.run_force_exit_stops(asyncio.get_running_loop())

    assert ran == ["blocking"]
    stop.assert_not_called()


def test_the_app_backend_sweep_is_a_force_exit_stop() -> None:
    """Registered at import, so a second signal's ``hard_exit`` cannot leave a
    tracked backend running under PID 1. In a child process: the floor gives every
    test an empty registry."""
    code = (
        "import kiro_crew.apps.hooks_integration as h, kiro_crew.pre_exec_stops as s\n"
        "print(s._force_exit_stops.get('App backends') is h.stop_spawned_backends_blocking)\n"
    )
    run = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert run.stdout.split() == ["True"], run.stderr


def test_the_blocking_backend_sweep_stops_every_tracked_backend(monkeypatch) -> None:
    from kiro_crew.apps import hooks_integration

    stopped: list[str] = []
    monkeypatch.setattr(hooks_integration, "_backends_to_stop", lambda: ["app"])
    monkeypatch.setattr(hooks_integration, "stop_app_backend", lambda n: bool(stopped.append(n)))

    hooks_integration.stop_spawned_backends_blocking()

    assert stopped == ["app"]


@pytest.mark.asyncio
async def test_the_force_exit_stops_run_before_the_orphan_sweep(monkeypatch, seams) -> None:
    """The orphan sweep waits for the session lock with no bound of its own: the
    child stops start ahead of it, so the deadline cannot fire before them."""
    from kiro_crew import pre_exec_stops

    monkeypatch.setattr(gw, "logger", MagicMock(name="logger"))
    order: list[str] = []
    seams.cleanup.side_effect = lambda **_k: order.append("orphans")
    pre_exec_stops.register_force_exit_stop("child", lambda: order.append("child"))
    handlers = _install(monkeypatch)

    handlers[signal.SIGINT]()
    handlers[signal.SIGINT]()

    _join_force_exit(seams)
    assert order == ["child", "orphans"]


def test_the_exit_sweep_waits_for_a_stop_another_sweep_starts_meanwhile(monkeypatch) -> None:
    """The graceful sweep can start a backend's stop, which drops its tracking, while
    the force sweep reads what is tracked: the force sweep still waits for it."""
    from concurrent.futures import ThreadPoolExecutor

    from kiro_crew.apps import hooks_integration

    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def _stop(_name: str) -> bool:
        entered.set()
        release.wait(FALLBACK_TIMEOUT_SECS)
        finished.set()
        return True

    monkeypatch.setattr(hooks_integration, "stop_app_backend", _stop)
    monkeypatch.setattr(hooks_integration, "_unfinished_stops", {})
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-graceful-sweep")

    def _tracked() -> list[str]:
        # The other sweep starts the stop now; once it runs, the backend has left
        # tracking, and a stop that is running cannot be cancelled.
        hooks_integration._submit_stop(pool, "app")
        assert entered.wait(FALLBACK_TIMEOUT_SECS), "the other sweep's stop never started"
        return []

    await_stops = hooks_integration._await_stops

    async def _awaiting(stops: Any) -> None:
        release.set()  # the sweep has found the stop; only then may it end
        await await_stops(stops)

    monkeypatch.setattr(hooks_integration, "_backends_to_stop", _tracked)
    monkeypatch.setattr(hooks_integration, "_await_stops", _awaiting)
    try:
        hooks_integration.stop_spawned_backends_blocking()
        assert finished.is_set(), "the sweep returned before the stop it should wait for"
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_a_backend_another_sweep_is_stopping_is_waited_for_not_stopped_twice(
    monkeypatch,
) -> None:
    """The other sweep can start a backend's stop after this one read it as tracked
    and before it submits its own. A second stop would find it untracked and return
    at once; this sweep waits for the first one instead."""
    from concurrent.futures import ThreadPoolExecutor

    from kiro_crew.apps import hooks_integration

    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def _stop(name: str) -> bool:
        calls.append(name)
        entered.set()
        return release.wait(FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(hooks_integration, "stop_app_backend", _stop)
    monkeypatch.setattr(hooks_integration, "_unfinished_stops", {})
    monkeypatch.setattr(hooks_integration, "_backends_to_stop", lambda: ["app"])
    graceful = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-graceful-sweep")
    real_pool = hooks_integration.ThreadPoolExecutor

    def _pool(*args: Any, **kwargs: Any) -> Any:
        # Built after this sweep read the tracked backends and the unfinished stops,
        # before it submits: the other sweep starts its stop right here.
        hooks_integration._submit_stop(graceful, "app")
        assert entered.wait(FALLBACK_TIMEOUT_SECS), "the other sweep's stop never started"
        return real_pool(*args, **kwargs)

    await_stops = hooks_integration._await_stops

    async def _awaiting(stops: Any) -> None:
        release.set()
        await await_stops(stops)

    monkeypatch.setattr(hooks_integration, "ThreadPoolExecutor", _pool)
    monkeypatch.setattr(hooks_integration, "_await_stops", _awaiting)
    try:
        hooks_integration.stop_spawned_backends_blocking()
        assert calls == ["app"]
    finally:
        release.set()
        graceful.shutdown(wait=True)


def test_a_stop_another_sweep_only_queued_is_replaced_not_awaited(monkeypatch) -> None:
    """A stop queued on a saturated pool has signalled nothing and may never run:
    the exit sweep cancels it and stops the backend on its own worker."""
    from concurrent.futures import ThreadPoolExecutor

    from kiro_crew.apps import hooks_integration

    unblock = threading.Event()
    calls: list[str] = []
    queued: list[Any] = []
    monkeypatch.setattr(hooks_integration, "stop_app_backend", lambda n: bool(calls.append(n)))
    monkeypatch.setattr(hooks_integration, "_unfinished_stops", {})
    monkeypatch.setattr(hooks_integration, "_backends_to_stop", lambda: ["app"])
    saturated = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-saturated-pool")
    saturated.submit(unblock.wait, FALLBACK_TIMEOUT_SECS)
    real_pool = hooks_integration.ThreadPoolExecutor

    def _pool(*args: Any, **kwargs: Any) -> Any:
        # The other sweep queues its stop behind the busy worker right here.
        queued.append(hooks_integration._submit_stop(saturated, "app"))
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(hooks_integration, "ThreadPoolExecutor", _pool)
    try:
        hooks_integration.stop_spawned_backends_blocking()
        assert calls == ["app"]
        assert queued[0].cancelled()
    finally:
        unblock.set()
        saturated.shutdown(wait=True)


def test_a_stop_on_an_exit_sweeps_own_pool_is_never_cancelled(monkeypatch) -> None:
    """Another sweep that finds an exit sweep's own stop still queued shares it: a
    cancel would end the exit sweep's wait while the live stop sat elsewhere."""
    from concurrent.futures import ThreadPoolExecutor

    from kiro_crew.apps import hooks_integration

    unblock = threading.Event()
    monkeypatch.setattr(hooks_integration, "stop_app_backend", lambda _n: True)
    monkeypatch.setattr(hooks_integration, "_unfinished_stops", {})
    # The exit sweep's own pool, its worker held so the stop is still queued.
    own = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-exit-pool")
    own.submit(unblock.wait, FALLBACK_TIMEOUT_SECS)
    shared = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-shared-pool")
    try:
        exit_stop = hooks_integration._submit_stop(own, "app", own_pool=True)
        assert hooks_integration._submit_stop(shared, "app") is exit_stop
        assert hooks_integration._submit_stop(shared, "app", own_pool=True) is exit_stop
        assert not exit_stop.cancelled()
    finally:
        unblock.set()
        own.shutdown(wait=True)
        shared.shutdown(wait=True)


def test_the_force_exit_ledger_flush_is_bounded(monkeypatch) -> None:
    """A ledger writer stuck in I/O cannot hold the force exit past the flush's bound."""
    stuck, done = threading.Event(), threading.Event()

    def _write() -> bool:
        stuck.wait(FALLBACK_TIMEOUT_SECS)
        done.set()
        return True

    monkeypatch.setattr(skill_usage, "flush_all_for_shutdown", _write)
    # The stuck write is held by an event, never by time.
    monkeypatch.setattr(skill_usage, "SHUTDOWN_FLUSH_SECS", 0.01)  # flake-ok: the bound under test
    try:
        skill_usage.flush_all_for_force_exit()
        assert not done.is_set(), "the force exit waited for the stuck write"
    finally:
        stuck.set()


@pytest.mark.asyncio
async def test_a_ctrl_c_that_forces_a_sigterm_shutdown_marks_the_user_stop(
    monkeypatch, seams, tmp_path
) -> None:
    """The SIGTERM keeps the grants; the Ctrl+C that forces it is a stop the user chose."""
    from kiro_crew import kept_grants

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(gw, "logger", MagicMock(name="logger"))
    mark = tmp_path / kept_grants.KEPT_GRANTS_LEAF / kept_grants.USER_STOP_FILE
    handlers = _install(monkeypatch)

    handlers[signal.SIGTERM]()
    assert not mark.exists()
    handlers[signal.SIGINT]()

    _join_force_exit(seams)
    assert mark.exists()
    seams.compat.hard_exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_the_first_signal_stops_the_apply_and_sets_the_event(monkeypatch, seams) -> None:
    event = threading.Event()
    monkeypatch.setattr(gw, "shutdown_event", event)
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    handlers = _install(monkeypatch, orch)

    handlers[signal.SIGTERM]()

    seams.compat.cancel_wheel_applies_in_flight.assert_called_once_with("shutdown")
    assert event.is_set()
    seams.compat.hard_exit.assert_not_called()
    seams.cleanup.assert_not_called()
    seams.flush.assert_not_called()
    assert not orch._force_exit_claimed.is_set()
    assert seams.threads == [] and seams.timers == []


@pytest.mark.asyncio
async def test_a_second_signal_drains_the_audit_tail_and_force_exits(
    monkeypatch, seams, capsys
) -> None:
    """The queued SEL tail is drained before the exit -- once before the orphan
    sweep and once more before the gateway.log tail -- and so are the session's
    log, trace spans and the member event log, the writes the graceful exit drains.
    Every drain runs on the dedicated non-daemon thread, not on the loop thread
    that runs the signal handler."""
    order: list[tuple[str, int]] = []

    def _record(name: str) -> Any:
        return lambda *_a, **_k: order.append((name, threading.get_ident()))

    seams.flush.side_effect = _record("sel")
    seams.cleanup.side_effect = _record("orphans")
    seams.drain.side_effect = _record("eventlog")
    seams.session_log.side_effect = _record("session log")
    # Stubbed here, not in ``seams``: a tracer is never on in these tests, so the
    # real flush is a no-op everywhere else.
    monkeypatch.setattr(tracing_provider, "flush_for_exit_blocking", _record("trace spans"))
    seams.stop_log.side_effect = _record("gateway.log")
    seams.compat.hard_exit.side_effect = _record("exit")
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    handlers = _install(monkeypatch, orch)

    handlers[signal.SIGINT]()
    handlers[signal.SIGINT]()
    assert orch._force_exit_claimed.is_set()
    thread = _join_force_exit(seams)
    assert not thread.daemon, "interpreter shutdown would kill a daemon drain mid-write"

    assert [name for name, _ in order] == [
        "sel",
        "orphans",
        "session log",
        "trace spans",
        "eventlog",
        "sel",
        "gateway.log",
        "exit",
    ]
    assert {ident for _, ident in order} == {thread.ident}
    assert threading.get_ident() != thread.ident
    assert seams.compat.cancel_wheel_applies_in_flight.call_count == 2
    seams.cleanup.assert_called_once_with(narrow_with_leaders=False)
    seams.stop_log.assert_called_once_with(timeout=2.0)
    seams.compat.hard_exit.assert_called_once_with(0)
    assert "Force exit!" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_the_signal_handler_does_not_wait_for_the_drain(monkeypatch, seams) -> None:
    """The handler is a loop callback: it hands the drain off and returns while
    the drain is still running, so the loop is never parked on a blocking flush."""
    entered = threading.Event()
    release = threading.Event()

    def _wedged_flush(*_a: Any, **_k: Any) -> None:
        entered.set()
        release.wait(10.0)

    seams.flush.side_effect = _wedged_flush
    handlers = _install(monkeypatch)
    try:
        handlers[signal.SIGINT]()
        handlers[signal.SIGINT]()  # returns although the flush below is wedged
        assert entered.wait(10.0), "the force-exit thread never reached the SEL drain"
        seams.compat.hard_exit.assert_not_called()
    finally:
        release.set()
    _join_force_exit(seams)
    seams.compat.hard_exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_a_repeat_signal_mid_drain_starts_no_second_drain(monkeypatch, seams) -> None:
    entered = threading.Event()
    release = threading.Event()
    first_flush = True

    def _held_flush(*_a: Any, **_k: Any) -> None:
        nonlocal first_flush
        if first_flush:
            first_flush = False
            entered.set()
            release.wait(10.0)

    seams.flush.side_effect = _held_flush
    handlers = _install(monkeypatch)
    try:
        handlers[signal.SIGINT]()
        handlers[signal.SIGINT]()
        assert entered.wait(10.0), "the force-exit thread never reached the SEL drain"
        handlers[signal.SIGINT]()  # mid-drain
        handlers[signal.SIGTERM]()
        assert [t.name for t in seams.threads if t.name != "kc-ctrl-c-mark"] == ["kc-force-exit"]
        seams.compat.hard_exit.assert_not_called()
    finally:
        release.set()
    _join_force_exit(seams)
    assert seams.flush.call_count == 2
    seams.cleanup.assert_called_once_with(narrow_with_leaders=False)
    seams.compat.hard_exit.assert_called_once_with(0)
    # A stop still owns any apply, on every signal.
    assert seams.compat.cancel_wheel_applies_in_flight.call_count == 4


@pytest.mark.asyncio
async def test_a_failing_drain_never_blocks_the_force_exit(monkeypatch, seams) -> None:
    seams.cleanup.side_effect = OSError("pid file unreadable")
    seams.drain.side_effect = OSError("disk wedged")
    seams.session_log.side_effect = OSError("disk wedged")
    monkeypatch.setattr(
        tracing_provider, "flush_for_exit_blocking", MagicMock(side_effect=RuntimeError("gone"))
    )
    seams.stop_log.side_effect = RuntimeError("listener gone")
    handlers = _install(monkeypatch)

    handlers[signal.SIGINT]()
    handlers[signal.SIGINT]()
    _join_force_exit(seams)

    assert seams.flush.call_count == 2
    seams.compat.hard_exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_a_closed_stdout_cannot_strand_the_claimed_force_exit(monkeypatch, seams) -> None:
    """The claim turns every later signal away, so the status line failing
    (a closed stdout pipe) must not stop the exit from being started."""

    class _ClosedPipe:
        def write(self, _text: str) -> int:
            raise BrokenPipeError("stdout reader went away")

        def flush(self) -> None:
            raise BrokenPipeError("stdout reader went away")

    monkeypatch.setattr(sys, "stdout", _ClosedPipe())
    handlers = _install(monkeypatch)

    handlers[signal.SIGINT]()
    handlers[signal.SIGINT]()  # does not raise
    _join_force_exit(seams)

    assert len(seams.timers) == 1
    assert seams.flush.call_count == 2
    seams.compat.hard_exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_the_force_exit_is_backstopped_by_a_deadline(monkeypatch, seams) -> None:
    """A step that overruns its own bound (the orphan sweep has none) cannot
    hold the process: a daemon timer hard-exits at the deadline."""
    release = threading.Event()
    seams.cleanup.side_effect = lambda **_k: release.wait(10.0)
    handlers = _install(monkeypatch)
    try:
        handlers[signal.SIGINT]()
        handlers[signal.SIGINT]()
        (timer,) = seams.timers
        assert timer.name == "kc-force-exit-deadline"
        assert timer.daemon
        assert timer.is_alive()
        assert timer.interval == gw._FORCE_EXIT_DEADLINE_SECS  # type: ignore[attr-defined]
        timer.function(*timer.args)  # type: ignore[attr-defined]  # what it does at expiry
        seams.compat.hard_exit.assert_called_once_with(0)
    finally:
        release.set()
    _join_force_exit(seams)


def test_the_deadline_never_cuts_a_drain_keeping_to_its_bound() -> None:
    from kiro_crew import pre_exec_stops
    from kiro_crew import sel as sel_mod

    bounds = (
        2 * sel_mod._HARD_EXIT_FLUSH_TIMEOUT_SECS
        # The session log's drain, its floors included.
        + pre_exec_stops.QUEUED_WRITE_DRAIN_DEADLINE_SECS
        + tracing_provider.EXIT_FLUSH_SECS
        + eventlog_hooks.SHUTDOWN_DRAIN_SECONDS
        + sent_log.SHUTDOWN_DRAIN_SECONDS
        + 2.0
    )
    assert gw._FORCE_EXIT_DEADLINE_SECS > bounds


@pytest.mark.asyncio
async def test_without_a_thread_the_force_exit_drains_inline(monkeypatch, seams) -> None:
    """When no thread can be started the handler drains inline: a blocked loop
    for the drains' bounded time beats exiting over the audit tail."""

    def _no_thread(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(
        gw,
        "threading",
        SimpleNamespace(Event=threading.Event, Timer=MagicMock(), Thread=_no_thread),
    )
    handlers = _install(monkeypatch)

    handlers[signal.SIGINT]()
    handlers[signal.SIGINT]()

    assert seams.flush.call_count == 2
    seams.stop_log.assert_called_once_with(timeout=2.0)
    seams.compat.hard_exit.assert_called_once_with(0)


# ── the graceful exit yields to a claimed force exit ─────────────────────────


@pytest.mark.asyncio
async def test_the_park_returns_when_no_force_exit_is_claimed() -> None:
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    await orch._park_if_force_exit_claimed()  # handlers never installed
    orch._force_exit_claimed = threading.Event()
    await orch._park_if_force_exit_claimed()


@pytest.mark.asyncio
async def test_the_park_never_returns_once_a_force_exit_is_claimed() -> None:
    """Returning would unwind run() and start interpreter shutdown under the
    force thread's drain; the park keeps the coroutine suspended instead."""
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch._force_exit_claimed = threading.Event()
    orch._force_exit_claimed.set()
    task = asyncio.create_task(orch._park_if_force_exit_claimed())
    await asyncio.sleep(0)  # the task's first step has run
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_off_the_main_thread_no_handler_is_installed(monkeypatch, seams) -> None:
    def _not_main_thread(_sig: Any, _cb: Any, *_args: Any) -> None:
        raise RuntimeError("set_wakeup_fd only works in main thread")

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", _not_main_thread)
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)

    orch._install_shutdown_signal_handlers()  # skipped quietly, as under an xdist worker

    seams.event.set.assert_not_called()


# ── the bounded exit ──────────────────────────────────────────────────────────


class _NoExitOs:
    """The facade's ``os`` with ``_exit`` recorded instead of ending the process."""

    def __init__(self) -> None:
        self._exit = MagicMock(name="os._exit")

    def __getattr__(self, name: str) -> Any:
        import os

        return getattr(os, name)


@pytest.mark.parametrize("drain_fails", ["returns-false", "raises"])
@pytest.mark.asyncio
async def test_the_exit_path_runs_every_drain_and_exits_once(
    monkeypatch, seams, caplog, drain_fails: str
) -> None:
    from kiro_crew.crew_log import emit as crew_log_emit

    no_exit = _NoExitOs()
    monkeypatch.setattr(gw, "os", no_exit)
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    monkeypatch.setattr(gw, "flush_audit_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(cli_mod, "drain_log_queue_before_hard_exit", AsyncMock())
    drain_kwargs: dict[str, Any] = (
        {"return_value": False}
        if drain_fails == "returns-false"
        else {"side_effect": OSError("disk wedged")}
    )
    monkeypatch.setattr(crew_log_emit, "drain_for_shutdown", MagicMock(**drain_kwargs))
    monkeypatch.setattr(skill_usage, "flush_all_for_shutdown", MagicMock(**drain_kwargs))
    seams.drain.configure_mock(**drain_kwargs)
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch.dashboard_state = None
    orch._dashboard_port = 0
    orch._sign_in_refresher_task = None
    orch._shutdown = AsyncMock(side_effect=RuntimeError("teardown wedged"))

    # The session's log and the member event log drain in the helper the in-place
    # restart shares, which logs under its own name.
    with (
        caplog.at_level("DEBUG", logger="kiro_crew.slack.gateway"),
        caplog.at_level("DEBUG", logger="kiro_crew.pre_exec_stops"),
    ):
        await orch._shutdown_and_exit()

    no_exit._exit.assert_called_once_with(0)
    seams.cleanup.assert_called_once_with()
    gw.flush_audit_queue_before_hard_exit.assert_awaited_once_with()
    cli_mod.drain_log_queue_before_hard_exit.assert_awaited_once_with()
    assert "Graceful shutdown failed after" in caplog.text
    if drain_fails == "returns-false":
        assert "the session's log did not fully drain before exit" in caplog.text
        assert "the member event log did not fully drain before exit" in caplog.text
    else:
        assert "the session's log drain failed during shutdown" in caplog.text
        assert "the member event log drain failed during shutdown" in caplog.text
    if drain_fails == "returns-false":
        assert "the skill-usage ledger did not fully flush before exit" in caplog.text
    else:
        assert "the skill-usage ledger flush failed during shutdown" in caplog.text


def _bare_orchestrator() -> Any:
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch.dashboard_state = None
    orch._dashboard_port = 0
    orch._sign_in_refresher_task = None
    orch._shutdown = AsyncMock()
    return orch


def _deadline_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == gw.logger.name and r.getMessage().startswith("Graceful shutdown")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [RuntimeError, TimeoutError])
async def test_a_shutdown_step_that_raises_is_named_and_not_worded_as_a_timeout(
    monkeypatch, seams, caplog, error_type
) -> None:
    """An error in ``_shutdown()`` names the step it came from and keeps its traceback,
    even a ``TimeoutError`` of the step's own: only the stop's deadline is a timeout."""
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    _graceful_exit_seams(monkeypatch)
    # A safety net, never a race: the broker stop raises on its first call.
    monkeypatch.setattr(gw, "GRACEFUL_SHUTDOWN_SECS", FALLBACK_TIMEOUT_SECS)
    orch = _make_orchestrator(test_mode=True)
    orch.sessions = _mock_sessions()
    orch._stop_mcp_broker_for_exit = AsyncMock(side_effect=error_type("broker stop failed"))

    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.gateway"):
        await orch._shutdown_and_exit()

    (line,) = _deadline_lines(caplog)
    assert line.getMessage().startswith("Graceful shutdown failed after ")
    assert "in step 'stopping the MCP broker' — force exiting" in line.getMessage()
    assert line.exc_info is not None and isinstance(line.exc_info[1], error_type)
    # The broker stop runs beside the closes; its error surfaces at the last wait.
    orch.sessions.close_all.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("raised_before_the_wait", [None, RuntimeError])
async def test_a_shutdown_held_past_its_deadline_names_the_step_and_the_time(
    monkeypatch, seams, caplog, raised_before_the_wait
) -> None:
    """The deadline line says how long the stop ran and which step the budget ended in.
    Its traceback is the cut's, and holds an error the held wait was cleaning up after."""
    _graceful_exit_seams(monkeypatch)
    # The held step never finishes, so this budget always runs out.
    monkeypatch.setattr(gw, "GRACEFUL_SHUTDOWN_SECS", 0.05)  # flake-ok: held step never ends
    orch = _bare_orchestrator()

    async def _held_in_a_step() -> None:
        orch._shutdown_step = "closing sessions, channels and the dashboard"
        try:
            if raised_before_the_wait is not None:
                raise raised_before_the_wait("session close failed")
        finally:
            await asyncio.Event().wait()

    orch._shutdown = _held_in_a_step

    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.gateway"):
        await orch._shutdown_and_exit()

    (line,) = _deadline_lines(caplog)
    assert line.getMessage().startswith("Graceful shutdown timed out after ")
    assert line.getMessage().endswith(
        "s in step 'closing sessions, channels and the dashboard' — force exiting"
    )
    assert line.exc_info is not None and isinstance(line.exc_info[1], TimeoutError)
    traceback_text = logging.Formatter().formatException(line.exc_info)
    if raised_before_the_wait is None:
        assert "session close failed" not in traceback_text
    else:
        assert "RuntimeError: session close failed" in traceback_text


@pytest.mark.asyncio
async def test_a_deadline_in_the_broker_wait_is_no_warning(monkeypatch, seams, caplog) -> None:
    """The broker's own bound outlasts the graceful one and its stop is shielded, so a
    deadline in that last wait is an expected exit: one plain line, no traceback."""
    _graceful_exit_seams(monkeypatch)
    # A zero budget cuts at the stop's first wait, which is the broker's here.
    monkeypatch.setattr(gw, "GRACEFUL_SHUTDOWN_SECS", 0)
    orch = _bare_orchestrator()

    async def _only_the_broker_is_left() -> None:
        orch._shutdown_step = "stopping the MCP broker"
        await asyncio.Event().wait()

    orch._shutdown = _only_the_broker_is_left

    with caplog.at_level(logging.INFO, logger="kiro_crew.slack.gateway"):
        await orch._shutdown_and_exit()

    assert _deadline_lines(caplog) == []
    (line,) = [r for r in caplog.records if r.getMessage().startswith("MCP broker still stopping")]
    assert line.levelno == logging.INFO and line.exc_info is None


@pytest.mark.asyncio
@pytest.mark.parametrize("raised_after_the_cut", [None, RuntimeError])
async def test_a_step_that_absorbs_the_deadline_still_gets_the_timeout_line(
    monkeypatch, seams, caplog, raised_after_the_cut
) -> None:
    """A step that catches the deadline's cut (cron's stop can) lets later steps run
    and rename the step; the one line still names the step the deadline came in,
    whether the stop then returns or raises."""
    _graceful_exit_seams(monkeypatch)
    # A zero budget cuts at the stop's first wait, inside the step set before it.
    monkeypatch.setattr(gw, "GRACEFUL_SHUTDOWN_SECS", 0)
    orch = _bare_orchestrator()

    async def _absorbs_the_cut() -> None:
        orch._shutdown_step = "stopping cron"
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass
        orch._shutdown_step = "stopping the heartbeat"
        if raised_after_the_cut is not None:
            raise raised_after_the_cut("heartbeat stop failed")

    orch._shutdown = _absorbs_the_cut

    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.gateway"):
        await orch._shutdown_and_exit()

    (line,) = _deadline_lines(caplog)
    assert line.getMessage().startswith("Graceful shutdown timed out after ")
    assert line.getMessage().endswith("s in step 'stopping cron' — force exiting")
    if raised_after_the_cut is None:
        assert line.exc_info is None
    else:
        assert line.exc_info is not None and isinstance(line.exc_info[1], raised_after_the_cut)


@pytest.mark.asyncio
async def test_a_deadline_in_the_autonudge_drain_names_the_drain_after_the_cut_teardown(
    monkeypatch, seams, caplog
) -> None:
    """The deadline's cut in the AutoNudge drain runs the rest of the teardown, which
    names its own steps; the one timeout line still names the drain."""
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    from kiro_crew.dashboard import crash_dump_store, restart_resume
    from kiro_crew.platform import policy_distribution

    _graceful_exit_seams(monkeypatch)
    # A zero budget cuts at the stop's first wait. With the stop mark and the resume
    # record stubbed and the policy refresher's stop failing at import, nothing before
    # the drain waits.
    monkeypatch.setattr(gw, "GRACEFUL_SHUTDOWN_SECS", 0)
    monkeypatch.setattr(crash_dump_store, "mark_planned_exit", AsyncMock())
    monkeypatch.setattr(restart_resume, "record_running_slots", AsyncMock())
    monkeypatch.delattr(policy_distribution, "stop_refresher")
    orch = _make_orchestrator(test_mode=True)
    orch.sessions = _mock_sessions()

    async def _drain_held_until_cut() -> None:
        await asyncio.Event().wait()

    async def _teardown_names_its_own_step(**_kw: Any) -> None:
        orch._shutdown_step = "stopping cron"

    orch.autonudge_svc = MagicMock()
    orch.autonudge_svc.shutdown = _drain_held_until_cut
    orch._stop_services_and_sessions = _teardown_names_its_own_step

    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.gateway"):
        await orch._shutdown_and_exit()

    (line,) = _deadline_lines(caplog)
    assert line.getMessage().startswith("Graceful shutdown timed out after ")
    assert line.getMessage().endswith("s in step 'draining AutoNudge' — force exiting")
    assert line.exc_info is not None and isinstance(line.exc_info[1], TimeoutError)
    # The cut teardown ran after the deadline and renamed the step.
    assert orch._shutdown_step == "stopping cron"


@pytest.mark.asyncio
async def test_the_stop_mark_goes_down_before_any_record(monkeypatch, seams) -> None:
    """A kill during the stop is then no crash for the next start."""
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    from kiro_crew.dashboard import crash_dump_store, restart_resume

    _graceful_exit_seams(monkeypatch)
    calls: list[str] = []

    async def _note(what: str, *_a: Any, **_kw: Any) -> None:
        calls.append(what)

    monkeypatch.setattr(crash_dump_store, "mark_planned_exit", lambda: _note("mark"))
    monkeypatch.setattr(restart_resume, "record_running_slots", lambda *a, **k: _note("chats"))
    orch = _make_orchestrator(test_mode=True)
    orch.sessions = _mock_sessions()

    await orch._shutdown_and_exit()

    assert calls == ["mark", "chats"]  # no dashboard here, so no wake record


@pytest.mark.asyncio
async def test_the_exit_path_waits_for_a_connection_renewal(monkeypatch, seams) -> None:
    from kiro_crew.connections import renewal_tasks

    monkeypatch.setattr(renewal_tasks, "_running", set())
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    started, answered, order = asyncio.Event(), asyncio.Event(), []

    async def _renewal() -> None:
        started.set()
        await answered.wait()
        for _ in range(3):  # the vault write takes a few more turns of the loop
            await asyncio.to_thread(lambda: None)
        order.append("stored")

    renewal = asyncio.create_task(renewal_tasks.run_to_end(_renewal()))
    await await_until(started)
    no_exit = _NoExitOs()
    no_exit._exit = MagicMock(side_effect=lambda _code: order.append("exit"))
    monkeypatch.setattr(gw, "os", no_exit)
    orch = _bare_orchestrator()
    orch._shutdown = AsyncMock(side_effect=answered.set)
    waits: list[float] = []
    drain = renewal_tasks.drain_renewals

    async def _drain(timeout: float = renewal_tasks.RENEWAL_DRAIN_SECS) -> None:
        waits.append(timeout)
        await drain(timeout)

    monkeypatch.setattr(renewal_tasks, "drain_renewals", _drain)
    await orch._shutdown_and_exit()
    await renewal
    assert order == ["stored", "exit"]
    # What is left of a bound that is inside the shutdown's own.
    assert len(waits) == 1 and 0 < waits[0] <= renewal_tasks.RENEWAL_DRAIN_SECS
    assert renewal_tasks.RENEWAL_DRAIN_SECS < gw.GRACEFUL_SHUTDOWN_SECS


@pytest.mark.asyncio
async def test_a_renewal_asked_for_during_the_graceful_stop_is_not_started(
    monkeypatch, seams
) -> None:
    from kiro_crew.connections import renewal_tasks
    from kiro_crew.connections.crew_oauth import CrewOAuthError

    monkeypatch.setattr(renewal_tasks, "_running", set())
    monkeypatch.setattr(renewal_tasks, "_closed_by", set())
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    monkeypatch.setattr(gw, "os", _NoExitOs())
    refused: list[str] = []

    async def _renewal() -> None:
        raise AssertionError("a renewal started after the exit began")

    async def _stop_asks_for_a_renewal() -> None:
        try:
            await renewal_tasks.run_to_end(_renewal())
        except CrewOAuthError as exc:
            refused.append(exc.code)

    orch = _bare_orchestrator()
    orch._shutdown = _stop_asks_for_a_renewal
    await orch._shutdown_and_exit()
    assert refused == ["gateway_restarting"]


@pytest.mark.asyncio
async def test_the_exit_path_persists_skill_hits_accepted_inside_the_debounce_window(
    monkeypatch, seams, tmp_path
) -> None:
    # The gateway leaves through os._exit, which skips atexit and kills the
    # daemon flush thread. A hit record() accepted inside the 60 s window must
    # still be on disk once _shutdown_and_exit has run.
    from kiro_crew.skill_usage import SkillUsageLedger

    monkeypatch.setattr(skill_usage, "_live_ledgers", weakref.WeakSet())
    no_exit = _NoExitOs()
    monkeypatch.setattr(gw, "os", no_exit)
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    monkeypatch.setattr(gw, "flush_audit_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(cli_mod, "drain_log_queue_before_hard_exit", AsyncMock())
    path = tmp_path / "skill-usage.json"
    ledger = SkillUsageLedger(path)
    ledger._last_flush = time.time() + 3600  # inside the window: record() spawns no write
    ledger.record("alpha")
    ledger.record("alpha")
    assert not path.exists(), "precondition: the hits are debounced, only in memory"

    await _bare_orchestrator()._shutdown_and_exit()

    no_exit._exit.assert_called_once_with(0)
    assert SkillUsageLedger(path).score("alpha")[0] == 2.0
    assert not ledger.dirty


@pytest.mark.asyncio
async def test_a_wedged_skill_usage_flush_cannot_hold_the_exit(monkeypatch, seams) -> None:
    release = threading.Event()

    def _wedged() -> bool:
        release.wait(10)
        return True

    monkeypatch.setattr(skill_usage, "flush_all_for_shutdown", _wedged)
    monkeypatch.setattr(skill_usage, "SHUTDOWN_FLUSH_SECS", 0.05)
    no_exit = _NoExitOs()
    monkeypatch.setattr(gw, "os", no_exit)
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    monkeypatch.setattr(gw, "flush_audit_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(cli_mod, "drain_log_queue_before_hard_exit", AsyncMock())
    try:
        await _bare_orchestrator()._shutdown_and_exit()
        no_exit._exit.assert_called_once_with(0)
    finally:
        release.set()


@pytest.mark.asyncio
async def test_the_exit_path_releases_shared_crew_slices_a_timed_out_shutdown_skipped(
    monkeypatch, seams
) -> None:
    from kiro_crew.shared_crew import admission_gate

    no_exit = _NoExitOs()
    monkeypatch.setattr(gw, "os", no_exit)
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    monkeypatch.setattr(gw, "flush_audit_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(cli_mod, "drain_log_queue_before_hard_exit", AsyncMock())
    order: list[str] = []
    seams.cleanup.side_effect = lambda *a, **k: order.append("reap")

    async def release() -> int:
        order.append("release")
        return 1

    monkeypatch.setattr(admission_gate, "shutdown_cleanup", release)
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch.dashboard_state = None
    orch._dashboard_port = 0
    orch._sign_in_refresher_task = None
    orch._shutdown = AsyncMock(side_effect=asyncio.TimeoutError())

    await orch._shutdown_and_exit()

    # After the runtimes are reaped, before the hard exit.
    assert order == ["reap", "release"]
    no_exit._exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_the_exit_path_stops_app_backends_a_timed_out_shutdown_never_reached(
    monkeypatch, seams
) -> None:
    """The dashboard cleanup hook that stops the spawned app backends runs only once
    the web server's in-flight requests drain, so an open log stream lets the
    graceful deadline cut the shutdown before it. The exit path stops what is still
    tracked before its hard exit, and leaves an adopted backend running."""
    import kiro_crew.apps.backend as backend
    from kiro_crew.apps import hooks_integration

    no_exit = _graceful_exit_seams(monkeypatch)
    order: list[str] = []
    no_exit._exit.side_effect = lambda code: order.append("exit")
    spawned = backend.AppProcess(app_name="spawned-app", proc=MagicMock(name="proc"))
    adopted = backend.AppProcess(app_name="adopted-app", proc=None, port=4242, adopted_pids=[123])
    monkeypatch.setattr(backend, "_processes", {"spawned-app": spawned, "adopted-app": adopted})

    def _stop(name: str) -> bool:
        order.append(f"stop {name}")
        return True

    monkeypatch.setattr(hooks_integration, "stop_app_backend", _stop)
    orch = _bare_orchestrator()
    orch._shutdown = AsyncMock(side_effect=asyncio.TimeoutError())

    await orch._shutdown_and_exit()

    assert order == ["stop spawned-app", "exit"]


@pytest.mark.parametrize("stdout", ["writable", "hung-up"])
@pytest.mark.asyncio
async def test_the_graceful_exit_runs_to_its_exit_whatever_stdout_does(
    monkeypatch, seams, stdout: str
) -> None:
    """A gateway detached from a terminal that has since closed fails every write
    to stdout. Neither banner may stop the shutdown: the teardown, the orphan
    sweep after the last banner, the clean-exit mark and the exit all still run.
    On a writable stdout both banners print, in order."""
    from kiro_crew.dashboard import crash_dump_store

    no_exit = _graceful_exit_seams(monkeypatch)
    monkeypatch.setattr(crash_dump_store, "mark_clean_exit", AsyncMock())
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out if stdout == "writable" else _HungUpTerminal())
    orch = _bare_orchestrator()

    try:
        await orch._shutdown_and_exit()
    except OSError as exc:
        pytest.fail(f"a banner print stopped the graceful exit: {exc}")

    orch._shutdown.assert_awaited_once_with()
    seams.cleanup.assert_called_once_with()
    crash_dump_store.mark_clean_exit.assert_awaited_once_with()
    no_exit._exit.assert_called_once_with(0)
    if stdout == "writable":
        text = out.getvalue()
        assert text.index("👻 Shutting down…") < text.index("👻 Goodbye!")


@pytest.mark.asyncio
async def test_the_exit_sweep_starts_every_stop_at_once_even_past_the_shared_pool(
    monkeypatch,
) -> None:
    """A stop drops its records before it signals, then waits before escalating, so a
    stop left queued behind other stops when the hard exit lands leaves a backend
    nothing records. The exit sweep gives every backend its own worker: with one more
    backend than the shared subprocess pool has workers, every stop is running at
    the same moment."""
    import kiro_crew.apps.backend as backend
    from kiro_crew.apps import hooks_integration
    from kiro_crew.executors import subprocess_executor

    count = subprocess_executor()._max_workers + 1
    names = [f"app-{i}" for i in range(count)]
    monkeypatch.setattr(
        backend,
        "_processes",
        {name: backend.AppProcess(app_name=name, proc=MagicMock(name=name)) for name in names},
    )
    all_running = threading.Barrier(count)
    met: list[str] = []

    def _stop(name: str) -> bool:
        # Returns only once every stop is running at once. A stop that had to queue
        # never arrives, so the sweep's own budget ends the wait and the barrier is
        # broken below to free the workers.
        try:
            all_running.wait(timeout=FALLBACK_TIMEOUT_SECS)
        except threading.BrokenBarrierError:
            return False
        met.append(name)
        return True

    monkeypatch.setattr(hooks_integration, "stop_app_backend", _stop)

    try:
        await hooks_integration.stop_spawned_backends_at_exit()
    finally:
        all_running.abort()

    assert sorted(met) == sorted(names)


@pytest.mark.asyncio
async def test_the_exit_sweep_waits_for_a_stop_the_cleanup_hook_left_running(
    monkeypatch, caplog
) -> None:
    """The cleanup hook's sweep can reach its deadline with a stop still in its wait
    before SIGKILL, and that stop already dropped the backend's records, so the
    tracking table is empty at exit. The exit sweep still waits for it: the stop
    finishes, and is logged, before the hard exit."""
    import logging

    from kiro_crew.apps import hooks_integration

    started = threading.Event()
    release = threading.Event()
    tracked = [["slow-app"], []]

    def _names() -> list[str]:
        return tracked.pop(0)

    def _stop(name: str) -> bool:
        started.set()
        return release.wait(timeout=FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(hooks_integration, "spawned_backend_names", _names)
    monkeypatch.setattr(hooks_integration, "stop_app_backend", _stop)
    # A zero budget: the cleanup sweep returns at its deadline with the stop unfinished.
    monkeypatch.setattr(hooks_integration, "_BACKEND_STOP_BUDGET_SECS", 0)
    await hooks_integration._stop_spawned_backends()
    await async_wait_until(started.is_set, describe=lambda: "the cleanup stop never started")
    monkeypatch.setattr(hooks_integration, "_BACKEND_STOP_BUDGET_SECS", FALLBACK_TIMEOUT_SECS)
    await_stops = hooks_integration._await_stops

    async def _awaiting(stops: Any) -> None:
        release.set()  # the exit sweep has found the stop; only then may it end
        await await_stops(stops)

    monkeypatch.setattr(hooks_integration, "_await_stops", _awaiting)

    with caplog.at_level(logging.INFO, logger=hooks_integration.logger.name):
        await hooks_integration.stop_spawned_backends_at_exit()

    assert "Stopped app backend on gateway shutdown: slow-app" in caplog.messages


async def _reached(barrier: asyncio.Event, task: asyncio.Task[Any]) -> None:
    """Wait for ``barrier``, bounded, and fail at once if ``task`` ends first.

    A producer that raises before it sets the barrier would otherwise leave
    the test waiting until the outer pytest timeout kills the worker.
    """
    waiter = asyncio.ensure_future(barrier.wait())
    done, _ = await asyncio.wait({waiter, task}, timeout=10.0, return_when=asyncio.FIRST_COMPLETED)
    if waiter in done:
        return
    waiter.cancel()
    if task in done:
        task.result()  # re-raises the producer's failure
        pytest.fail("the exit path returned before reaching the barrier")
    pytest.fail("the exit path never reached the barrier")


def _graceful_exit_seams(monkeypatch: pytest.MonkeyPatch) -> _NoExitOs:
    no_exit = _NoExitOs()
    monkeypatch.setattr(gw, "os", no_exit)
    monkeypatch.setattr(gw, "drain_sign_in_refresher", AsyncMock())
    monkeypatch.setattr(gw, "flush_audit_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(cli_mod, "drain_log_queue_before_hard_exit", AsyncMock())
    monkeypatch.setattr(skill_usage, "flush_all_for_shutdown", MagicMock(return_value=True))
    from kiro_crew.shared_crew import admission_gate

    monkeypatch.setattr(admission_gate, "shutdown_cleanup", AsyncMock(return_value=0))
    return no_exit


@pytest.mark.asyncio
async def test_the_graceful_exit_saves_who_wrote_in_each_chat_with_nothing_after_it(
    monkeypatch, seams
) -> None:
    """A turn that opened after the save would come back as if nobody had written it."""
    from kiro_crew.dashboard import kept_wake_marks

    order: list[str] = []
    no_exit = _graceful_exit_seams(monkeypatch)
    no_exit._exit.side_effect = lambda _code: order.append("exit")
    orch = _bare_orchestrator()
    orch.dashboard_state = SimpleNamespace(_bind_refused_stop=False)

    async def _save(state: object) -> None:
        assert state is orch.dashboard_state
        order.append("marks saved")
        asyncio.get_running_loop().call_soon(order.append, "the loop ran")

    monkeypatch.setattr(kept_wake_marks, "save_at_exit", _save)
    await orch._shutdown_and_exit()
    assert order[:2] == ["marks saved", "exit"]


@pytest.mark.asyncio
async def test_a_claimed_force_exit_parks_the_graceful_exit_before_its_drains(
    monkeypatch, seams
) -> None:
    """The force thread owns both drains and the exit once claimed, so the
    graceful exit neither drains under it nor ``os._exit``s over its tail."""
    no_exit = _graceful_exit_seams(monkeypatch)
    orch = _bare_orchestrator()
    orch._force_exit_claimed = threading.Event()
    orch._force_exit_claimed.set()
    parked = asyncio.Event()
    real_park = orch._park_if_force_exit_claimed

    async def _observed_park() -> None:
        parked.set()
        await real_park()

    orch._park_if_force_exit_claimed = _observed_park

    task = asyncio.create_task(orch._shutdown_and_exit())
    try:
        await _reached(parked, task)
        await asyncio.sleep(0)
        assert not task.done()
        gw.flush_audit_queue_before_hard_exit.assert_not_awaited()
        cli_mod.drain_log_queue_before_hard_exit.assert_not_awaited()
        no_exit._exit.assert_not_called()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_a_force_exit_claimed_during_the_sel_drain_parks_before_the_log_drain(
    monkeypatch, seams
) -> None:
    """A second signal landing while the graceful SEL drain runs: the graceful
    exit must not stop the gateway.log listener under the force thread's SEL
    drain, nor exit over it."""
    no_exit = _graceful_exit_seams(monkeypatch)
    orch = _bare_orchestrator()
    orch._force_exit_claimed = threading.Event()
    flushed = asyncio.Event()

    async def _flush_then_second_signal() -> None:
        orch._force_exit_claimed.set()
        flushed.set()

    gw.flush_audit_queue_before_hard_exit.side_effect = _flush_then_second_signal

    task = asyncio.create_task(orch._shutdown_and_exit())
    try:
        await _reached(flushed, task)
        await asyncio.sleep(0)
        assert not task.done()
        gw.flush_audit_queue_before_hard_exit.assert_awaited_once_with()
        cli_mod.drain_log_queue_before_hard_exit.assert_not_awaited()
        no_exit._exit.assert_not_called()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_an_unclaimed_force_exit_leaves_the_graceful_exit_as_it_was(
    monkeypatch, seams
) -> None:
    no_exit = _graceful_exit_seams(monkeypatch)
    orch = _bare_orchestrator()
    orch._force_exit_claimed = threading.Event()

    await orch._shutdown_and_exit()

    gw.flush_audit_queue_before_hard_exit.assert_awaited_once_with()
    cli_mod.drain_log_queue_before_hard_exit.assert_awaited_once_with()
    no_exit._exit.assert_called_once_with(0)


@pytest.mark.asyncio
async def test_the_exit_path_marks_the_clean_exit_last_before_its_hard_exit(
    monkeypatch, seams
) -> None:
    # A teardown that wedges and is then killed never reaches the mark, so its
    # header-only crash dump is kept as the trace of that death.
    from kiro_crew.dashboard import crash_dump_store

    order: list[str] = []
    no_exit = _graceful_exit_seams(monkeypatch)
    no_exit._exit.side_effect = lambda _code: order.append("exit")
    cli_mod.drain_log_queue_before_hard_exit.side_effect = lambda: order.append("log drain")
    monkeypatch.setattr(crash_dump_store, "record_clean_exit", lambda *_: order.append("marked"))
    orch = _bare_orchestrator()
    orch._shutdown = AsyncMock(side_effect=lambda: order.append("shutdown"))

    await orch._shutdown_and_exit()

    assert order[0] == "shutdown"
    assert order[-3:] == ["log drain", "marked", "exit"]


@pytest.mark.asyncio
@pytest.mark.parametrize("written", ["clean-exit-mark", "who-wrote-in-each-chat"])
async def test_a_force_exit_claimed_during_a_last_write_still_owns_the_exit(
    monkeypatch, seams, written
) -> None:
    # Each is awaited off the loop, so a second signal can land while it is
    # written; the graceful exit must then park instead of exiting over the force
    # thread's drains.
    from kiro_crew.dashboard import crash_dump_store, kept_wake_marks

    no_exit = _graceful_exit_seams(monkeypatch)
    orch = _bare_orchestrator()
    orch._force_exit_claimed = threading.Event()

    async def _save(_state) -> None:
        orch._force_exit_claimed.set()

    if written == "clean-exit-mark":
        monkeypatch.setattr(
            crash_dump_store, "record_clean_exit", lambda *_: orch._force_exit_claimed.set()
        )
    else:
        orch.dashboard_state = SimpleNamespace(_bind_refused_stop=False)
        monkeypatch.setattr(kept_wake_marks, "save_at_exit", _save)
    parked = asyncio.Event()
    real_park = orch._park_if_force_exit_claimed

    async def _park() -> None:
        # The write is the only thing that claims, so a claimed park comes after it.
        if orch._force_exit_claimed.is_set():
            parked.set()
        await real_park()

    orch._park_if_force_exit_claimed = _park

    task = asyncio.create_task(orch._shutdown_and_exit())
    try:
        # Unparked, the mocked os._exit returns, the task ends, and _reached fails.
        await _reached(parked, task)
        await asyncio.sleep(0)
        assert not task.done()
        no_exit._exit.assert_not_called()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
@pytest.mark.parametrize("test_mode", [False, True])
async def test_the_teardown_awaits_one_skill_view_prune_after_the_sessions_close(
    monkeypatch, test_mode
) -> None:
    # Each closed runtime prunes its views on a daemon thread the hard exit can cut,
    # and a home stopped then deleted has no next boot drain. So the
    # teardown awaits one more prune once every session has ended and the cut turns
    # have saved; test mode skips it, like the boot drain.
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    from kiro_crew.agent_sdk.drivers import acp as acp_driver

    order: list[str] = []

    async def _unwound(_state: Any) -> None:
        order.append("unwound")

    monkeypatch.setattr(gw, "wait_for_unwinding_turns", _unwound)
    monkeypatch.setattr(
        acp_driver, "prune_skill_view_aliases_at_stop", lambda: order.append("prune") or 0
    )
    orch = _make_orchestrator(test_mode=test_mode)
    orch.sessions = _mock_sessions()
    orch.sessions.close_all = AsyncMock(side_effect=lambda: order.append("close_all"))

    await orch._stop_services_and_sessions()

    assert order == ["close_all", "unwound"] + ([] if test_mode else ["prune"])


@pytest.mark.asyncio
async def test_the_mcp_broker_stop_runs_beside_the_closes_and_is_awaited_last(monkeypatch) -> None:
    # The broker's stop has a bound of its own, longer than the whole graceful
    # budget. Awaited alone before the session close, it spent that budget first.
    # Started beside the closes and awaited last, it delays neither the close nor
    # the save of the cut turns after it.
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    order: list[str] = []
    unwound = asyncio.Event()

    async def _unwound(_state: Any) -> None:
        order.append("unwound")
        unwound.set()

    async def _broker_stop() -> None:
        order.append("broker stop started")
        try:
            await asyncio.wait_for(unwound.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        except TimeoutError:
            # Awaited before the closes, it waits on a step that never runs.
            order.append("broker stop timed out")
            return
        order.append("broker stop finished")

    monkeypatch.setattr(gw, "wait_for_unwinding_turns", _unwound)
    orch = _make_orchestrator(test_mode=True)
    orch.sessions = _mock_sessions()
    orch.sessions.close_all = AsyncMock(side_effect=lambda: order.append("close_all"))
    orch._stop_mcp_broker_for_exit = _broker_stop

    await orch._stop_services_and_sessions()

    assert order == ["broker stop started", "close_all", "unwound", "broker stop finished"]
