"""The lazy launcher wakes only when something is due, on a clock the test holds.

One launcher runs per session per server, so a poll in it is a poll per chat per server.
Each case drives the relay against the in-memory server of ``test_kas_mcp_lazy_relay``
and reads how long the launcher would sleep.
"""

from __future__ import annotations

import os
import socket
import threading
from pathlib import Path
from typing import Any

import pytest
from test_kas_mcp_lazy_relay import _call, _Relay, _request

from kiro_crew import kas_mcp_lazy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

IDLE, RECHECK = 20.0, 30.0
ANNOUNCES = {"tools": {"listChanged": True}, "prompts": {}}


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Sleeps:
    """The watcher's ``wake`` event: each sleep passes on the clock at once.

    Sleeping with no deadline ends the watch, so what it slept is the whole story.
    """

    def __init__(self, clock: _Clock, relay: _Relay) -> None:
        self.clock, self.relay, self.slept = clock, relay, []  # type: ignore[var-annotated]

    def set(self) -> None:
        return None

    def clear(self) -> None:
        return None

    def wait(self, timeout: float | None) -> None:
        self.slept.append(timeout)
        if timeout is None or len(self.slept) > 100:
            self.relay.lazy.done.set()
        else:
            self.clock.now += timeout


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def make(monkeypatch: pytest.MonkeyPatch, clock: _Clock):
    made: list[_Relay] = []

    def build(**kwargs: Any) -> _Relay:
        relay = _Relay(monkeypatch, idle=IDLE, recheck=RECHECK, clock=clock, **kwargs)
        made.append(relay)
        return relay

    yield build
    for relay in made:
        relay.close()


def _listed(relay: _Relay, *methods: str) -> None:
    relay.open()
    for i, method in enumerate(methods, start=2):
        relay.send(_request(i, method))
        relay.answer(i)


def _settled(relay: _Relay) -> None:
    wait_until(lambda: not relay.lazy.owed, describe=lambda: relay.lazy.owed)


def _sleeps(relay: _Relay, clock: _Clock) -> list[float | None]:
    recorder = _Sleeps(clock, relay)
    relay.lazy.wake = recorder  # type: ignore[assignment]
    relay.lazy.watch_idle()
    return recorder.slept


def test_rf_row_53_an_unused_server_is_stopped_with_one_wake_and_no_more(make, clock) -> None:
    relay = make()
    _listed(relay, "tools/list")
    clock.now += 5
    assert _sleeps(relay, clock) == [15.0, 0.0, None]
    assert relay.lazy.backend is None and relay.server().ended.is_set()


def test_rf_row_53_a_used_server_that_announces_its_changes_is_never_woken_for(make, clock) -> None:
    relay = make(capabilities=ANNOUNCES)
    _listed(relay, "tools/list")
    relay.send(_call(9, "count"))
    relay.answer(9)
    assert relay.lazy.pinned
    assert _sleeps(relay, clock) == [None]
    assert relay.server().methods().count("tools/list") == 1


def test_rf_row_53_only_lists_with_no_announcement_are_asked_again(make, clock) -> None:
    relay = make(capabilities=ANNOUNCES)
    _listed(relay, "tools/list", "prompts/list")
    relay.send(_call(9, "count"))
    relay.answer(9)
    assert relay.lazy.watch_step() == RECHECK
    clock.now += RECHECK
    assert relay.lazy.watch_step() == RECHECK
    _settled(relay)
    assert relay.server().methods().count("prompts/list") == 2
    assert relay.server().methods().count("tools/list") == 1


@pytest.mark.parametrize("listening", [False, True])
def test_a_stateless_server_announces_only_on_an_open_stream(make, clock, listening) -> None:
    relay = make(capabilities=ANNOUNCES)
    relay.send(_request(1, "server/discover", {"_meta": {"a": 1}}))
    relay.answer(1)
    if listening:
        relay.send(_request(8, "subscriptions/listen"))
    relay.send(_request(2, "tools/list"))
    relay.answer(2)
    assert relay.lazy._unannounced_lists() == ([] if listening else ["tools/list\0null"])


def test_rf_row_53_a_server_started_again_is_not_stopped_early_a_second_time(make, clock) -> None:
    relay = make()
    _listed(relay, "tools/list")
    clock.now += IDLE
    assert relay.lazy.watch_step() == 0.0
    assert relay.lazy.backend is None

    # A list asked for after the recheck time starts it again, and nothing pins it.
    clock.now += RECHECK
    relay.send(_request(7, "tools/list"))
    relay.answer(7)
    wait_until(lambda: len(relay.servers) == 2, describe=lambda: relay.servers)
    second = relay.server()
    wait_until(lambda: "tools/list" in second.methods(), describe=second.methods)
    _settled(relay)
    assert not relay.lazy.pinned
    clock.now += 100 * IDLE
    relay.lazy.watch_step()
    _settled(relay)
    assert relay.lazy.backend is not None and not second.ended.is_set()
    assert len(relay.servers) == 2


def test_the_watcher_is_woken_only_for_a_sooner_deadline(make, clock) -> None:
    relay = make()
    relay.open()
    lazy = relay.lazy
    assert lazy.watch_step() == IDLE
    lazy.wake.clear()
    # The session keeps the server busy: its deadline only moves later.
    clock.now += 5
    relay.send(_request(2, "logging/setLevel", {"level": "info"}))
    relay.answer(2)
    _settled(relay)
    assert not lazy.wake.is_set()
    assert lazy.watch_step() == IDLE
    # Nothing was due while an answer was owed; the answer brings a deadline back.
    with lazy.lock:
        lazy.owed["x"] = ""
    assert lazy.watch_step() is None
    lazy.wake.clear()
    with lazy.lock:
        lazy.owed.pop("x")
        lazy._watch_sooner()
    assert lazy.wake.is_set()


def test_the_watch_ends_with_the_launcher(make, clock) -> None:
    relay = make(capabilities=ANNOUNCES)
    relay.open()
    relay.send(_call(2, "count"))
    relay.answer(2)
    watcher = threading.Thread(target=relay.lazy.watch_idle, daemon=True)
    watcher.start()
    relay.lazy.finish(0)
    watcher.join(FALLBACK_TIMEOUT_SECS)
    assert not watcher.is_alive()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or os.name == "nt", reason="POSIX socket")
def test_rf_row_53_the_ask_socket_waits_with_no_timeout_and_ends_when_closed(monkeypatch) -> None:
    waits: list[Any] = []
    real = kas_mcp_lazy.selectors.DefaultSelector

    class _Selector(real):  # type: ignore[valid-type,misc]
        def select(self, timeout: float | None = None) -> Any:
            waits.append(timeout)
            return super().select(timeout)

    monkeypatch.setattr(kas_mcp_lazy.selectors, "DefaultSelector", _Selector)
    directory = Path(os.environ.get("TMPDIR", "/tmp")) / f"kd{os.getpid()}"
    asker = kas_mcp_lazy._AskSocket(str(directory), "abc123")
    if asker.path is None:
        pytest.skip("temporary directory too long for a socket path")
    before = set(threading.enumerate())
    asker.open(lambda: True)
    (loop,) = set(threading.enumerate()) - before
    asker.close()
    loop.join(FALLBACK_TIMEOUT_SECS)
    os.rmdir(directory / kas_mcp_lazy.LIVE_DIR)
    os.rmdir(directory)
    assert not loop.is_alive()
    assert waits == [None]
