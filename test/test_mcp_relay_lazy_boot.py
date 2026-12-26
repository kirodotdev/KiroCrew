"""A server whose tool list its gateway relayed boots on the client's first request.

``kiro_crew.mcp_entry.slim_server`` waits in ``mcp_listing_relay.wait_for_a_request``
once the relay has answered ``tools/list``, and loads its configuration, platform and
handlers only when a frame arrives that they serve. What is held here: a ping is
answered and a notification carried without a boot; the first request ends the wait and
is left for the loop, with any request behind it still in the pipe; a client that leaves
first boots nothing; a boot that fails answers the waiting request with an error and
still fails as at start, and a retried start-up waits for the next request; a server
whose list was not relayed starts as it always has.
"""

from __future__ import annotations

import io
import json
import os
import queue
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected  # noqa: F401 -- autouse fixture
from test_mcp_slim_entry import startup  # noqa: F401 -- the start-up fixture

import kiro_crew.mcp_shared as mcp_shared
import kiro_crew.platform as kc_platform
from kiro_crew import mcp_entry
from kiro_crew import mcp_listing_relay as relay
from kiro_crew import mcp_shared_wire
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
_CANCELLED = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}}
_PING = {"jsonrpc": "2.0", "id": 7, "method": "ping"}
_CALL = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "alpha"}}
_CALL_2 = {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "beta"}}
_REAL_WAIT = relay.wait_for_a_request


class _Client:
    """A pipe-backed stdin and every answer written to the client."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        read_fd, self._write_fd = os.pipe()
        self.stdin = io.TextIOWrapper(io.open(read_fd, "rb"))
        self.answers: list[tuple[Any, Any, Any]] = []
        monkeypatch.setattr(sys, "stdin", self.stdin)
        monkeypatch.setattr(mcp_shared, "respond", self._record)

    def _record(self, req_id: Any, result: Any, error: Any = None) -> bool:
        self.answers.append((req_id, result, error))
        return True

    def send(self, *frames: dict[str, Any]) -> None:
        for frame in frames:
            os.write(self._write_fd, (json.dumps(frame) + "\n").encode("utf-8"))

    def hang_up(self) -> None:
        if self._write_fd >= 0:
            os.close(self._write_fd)
            self._write_fd = -1

    def close(self) -> None:
        self.hang_up()
        self.stdin.close()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Client]:
    made = _Client(monkeypatch)
    yield made
    made.close()


def _listed() -> relay.RelayedFrames:
    frames = relay.RelayedFrames()
    frames.init_params, frames.listed = {"capabilities": {}}, True
    return frames


# ── the wait ────────────────────────────────────────────────────────────────


def test_the_first_request_ends_the_wait_and_the_next_stays_in_the_pipe(client: _Client) -> None:
    client.send(_INITIALIZED, _PING, _CANCELLED, _CALL, _CALL_2)
    frames = _listed()
    assert relay.wait_for_a_request(frames) is True
    assert client.answers == [(7, {}, None)]  # the ping, as the loop answers it
    assert list(frames.pending) == [_INITIALIZED, _CANCELLED, _CALL]
    # Two calls at once: one boot; the second waits in the pipe for the loop.
    assert mcp_shared_wire._frame_within(client.stdin, None, FALLBACK_TIMEOUT_SECS) == _CALL_2


def test_a_client_that_leaves_before_asking_boots_nothing(client: _Client) -> None:
    client.send(_INITIALIZED, _PING)
    client.hang_up()
    assert relay.wait_for_a_request(_listed()) is False
    assert client.answers == [(7, {}, None)]


def test_a_malformed_frame_ends_the_wait_unanswered(client: _Client) -> None:
    malformed = {"jsonrpc": "2.0", "id": 5}
    client.send(malformed)
    frames = _listed()
    assert relay.wait_for_a_request(frames) is True
    assert client.answers == [] and list(frames.pending) == [malformed]


def test_a_read_error_from_the_pump_is_left_for_the_loop_to_raise() -> None:
    """Where a pump thread reads stdin (Windows), its read error ends the wait and stays
    in its queue, so the loop raises it rather than waiting on a pump that has ended."""
    frames = _listed()
    frames.pump = queue.Queue(maxsize=4)
    error = OSError("stdin went away")
    frames.pump.put(_INITIALIZED)
    frames.pump.put(error)
    assert relay.wait_for_a_request(frames) is True
    assert list(frames.pending) == [_INITIALIZED]
    with pytest.raises(OSError) as raised:
        mcp_shared_wire._frame_within(None, frames.pump, None)
    assert raised.value is error


def test_notifications_alone_end_the_wait_at_the_cap(client: _Client) -> None:
    client.send(*[_INITIALIZED] * relay.MAX_CARRIED_BEFORE_BOOT)
    frames = _listed()
    assert relay.wait_for_a_request(frames) is True
    assert len(frames.pending) == relay.MAX_CARRIED_BEFORE_BOOT


# ── the start-up around it ──────────────────────────────────────────────────


@pytest.fixture
def relayed(startup: dict, monkeypatch: pytest.MonkeyPatch) -> relay.RelayedFrames:  # noqa: F811
    """A relayed list, and the order of the wait, the boot and the frames' hand-over."""
    frames = _listed()
    monkeypatch.setattr(mcp_entry, "_relay_before_boot", lambda _command: frames)

    def wait(waiting: relay.RelayedFrames) -> bool:
        startup.setdefault("order", []).append("wait")
        waiting.pending.append(_CALL)
        return True

    def boot(cfg: Any) -> None:
        startup.setdefault("order", []).append("boot")

    def hand_over(_command: str, given: Any = None) -> None:
        startup.setdefault("handed", []).append(list(given.pending))

    monkeypatch.setattr(relay, "wait_for_a_request", wait)
    monkeypatch.setattr(kc_platform, "boot_platform", boot)
    monkeypatch.setattr(mcp_entry, "_answer_before_handlers", hand_over)
    return frames


