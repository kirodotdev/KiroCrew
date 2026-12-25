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
from types import SimpleNamespace
from typing import Any

import pytest
from runtime_fabric_fakes import Clock
from test_kas_mcp_lazy_relay import _call, _Relay, _request

from kiro_crew import kas_mcp_lazy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

IDLE, RECHECK = 20.0, 30.0
ANNOUNCES = {"tools": {"listChanged": True}, "prompts": {}}


class _Sleeps:
    """The watcher's ``wake`` event: each sleep passes on the clock at once.

    Sleeping with no deadline ends the watch, so what it slept is the whole story.
    """

    def __init__(self, clock: Clock, relay: _Relay) -> None:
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
def clock() -> Clock:
    return Clock()


@pytest.fixture
def make(monkeypatch: pytest.MonkeyPatch, clock: Clock):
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


def _sleeps(relay: _Relay, clock: Clock) -> list[float | None]:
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
    started: list[Any] = []
    real_started = kas_mcp_lazy._started
    monkeypatch.setattr(
        kas_mcp_lazy, "_started", lambda *a: started.append(real_started(*a)) or started[-1]
    )
    asker.open(lambda: True)
    (loop,) = started  # its own thread, whatever else this worker runs
    asker.close()
    loop.join(FALLBACK_TIMEOUT_SECS)
    os.rmdir(directory / kas_mcp_lazy.LIVE_DIR)
    os.rmdir(directory)
    assert not loop.is_alive()
    assert waits == [None]


# -- start turns ---------------------------------------------------------------
class _Turns(kas_mcp_lazy._StartSlots):
    """One engine's turns, each an open file a test can see given back."""

    def __init__(self, directory: Path) -> None:
        super().__init__(None, 0)
        self.directory = directory
        self.taken: list[int] = []

    def acquire(self) -> int | None:
        turn = os.open(self.directory / f"turn{len(self.taken)}", os.O_RDWR | os.O_CREAT)
        self.taken.append(turn)
        return turn


def _held(turn: int) -> bool:
    try:
        os.fstat(turn)
    except OSError:
        return False
    return True


def test_rf_row_49_a_server_stuck_in_its_handshake_gives_its_turn_up(make, clock, tmp_path) -> None:
    turns = _Turns(tmp_path)
    relay = make(slots=turns)
    relay.silent.add("initialize")
    relay.send(_request(1, "initialize", {}))
    (turn,) = turns.taken
    hold = kas_mcp_lazy._SLOT_HOLD_SECS
    assert relay.lazy.wake.is_set(), "the watcher learns of the turn at once"
    assert relay.lazy.watch_step() == hold
    clock.now += hold - 1
    assert relay.lazy.watch_step() == 1.0 and _held(turn)
    clock.now += 1
    assert relay.lazy.watch_step() is None
    assert not _held(turn)

    # The server was left to start: its late answer still reaches the session.
    server = relay.server()
    assert not server.ended.is_set()
    server.reply({"jsonrpc": "2.0", "id": 1, "result": {"answered": "late"}})
    assert relay.answer(1)["result"] == {"answered": "late"}
    wait_until(lambda: relay.lazy.next_deadline() == clock.now + IDLE)


def test_rf_row_49_a_restart_waiting_for_its_handshake_gives_its_turn_up_too(
    make, clock, tmp_path
) -> None:
    turns = _Turns(tmp_path)
    relay = make(slots=turns)
    relay.open()
    _settled(relay)
    clock.now += IDLE
    assert relay.lazy.watch_step() == 0.0
    relay.silent.add("initialize")
    call = threading.Thread(target=relay.send, args=(_call(5, "count"),), daemon=True)
    call.start()
    wait_until(lambda: len(relay.servers) == 2 and relay.server().received)
    clock.now += kas_mcp_lazy._SLOT_HOLD_SECS
    relay.lazy.watch_step()
    assert not _held(turns.taken[1])
    replay = relay.server().received[0]
    relay.server().reply({"jsonrpc": "2.0", "id": replay["id"], "result": {}})
    assert relay.answer(5)["result"]["content"][0]["text"] == "count"
    call.join(FALLBACK_TIMEOUT_SECS)
    assert not call.is_alive()


@pytest.mark.skipif(os.name == "nt", reason="flock")
def test_rf_row_49_another_chats_server_starts_once_the_stuck_ones_give_up(
    make, clock, tmp_path, monkeypatch
) -> None:
    """Four of chat A's servers hold every turn of the engine; chat B's healthy one waits
    for the hold at most, not for the whole time it would wait for a turn."""
    cap = kas_mcp_lazy.START_CAP
    stuck: list[_Relay] = []
    for _ in range(cap):
        # Started before the next is made: ``make`` points the launcher at its own server.
        relay = make(slots=kas_mcp_lazy._StartSlots(str(tmp_path), cap))
        relay.silent.add("initialize")
        relay.send(_request(1, "initialize", {}))
        stuck.append(relay)

    def held() -> list[bool]:
        return [relay.lazy.backend.slot is not None for relay in stuck]

    found: list[list[bool]] = []

    def pause(secs: float) -> None:
        found.append(held())
        clock.now += secs
        for relay in stuck:
            relay.lazy.watch_step()

    began = clock.now
    with monkeypatch.context() as m:
        # The turn's own wait runs on the same clock as the watchers here.
        m.setattr(kas_mcp_lazy, "time", SimpleNamespace(monotonic=clock, sleep=pause))
        turn = kas_mcp_lazy._StartSlots(str(tmp_path), cap).acquire()
    waited = clock.now - began
    assert turn is not None
    kas_mcp_lazy._release(turn)
    assert found and found[0] == [True] * cap, "every turn is taken when the chat asks"
    assert waited <= kas_mcp_lazy._SLOT_HOLD_SECS + 2 * kas_mcp_lazy._SLOT_POLL_SECS


def test_the_engine_is_told_every_declared_list_is_announced(make) -> None:
    """KAS hears a ``list_changed`` only for a kind its handshake says announces, and the
    launcher announces a changed recheck; it still polls what the server does not announce."""
    relay = make(capabilities={"tools": {}, "prompts": {"listChanged": True}, "logging": {}})
    relay.open()
    told = relay.answer(1)["result"]["capabilities"]
    assert told == {
        "tools": {"listChanged": True},
        "prompts": {"listChanged": True},
        "logging": {},
    }
    assert relay.lazy.capabilities["tools"] == {}
