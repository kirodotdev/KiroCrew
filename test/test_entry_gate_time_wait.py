"""The entry port on Windows waits out the previous run's closed connections.

``_bind_once`` binds ``SO_EXCLUSIVEADDRUSE`` on Windows, which can refuse a port with
``EADDRINUSE`` while connections of the previous run are still in TIME_WAIT. So on
Windows ``entry_gate.start`` tries again, up to the gateway's ``_TIME_WAIT_BUDGET_SECS``,
when no process listens on the port; anywhere else, and for a port a process listens
on, the start stops at once as before. ``IS_WINDOWS`` and the listener lookup are
faked: the code is the same on every host.
"""

from __future__ import annotations

import errno
import logging
import socket

import pytest
from test_entry_gate import reserved_sockets, runner  # noqa: F401 -- fixtures register by import

from kiro_crew import platform_compat
from kiro_crew.dashboard import entry_gate, server

#: Four tries (powers of two, so the division is exact) a sixty-fourth of a second apart.
_WAIT_EVERY = 1 / 64
_WAIT_BUDGET = 4 / 64
#: What ``probe_port_listeners`` answers: a completed lookup that finds nobody.
_NOBODY = ([], True)
#: A process listening on 127.0.0.1, as a completed lookup finds it.
_A_LISTENER = ([platform_compat.PortListener(4242, "127.0.0.1", "4")], True)


def _bind_wait(monkeypatch, *, windows: bool, holders) -> list[int]:
    """Fake the platform, shorten the wait and answer the listener lookup with *holders*.

    *holders* is what ``probe_port_listeners`` returns, a ``(listeners, completed)``
    pair, or an exception it raises. Returns the ports the lookup was asked about.
    """
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    # The wait counts tries (budget / pace) and reads no clock: these two set the count.
    monkeypatch.setattr(entry_gate, "_TIME_WAIT_RETRY_SECS", _WAIT_EVERY)  # flake-ok: a try count
    monkeypatch.setattr(server, "_TIME_WAIT_BUDGET_SECS", _WAIT_BUDGET)  # flake-ok: a try count
    looked: list[int] = []

    def _lookup(port):
        looked.append(port)
        if isinstance(holders, BaseException):
            raise holders
        return holders

    monkeypatch.setattr(platform_compat, "probe_port_listeners", _lookup)
    return looked


def _busy_then_free(
    monkeypatch, reserved_sockets, *, busy: int, code: int = errno.EADDRINUSE  # noqa: F811
) -> list[tuple[str, int]]:
    """``_bind_once`` refuses 127.0.0.1 *busy* times with *code*, then hands over the reservations.

    A host the fixture reserved nothing for fails as a machine with no IPv6 loopback does.
    """
    asked: list[tuple[str, int]] = []
    left = [busy]

    def _bind(host, port):
        asked.append((host, port))
        if host == entry_gate.BIND_ADDRESS and left[0]:
            left[0] -= 1
            raise OSError(code, "refused")
        if host not in reserved_sockets:
            raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")
        return reserved_sockets[host]

    monkeypatch.setattr(server, "_bind_once", _bind)
    return asked


def _v4_tries(asked: list[tuple[str, int]]) -> int:
    return sum(1 for host, _ in asked if host == entry_gate.BIND_ADDRESS)


@pytest.mark.asyncio
async def test_on_windows_a_port_no_process_listens_on_is_waited_for(
    runner, monkeypatch, reserved_sockets, caplog  # noqa: F811 -- imported fixtures
) -> None:
    looked = _bind_wait(monkeypatch, windows=True, holders=_NOBODY)
    asked = _busy_then_free(monkeypatch, reserved_sockets, busy=2)
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    ref = entry_gate.GateRef()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.entry_gate"):
        sites = await entry_gate.start(ref, runner, port, 5476)
    assert _v4_tries(asked) == 3
    # The lookup runs once, on the first refusal, as on the gateway's own port.
    assert looked == [port]
    assert len(sites) == len(reserved_sockets)
    assert ref.gate == entry_gate.EntryGate(port=port)
    waits = [r.getMessage() for r in caplog.records if "waiting up to" in r.getMessage()]
    assert waits == [
        f"entry port {port} is in use and no process listens on it: on Windows closed "
        f"connections of the previous run can hold it; waiting up to {_WAIT_BUDGET:.0f}s "
        "for it to be released"
    ]