def test_a_relayed_server_boots_once_on_its_first_request(
    startup: dict,  # noqa: F811
    relayed: relay.RelayedFrames,
) -> None:
    from kiro_crew import mcp_guide

    assert mcp_entry.slim_server(["mcp-guide"]) is mcp_guide.run_mcp_server
    assert startup["order"] == ["wait", "boot"]
    assert startup["lock"][:1] == [True]  # the tree is held before the wait
    assert startup["handed"] == [[_CALL]]


def test_a_relayed_server_whose_client_left_returns_an_entry_that_ends(
    startup: dict,  # noqa: F811
    relayed: relay.RelayedFrames,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(relay, "wait_for_a_request", lambda _frames: False)
    assert mcp_entry.slim_server(["mcp-guide"]) is mcp_entry._ended
    assert "order" not in startup and startup["log"] == []


@pytest.mark.parametrize("fails", ["platform", "handlers"])
def test_a_boot_that_fails_answers_the_waiting_request_and_fails_as_at_start(
    fails: str,
    startup: dict,  # noqa: F811
    relayed: relay.RelayedFrames,
    client: _Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relayed.pending.append(_INITIALIZED)
    if fails == "platform":

        def refuse(cfg: Any) -> None:
            raise PlatformCompositionError("overlay missing")

        monkeypatch.setattr(kc_platform, "boot_platform", refuse)
        expected: type[Exception] = PlatformCompositionError
    else:
        # A second missing module is final: the healer retries only once.
        relayed.missing_module_seen = True
        monkeypatch.setitem(mcp_entry.SLIM_SERVERS, "mcp-guide", ("kiro_crew._no_such", "run"))
        expected = ModuleNotFoundError
    with pytest.raises(expected):
        mcp_entry.slim_server(["mcp-guide"])
    ((req_id, result, error),) = client.answers
    assert req_id == _CALL["id"] and result is None
    assert error["code"] == -32603 and "mcp-guide" in error["message"]
    assert list(relayed.pending) == [_INITIALIZED]  # answered once, notification kept
    assert "handed" not in startup  # the loop was given nothing to answer twice


def test_a_healed_start_up_answers_the_waiting_request_once(
    startup: dict,  # noqa: F811
    relayed: relay.RelayedFrames,
    client: _Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing module the console script heals (``_bootstrap._load_healing``) refuses
    nothing: the healed start-up boots for the same request and hands it to the loop once."""
    entry = mcp_entry.SLIM_SERVERS["mcp-guide"]
    monkeypatch.setitem(mcp_entry.SLIM_SERVERS, "mcp-guide", ("kiro_crew._no_such", "run"))
    with pytest.raises(ModuleNotFoundError):
        mcp_entry.slim_server(["mcp-guide"])
    assert client.answers == [] and list(relayed.pending) == [_CALL]
    mcp_entry.SLIM_SERVERS["mcp-guide"] = entry  # the heal
    # The real wait: it reads nothing more, since the request is already waiting.
    monkeypatch.setattr(relay, "wait_for_a_request", _REAL_WAIT)
    assert mcp_entry.slim_server(["mcp-guide"]) is not None
    assert client.answers == []  # nothing refused; the loop answers it
    assert startup["handed"] == [[_CALL]]  # handed over exactly once


@pytest.mark.parametrize("listed", [None, False])
def test_a_server_whose_list_was_not_relayed_boots_at_once(
    listed: bool | None,
    startup: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = None
    if listed is not None:
        frames = relay.RelayedFrames()
        frames.listed = listed
    monkeypatch.setattr(mcp_entry, "_relay_before_boot", lambda _command: frames)
    monkeypatch.setattr(relay, "wait_for_a_request", lambda _frames: pytest.fail("it waited"))
    assert mcp_entry.slim_server(["mcp-guide"]) is not None
    assert len(startup["boot"]) == 1


def test_a_detached_server_hands_the_waiting_request_to_the_full_cli(
    startup: dict,  # noqa: F811
    relayed: relay.RelayedFrames,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_entry, "_stderr_is", lambda _p: True)
    assert mcp_entry.slim_server(["mcp-core"]) is None
    assert startup["handed"] == [[_CALL]]
