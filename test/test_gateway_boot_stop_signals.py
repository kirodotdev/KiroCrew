"""A SIGTERM or hangup during boot ends in the shutdown path.

``GatewayOrchestrator.run`` holds both signals once its boot-time update apply is
done (``_hold_early_stop_signals``), and ``_install_shutdown_signal_handlers`` starts the
shutdown for one that arrived. Every case drives the methods with a stub loop: no
real signal is raised or installed, and nothing waits.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable

import pytest

from kiro_crew import platform_compat, session
from kiro_crew.slack.gateway import GatewayOrchestrator

pytestmark = pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX signals")


class _Loop:
    """Records handlers by signal; ``remove_signal_handler`` drops one."""

    def __init__(self) -> None:
        self.handlers: dict[signal.Signals, tuple[Callable[..., object], tuple]] = {}
        self.removed: list[signal.Signals] = []

    def add_signal_handler(self, sig, callback, *args) -> None:
        self.handlers[sig] = (callback, args)

    def remove_signal_handler(self, sig) -> bool:
        self.removed.append(sig)
        return self.handlers.pop(sig, None) is not None

    def fire(self, sig: signal.Signals) -> None:
        callback, args = self.handlers[sig]
        callback(*args)


def _refuse(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("one signal must never force an exit")


@pytest.fixture
def booted(monkeypatch):
    """An orchestrator, its stub loop and shutdown event, with boot's hold in place."""
    orchestrator = GatewayOrchestrator.__new__(GatewayOrchestrator)
    loop = _Loop()
    stopping = asyncio.Event()
    raised: list[signal.Signals] = []
    monkeypatch.setattr("kiro_crew.slack.gateway.shutdown_event", stopping)
    monkeypatch.setattr(platform_compat, "cancel_wheel_applies_in_flight", lambda _why: None)
    monkeypatch.setattr(platform_compat, "hard_exit", _refuse)
    monkeypatch.setattr(session, "cleanup_orphaned_sessions", _refuse)
    with pytest.MonkeyPatch.context() as during:
        during.setattr(asyncio, "get_running_loop", lambda: loop)
        during.setattr(signal, "getsignal", lambda _signum: signal.SIG_DFL)
        during.setattr(signal, "raise_signal", raised.append)
        orchestrator._hold_early_stop_signals()
        yield orchestrator, loop, stopping, raised


@pytest.mark.parametrize("sig", [signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)])
def test_a_stop_during_boot_starts_the_shutdown_once_the_handlers_are_in(booted, sig):
    orchestrator, loop, stopping, raised = booted

    loop.fire(sig)
    assert not stopping.is_set() and raised == []

    orchestrator._install_shutdown_signal_handlers()

    assert stopping.is_set()
    assert raised == []
    # The real handler replaced the hold, so a later signal takes the usual path.
    assert loop.handlers[sig][0].__name__ == "_on_signal"


def test_no_stop_during_boot_leaves_the_shutdown_event_alone(booted):
    orchestrator, loop, stopping, raised = booted

    orchestrator._install_shutdown_signal_handlers()

    assert not stopping.is_set() and raised == []
    assert signal.SIGHUP in loop.handlers


def test_a_second_stop_during_boot_ends_the_process_as_the_default_would(booted):
    _orchestrator, loop, stopping, raised = booted

    loop.fire(signal.SIGTERM)
    loop.fire(signal.SIGHUP)

    assert raised == [signal.SIGHUP]
    assert set(loop.removed) == {signal.SIGTERM, signal.SIGHUP}
    assert not stopping.is_set()


@pytest.mark.parametrize("held_one", [False, True])
def test_a_hold_call_queued_before_the_install_goes_to_the_real_handler(booted, held_one):
    """The loop can run a hold callback it queued just before the install replaced it."""
    orchestrator, loop, stopping, raised = booted
    stale_callback, stale_args = loop.handlers[signal.SIGTERM]
    if held_one:
        loop.fire(signal.SIGHUP)

    orchestrator._install_shutdown_signal_handlers()
    stale_callback(*stale_args)

    # A first stop starts the shutdown; a repeat is ignored as after the install.
    assert stopping.is_set()
    assert raised == [] and loop.removed == []


def test_a_hangup_ignored_at_start_stays_ignored(monkeypatch):
    orchestrator = GatewayOrchestrator.__new__(GatewayOrchestrator)
    loop = _Loop()
    monkeypatch.setattr("kiro_crew.slack.gateway.shutdown_event", asyncio.Event())
    with pytest.MonkeyPatch.context() as during:
        during.setattr(asyncio, "get_running_loop", lambda: loop)
        during.setattr(
            signal,
            "getsignal",
            lambda signum: signal.SIG_IGN if signum == signal.SIGHUP else signal.SIG_DFL,
        )
        orchestrator._hold_early_stop_signals()
        assert signal.SIGHUP not in loop.handlers
        orchestrator._install_shutdown_signal_handlers()

    assert signal.SIGHUP not in loop.handlers
    assert signal.SIGTERM in loop.handlers