@pytest.mark.asyncio
async def test_on_windows_the_wait_ends_with_the_budget_and_leaves_no_gate(
    runner, monkeypatch, reserved_sockets, caplog  # noqa: F811 -- imported fixtures
) -> None:
    _bind_wait(monkeypatch, windows=True, holders=_NOBODY)
    asked = _busy_then_free(monkeypatch, reserved_sockets, busy=100)
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    ref = entry_gate.GateRef()
    with (
        caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.entry_gate"),
        pytest.raises(entry_gate.EntryPortError) as stopped,
    ):
        await entry_gate.start(ref, runner, port, 5476)
    assert stopped.value.__cause__.errno == errno.EADDRINUSE
    assert _v4_tries(asked) == int(_WAIT_BUDGET / _WAIT_EVERY) == 4
    assert ref.gate is None
    assert runner.addresses == []
    assert any("still in use after" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("windows", "holders", "code", "lookups"),
    [
        (True, _A_LISTENER, errno.EADDRINUSE, 1),
        # No netstat, or netstat ran and exited nonzero: the probe found nobody
        # because it did not finish, which is not "nobody listens".
        (True, ([], False), errno.EADDRINUSE, 1),
        (True, RuntimeError("netstat failed"), errno.EADDRINUSE, 1),
        (True, _NOBODY, errno.EACCES, 0),
        (False, _NOBODY, errno.EADDRINUSE, 0),
    ],
    ids=[
        "windows-a-process-listens",
        "windows-lookup-incomplete",
        "windows-lookup-fails",
        "windows-other-error",
        "posix",
    ],
)
async def test_the_start_stops_at_once_unless_windows_finds_no_listener(
    runner, monkeypatch, reserved_sockets, windows, holders, code, lookups  # noqa: F811
) -> None:
    looked = _bind_wait(monkeypatch, windows=windows, holders=holders)
    asked = _busy_then_free(monkeypatch, reserved_sockets, busy=1, code=code)
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    ref = entry_gate.GateRef()
    with pytest.raises(entry_gate.EntryPortError) as stopped:
        await entry_gate.start(ref, runner, port, 5476)
    assert stopped.value.__cause__.errno == code
    assert _v4_tries(asked) == 1
    assert len(looked) == lookups
    assert ref.gate is None
    assert runner.addresses == []


@pytest.mark.asyncio
async def test_on_windows_a_refused_ipv6_bind_releases_127_0_0_1_before_the_lookup(
    runner, monkeypatch, reserved_sockets  # noqa: F811 -- imported fixtures
) -> None:
    """Nothing stays bound between two tries, so the lookup never finds this gateway."""
    real = server._bind_once
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    first: list[socket.socket] = []
    closed_at_lookup: list[bool] = []
    asked: list[tuple[str, int]] = []

    def _bind(host, port_):
        asked.append((host, port_))
        if not first:
            # A real listener for the first try of 127.0.0.1, on a port of its own.
            assert host == "127.0.0.1"
            first.append(real("127.0.0.1", 0))
            return first[0]
        if len(asked) == 2:
            assert host == "::1"
            raise OSError(errno.EADDRINUSE, "address in use")
        if host not in reserved_sockets:
            raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")
        return reserved_sockets[host]

    _bind_wait(monkeypatch, windows=True, holders=_NOBODY)

    def _lookup(port_):
        closed_at_lookup.append(first[0].fileno() == -1)
        return _NOBODY

    monkeypatch.setattr(platform_compat, "probe_port_listeners", _lookup)
    monkeypatch.setattr(server, "_bind_once", _bind)
    ref = entry_gate.GateRef()
    sites = await entry_gate.start(ref, runner, port, 5476)
    assert closed_at_lookup == [True]
    assert asked[:3] == [("127.0.0.1", port), ("::1", port), ("127.0.0.1", port)]
    assert len(sites) == len(reserved_sockets)
    assert ref.gate == entry_gate.EntryGate(port=port)
