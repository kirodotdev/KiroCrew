"""Tests for ``kiro_crew.computer_use.atspi_bus``: finding the a11y bus.

Every bus is a :class:`computer_use_atspi_fake.FakeAtspiBus` handed out by its
address, /proc is a tree under ``tmp_path`` and the X server is a
:class:`computer_use_x11_fake.FakeXServer`, so nothing here reaches a real bus, a
real process table or a real display. Every call runs on one :class:`ManualClock`,
and a hang advances it to the bound, so nothing sleeps.
"""

from __future__ import annotations

import functools
import logging
import os
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import desktop_peer_fake
import pytest
from computer_use_atspi_fake import FakeAccessible, FakeAtspiBus, make_app
from computer_use_x11_fake import FakeDisplay, FakeXServer, connect_fake
from desktop_peer_fake import PeerSocket

from kiro_crew import dbus_client, platform_compat
from kiro_crew.computer_use import atspi_bus as ab
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import desktop_peer
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.atspi_tree import AtspiClient, Ref
from kiro_crew.dbus_client import DBusPeerRefused, DBusTimeout
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout, wait_until

APP = ":1.20"
PID = 4242
FRAME = "/org/a11y/atspi/accessible/1"
START = 1000.0
SESSION = "unix:path=/run/user/1000/bus"
A11Y = "unix:path=/run/user/1000/at-spi/bus,guid=0123"
#: A session bus that only a process's environment names.
HIDDEN = "unix:abstract=/tmp/dbus-hidden,guid=4567"
ENV = {"DBUS_SESSION_BUS_ADDRESS": SESSION}
#: Environment content that must never reach a log, an error or a result.
CANARY = "kc-environ-secret-value"


#: A test that needs a read which waits until the test lets it go.
needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this host has no FIFOs")


@pytest.fixture(autouse=True)
def listeners_here(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake bus has no socket, so its listener's credentials are planted and every
    listener runs in this namespace, on every OS, until a test plants otherwise."""
    desktop_peer_fake.plant(
        _floor_monkeypatch, lambda _pid: platform_compat.UserNamespaceRelation.SAME
    )


@pytest.fixture(autouse=True)
def environ_reads(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Wait for each environment read under the lost-run bound, and leave none running."""
    _floor_monkeypatch.setattr(ab, "ENVIRON_READ_SECS", default_timeout())
    yield
    assert not ab._reads, "a test left an environment read running"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(monotonic_start=START)


@pytest.fixture
def deadline(clock: ManualClock) -> float:
    return clock.monotonic() + at.WALK_DEADLINE_SECS


@pytest.fixture
def soon(clock: ManualClock) -> float:
    """A deadline that passes before one call's bound does."""
    return clock.monotonic() + at.CALL_TIMEOUT_SECS / 2


@pytest.fixture
def expired(clock: ManualClock) -> float:
    """A deadline already reached on the test's clock."""
    return clock.monotonic()


@pytest.fixture
def proc(tmp_path: Path) -> str:
    """An empty process table: the scan finds no process."""
    root = tmp_path / "proc"
    root.mkdir()
    return str(root)


@pytest.fixture
def me(tmp_path: Path) -> int:
    """The uid that owns the entries the tests write, as the scan reads it."""
    return os.stat(tmp_path).st_uid


@pytest.fixture
def posix_uid(monkeypatch: pytest.MonkeyPatch) -> int:
    """This process's uid as a POSIX host reports it, on every OS, for a call that
    names no uid: its listener is then judged against this one."""
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: 1000)
    return 1000


@pytest.fixture
def x_display() -> Iterator[tuple[FakeDisplay, FakeXServer, xw.X11Connection]]:
    display = FakeDisplay()
    server = FakeXServer(display=display)
    conn = connect_fake(server)
    yield display, server, conn
    conn.close()
    server.close()


class Connector:
    """A ``connect`` that hands out fakes by address and records what was asked.

    As ``dbus_client.connect`` does, a *refusal* is asked about the bus's listener
    before anything is sent, and a refused bus is closed and never called.
    """

    def __init__(
        self,
        buses: dict[str, FakeAtspiBus] | None = None,
        *,
        absent: str = "DBusConnectError",
    ) -> None:
        self.buses = buses or {}
        #: The ``dbus_client`` error a connect to any other address raises.
        self.absent = absent
        self.asked: list[str] = []

    def __call__(
        self,
        address: str,
        *,
        uid: int | None,
        deadline: float,
        clock: object,
        refusal: Callable[[Any], str] | None = None,
    ) -> Any:
        self.asked.append(address)
        bus = self.buses.get(address)
        if bus is None:
            raise getattr(dbus_client, self.absent)("nothing listens there")
        reason = "" if refusal is None else refusal(PeerSocket(bus.listener_credentials()))
        if reason:
            bus.close()
            raise DBusPeerRefused("the D-Bus bus that answered was not used", reason=reason)
        return bus


def find(
    env: Mapping[str, str],
    clock: ManualClock,
    connect: Connector,
    proc_root: str,
    until: float,
    *,
    uid: int | None,
    x_conn: xw.X11Connection | None = None,
) -> AtspiClient:
    """``open_client`` on the test's clock, bounded by *until* on that clock."""
    return ab.open_client(
        env,
        uid=uid,
        deadline=until,
        clock=clock.monotonic,
        connect=connect,
        proc_root=proc_root,
        x_conn=x_conn,
    )


def probe(
    env: Mapping[str, str],
    clock: ManualClock,
    connect: Connector,
    proc_root: str,
    until: float,
    *,
    uid: int | None,
    x_conn: xw.X11Connection | None = None,
) -> ab.BusState:
    """``bus_state`` on the test's clock, as :func:`find` calls ``open_client``."""
    return ab.bus_state(
        env,
        uid=uid,
        deadline=until,
        clock=clock.monotonic,
        connect=connect,
        proc_root=proc_root,
        x_conn=x_conn,
    )


def runtime_bus(uid: int) -> str:
    return f"unix:path=/run/user/{uid}/bus"


def tree(clock: ManualClock) -> FakeAtspiBus:
    """An a11y bus with one application and its frame."""
    window = FakeAccessible(
        role=at.ROLE_FRAME, name="Calculator", extents=(100, 100, 400, 500), children=[]
    )
    return FakeAtspiBus([make_app(APP, PID, [FRAME], {FRAME: window})], clock=clock)


def assert_tree(client: AtspiClient, deadline: float) -> None:
    assert client.applications(deadline=deadline) == ((Ref(APP, at.ROOT_PATH), PID),)


def process(
    proc_root: str,
    pid: int,
    environ: bytes = b"",
    *,
    session: int = 1,
    start: int = 100,
    exe: str = "",
) -> Path:
    """One process entry: its ``stat`` (session and start time), environment and program."""
    entry = Path(proc_root) / str(pid)
    entry.mkdir()
    # stat fields 3 to 6 are state, ppid, pgrp and session; field 22 is the start time.
    middle = " ".join(["0"] * 15)
    line = f"{pid} (proc) S 1 {pid} {session} {middle} {start} 0 0\n"
    (entry / "stat").write_bytes(line.encode("ascii"))
    (entry / "environ").write_bytes(environ)
    if exe:
        try:
            os.symlink(exe, entry / "exe")
        except OSError:
            pytest.skip("this host cannot make a symlink for a fake /proc/<pid>/exe")
    return entry


def environ(**variables: str) -> bytes:
    return b"".join(f"{k}={v}".encode("ascii") + b"\0" for k, v in variables.items())


def held(path: Path) -> Path:
    """Make *path* a FIFO: a read of it waits until :func:`release` lets it go.

    It stands in for the environment of a process that holds its memory lock, which a
    read of that environment waits on.
    """
    path.unlink(missing_ok=True)
    os.mkfifo(path)
    return path


def _let_go(fifo: Path) -> bool:
    """Open *fifo*'s write end once a read waits on it, and close it: that read ends."""
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return False
    os.close(fd)
    return True


def release(fifo: Path, threads: Sequence[threading.Thread] = ()) -> None:
    """Let the read waiting on *fifo* end, then wait until no read and none of *threads* runs."""
    wait_until(lambda: _let_go(fifo), describe=lambda: f"no read waits on {fifo.name}")
    wait_until(
        lambda: not getattr(ab, "_reads", None) and not any(t.is_alive() for t in threads),
        describe=lambda: "an environment read is still running",
    )


def on_a_thread(call: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    """*call* started on a thread of its own, and where its result or exception lands."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["result"] = call()
        except BaseException as exc:  # noqa: BLE001 - handed back to the test
            outcome["raised"] = exc

    thread = threading.Thread(target=run, name="kc-test-caller", daemon=True)
    thread.start()
    return thread, outcome


def ended(thread: threading.Thread) -> bool:
    """Whether *thread* ends within the lost-run bound."""
    thread.join(default_timeout())
    return not thread.is_alive()


# ---------------------------------------------------------------------------
# The environment and the runtime directory
# ---------------------------------------------------------------------------


def test_an_explicit_address_is_used_without_the_session_bus(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    connect = Connector({A11Y: tree(clock)})
    client = find({"AT_SPI_BUS_ADDRESS": A11Y}, clock, connect, proc, deadline, uid=1000)
    assert connect.asked == [A11Y]
    assert_tree(client, deadline)


@pytest.mark.parametrize("absent", ["DBusConnectError", "DBusNoListener"])
def test_an_explicit_address_that_does_not_connect_is_unavailable(
    absent: str, deadline: float, clock: ManualClock, proc: str
) -> None:
    # Whether the bus is proven absent or only could not be opened makes no difference here.
    connect = Connector(absent=absent)
    with pytest.raises(ab.AtspiUnavailable):
        find({"AT_SPI_BUS_ADDRESS": A11Y, **ENV}, clock, connect, proc, deadline, uid=1000)
    assert connect.asked == [A11Y]


@pytest.mark.parametrize("absent", ["DBusConnectError", "DBusNoListener"])
def test_a_session_bus_that_does_not_connect_gives_way_to_the_next(
    absent: str, deadline: float, clock: ManualClock, proc: str
) -> None:
    gone, per_user = "unix:path=/tmp/gone", "unix:path=/run/user/1000/bus"
    session = FakeAtspiBus(clock=clock)
    connect = Connector({per_user: session, A11Y: tree(clock)}, absent=absent)
    env = {"DBUS_SESSION_BUS_ADDRESS": gone}
    client = find(env, clock, connect, proc, deadline, uid=1000)
    assert connect.asked == [gone, per_user, A11Y]
    assert_tree(client, deadline)


def test_the_address_comes_from_get_address_on_an_owned_bus(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock)
    connect = Connector({SESSION: session, A11Y: tree(clock)})
    client = find(ENV, clock, connect, proc, deadline, uid=1000)
    assert connect.asked == [SESSION, A11Y]
    assert [c[3] for c in session.calls] == ["NameHasOwner", "GetAddress"]
    assert session.closed
    assert_tree(client, deadline)
    assert client.clock == clock.monotonic
    client.close()
    assert client.closed


def test_an_unowned_bus_is_never_asked_for_its_address(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock, a11y_owned=False, a11y_activatable=True)
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find(ENV, clock, Connector({SESSION: session}), proc, deadline, uid=1000)
    assert str(raised.value) == ab.ERR_ATSPI_NOT_RUNNING
    # Asked whether it starts on first use, as setup asks, and never for an address.
    assert [c[3] for c in session.calls] == ["NameHasOwner", "ListActivatableNames"]
    assert session.closed


@pytest.mark.parametrize("address", ["", None])
def test_a_failing_get_address_is_unavailable(
    deadline: float, clock: ManualClock, proc: str, address: str | None
) -> None:
    session = FakeAtspiBus(clock=clock, a11y_address=address)
    with pytest.raises(ab.AtspiUnavailable):
        find(ENV, clock, Connector({SESSION: session}), proc, deadline, uid=1000)
    assert [c[3] for c in session.calls] == ["NameHasOwner", "GetAddress"]
    assert session.closed


def test_a_later_session_candidate_is_tried(deadline: float, clock: ManualClock, proc: str) -> None:
    env = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere/bus"}
    connect = Connector({SESSION: FakeAtspiBus(clock=clock), A11Y: tree(clock)})
    find(env, clock, connect, proc, deadline, uid=1000)
    assert connect.asked == ["unix:path=/nowhere/bus", SESSION, A11Y]


def test_with_no_session_bus_there_is_no_tree(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    with pytest.raises(ab.AtspiUnavailable):
        find(ENV, clock, Connector(), proc, deadline, uid=None)


def test_a_hung_session_bus_times_out_and_is_closed(
    soon: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock)
    session.hang_members = {"NameHasOwner"}
    with pytest.raises(DBusTimeout):
        find(ENV, clock, Connector({SESSION: session}), proc, soon, uid=1000)
    assert session.closed
    assert clock.monotonic() == soon


def test_an_unreachable_a11y_bus_is_unavailable(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock)
    with pytest.raises(ab.AtspiUnavailable):
        find(ENV, clock, Connector({SESSION: session}), proc, deadline, uid=1000)


def test_the_unavailable_error_says_what_to_do() -> None:
    assert str(ab.AtspiUnavailable()) == ab.ERR_ATSPI_NOT_RUNNING


# ---------------------------------------------------------------------------
# bus_state
# ---------------------------------------------------------------------------


def test_bus_state_reads_is_enabled_and_never_writes_it(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock, is_enabled=False)
    a11y = tree(clock)
    state = probe(ENV, clock, Connector({SESSION: session, A11Y: a11y}), proc, deadline, uid=1000)
    assert state == ab.BusState(ab.BUS_REACHABLE, False, "running")
    assert [c[3] for c in session.calls] == ["NameHasOwner", "GetAddress", "Get"]
    assert session.violations == []
    assert session.closed
    # The a11y bus is connected to, as a call would be, and closed unasked.
    assert a11y.closed and a11y.calls == []


def test_bus_state_with_an_unreadable_is_enabled(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock, is_enabled=None)
    connect = Connector({SESSION: session, A11Y: tree(clock)})
    state = probe(ENV, clock, connect, proc, deadline, uid=1000)
    assert (state.state, state.enabled) == (ab.BUS_REACHABLE, None)


def test_bus_state_with_an_owner_whose_a11y_bus_does_not_answer(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    # A call would fail here, so setup does not read it as reachable.
    session = FakeAtspiBus(clock=clock)
    state = probe(ENV, clock, Connector({SESSION: session}), proc, deadline, uid=1000)
    assert state == ab.BusState(ab.BUS_NOT_RUNNING, None, "the a11y bus it names does not answer")
    assert session.closed


def test_bus_state_activatable_does_not_start_the_bus(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock, a11y_owned=False, a11y_activatable=True)
    state = probe(ENV, clock, Connector({SESSION: session}), proc, deadline, uid=1000)
    assert state.state == ab.BUS_ACTIVATABLE
    assert [c[3] for c in session.calls] == ["NameHasOwner", "ListActivatableNames"]


def test_bus_state_not_running(deadline: float, clock: ManualClock, proc: str) -> None:
    session = FakeAtspiBus(clock=clock, a11y_owned=False)
    state = probe(ENV, clock, Connector({SESSION: session}), proc, deadline, uid=1000)
    assert state.state == ab.BUS_NOT_RUNNING


def test_bus_state_never_raises_on_a_hung_session(
    soon: float, clock: ManualClock, proc: str
) -> None:
    session = FakeAtspiBus(clock=clock)
    session.hang_members = {"NameHasOwner"}
    state = probe(ENV, clock, Connector({SESSION: session}), proc, soon, uid=1000)
    assert state.state == ab.BUS_NOT_RUNNING
    assert "local.Timeout" in state.detail
    assert session.closed


def test_bus_state_without_a_session_bus(deadline: float, clock: ManualClock, proc: str) -> None:
    state = probe(ENV, clock, Connector(), proc, deadline, uid=None)
    assert state.state == ab.BUS_NO_SESSION


def test_bus_state_with_an_explicit_address(deadline: float, clock: ManualClock, proc: str) -> None:
    a11y = FakeAtspiBus(clock=clock)
    env = {"AT_SPI_BUS_ADDRESS": A11Y}
    reached = probe(env, clock, Connector({A11Y: a11y}), proc, deadline, uid=1000)
    assert reached.state == ab.BUS_REACHABLE
    assert a11y.closed
    missing = probe(env, clock, Connector(), proc, deadline, uid=1000)
    assert missing.state == ab.BUS_NOT_RUNNING


# ---------------------------------------------------------------------------
# The environment of this user's processes
# ---------------------------------------------------------------------------


def test_with_no_address_and_no_bus_socket_there_is_no_tree(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    # A gateway started over ssh: nothing in its environment, nothing at the
    # runtime path, and no process of this user names a bus.
    process(proc, 700, environ(HOME="/home/u"))
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [runtime_bus(me)]
    assert probe({}, clock, connect, proc, deadline, uid=me).state == ab.BUS_NO_SESSION


def test_a_process_environment_naming_the_session_bus_gives_a_tree(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    process(proc, 700, environ(HOME="/home/u", DBUS_SESSION_BUS_ADDRESS=HIDDEN, TOKEN=CANARY))
    before = dict(os.environ)
    session = FakeAtspiBus(clock=clock)
    connect = Connector({HIDDEN: session, A11Y: tree(clock)})
    client = find({}, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [runtime_bus(me), HIDDEN, A11Y]
    assert_tree(client, deadline)
    assert session.closed
    # The address went to connect as an argument: the gateway's environment is untouched.
    assert dict(os.environ) == before
    connect = Connector({HIDDEN: FakeAtspiBus(clock=clock), A11Y: tree(clock)})
    state = probe({}, clock, connect, proc, deadline, uid=me)
    assert state == ab.BusState(ab.BUS_REACHABLE, True, "running")


def test_a_process_naming_the_a11y_bus_itself_is_connected_to_directly(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    process(proc, 700, environ(AT_SPI_BUS_ADDRESS=A11Y, DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    connect = Connector({A11Y: tree(clock)})
    client = find({}, clock, connect, proc, deadline, uid=me)
    # The a11y bus a process names comes before the session bus it names.
    assert connect.asked == [runtime_bus(me), A11Y]
    assert_tree(client, deadline)
    a11y = FakeAtspiBus(clock=clock)
    state = probe({}, clock, Connector({A11Y: a11y}), proc, deadline, uid=me)
    assert state == ab.BusState(ab.BUS_REACHABLE, None, ab.FROM_PROCESS)
    assert a11y.closed


def test_an_unowned_session_bus_gives_way_to_a_process_named_one(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    unowned = FakeAtspiBus(clock=clock, a11y_owned=False)
    connect = Connector({SESSION: unowned, HIDDEN: FakeAtspiBus(clock=clock), A11Y: tree(clock)})
    find(ENV, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [SESSION, runtime_bus(me), HIDDEN, A11Y]
    assert unowned.closed


def test_an_address_two_sources_name_is_asked_once(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    # Every desktop process names the session bus the environment already named,
    # so that bus is asked once, however many of them name it.
    for pid in (700, 701):
        process(proc, pid, environ(DBUS_SESSION_BUS_ADDRESS=SESSION))
    unowned = FakeAtspiBus(clock=clock, a11y_owned=False)
    connect = Connector({SESSION: unowned})
    with pytest.raises(ab.AtspiUnavailable):
        find(ENV, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [SESSION, runtime_bus(me)]
    assert [c[3] for c in unowned.calls] == ["NameHasOwner", "ListActivatableNames"]


def test_another_users_process_is_never_read(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    process(proc, 701, environ(HOME="/home/u"))
    owners = {"700": me + 1}
    monkeypatch.setattr(ab, "_owner", lambda path: owners.get(os.path.basename(path), me))
    read: list[str] = []
    environ_addresses = ab._environ_addresses

    def recorded(proc_dir: str, uid: int, **bounds: Any) -> dict[str, str]:
        read.append(os.path.basename(proc_dir))
        return environ_addresses(proc_dir, uid, **bounds)

    monkeypatch.setattr(ab, "_environ_addresses", recorded)
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    # The other user's environment is never opened; this user's own process is.
    assert read == ["701"]
    assert connect.asked == [runtime_bus(me)]


def test_a_pid_another_user_took_over_during_the_read_is_dropped(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    asked: list[str] = []

    def owner(path: str) -> int:
        # The entry is this user's when ranked, and another user's once read.
        asked.append(path)
        return me if len(asked) == 1 else me + 1

    monkeypatch.setattr(ab, "_owner", owner)
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    assert len(asked) == 2
    assert connect.asked == [runtime_bus(me)]


def test_without_posix_ids_no_process_is_read(
    deadline: float, clock: ManualClock, proc: str
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=None)
    assert connect.asked == []


@pytest.mark.parametrize("fits", [True, False], ids=["inside-the-cap", "cut-by-the-cap"])
def test_an_oversized_environment_is_read_up_to_its_cap(
    deadline: float, clock: ManualClock, me: int, proc: str, fits: bool
) -> None:
    variable = f"DBUS_SESSION_BUS_ADDRESS={HIDDEN}".encode("ascii")
    # The padding ends the variable 8 bytes inside the cap, or 8 bytes past it.
    end = ab.MAX_ENVIRON_BYTES + (-8 if fits else 8)
    pad = b"PAD=" + b"x" * (end - len(variable) - len(b"PAD=") - 1) + b"\0"
    data = pad + variable + b"\0" + b"TAIL=" + b"y" * 4096 + b"\0"
    assert len(pad + variable) == end
    process(proc, 700, data)
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    # A cut variable is dropped whole, never taken as the shorter address it reads as.
    assert connect.asked == [runtime_bus(me)] + ([HIDDEN] if fits else [])


@needs_fifo
def test_a_process_whose_environment_is_not_read_in_time_does_not_hold_the_search(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = held(process(proc, 700) / "environ")
    monkeypatch.setattr(ab, "ENVIRON_READ_SECS", 0)
    connect = Connector()
    searcher, outcome = on_a_thread(lambda: find({}, clock, connect, proc, deadline, uid=me))
    try:
        assert ended(searcher), "the search waited on the environment read"
    finally:
        release(fifo, [searcher])
    raised = outcome.get("raised")
    assert isinstance(raised, ab.AtspiUnavailable)
    assert connect.asked == [runtime_bus(me)]
    # The environment it passed over may name the bus, so the error says so.
    assert str(raised) == ab.ERR_ATSPI_SEARCH_CUT


def test_a_process_passed_over_gives_way_to_the_next(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_dir = str(process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=SESSION), start=50))
    process(proc, 701, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN), start=60)
    read_environ = ab._read_environ

    def read(path: str, *, deadline: float, clock: Callable[[], float]) -> bytes | None:
        # The oldest process does not answer in time; the next one does.
        if os.path.dirname(path) == held_dir:
            return None
        return read_environ(path, deadline=deadline, clock=clock)

    monkeypatch.setattr(ab, "_read_environ", read)
    connect = Connector({HIDDEN: FakeAtspiBus(clock=clock), A11Y: tree(clock)})
    assert_tree(find({}, clock, connect, proc, deadline, uid=me), deadline)
    assert connect.asked == [runtime_bus(me), HIDDEN, A11Y]


@needs_fifo
def test_a_file_whose_read_still_runs_is_read_once_and_never_waited_past_the_bound(
    tmp_path: Path, deadline: float, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = held(tmp_path / "environ")
    monkeypatch.setattr(ab, "ENVIRON_READ_SECS", 0)
    started: list[str] = []
    run_read = ab._run_read

    def counted(path: str, read: Any) -> None:
        started.append(path)
        run_read(path, read)

    monkeypatch.setattr(ab, "_run_read", counted)
    try:
        assert ab._read_environ(str(fifo), deadline=deadline, clock=clock.monotonic) is None
        assert ab._read_environ(str(fifo), deadline=deadline, clock=clock.monotonic) is None
        # The second caller waited on the read the first one started.
        assert list(ab._reads) == [str(fifo)]
    finally:
        release(fifo)
    assert started == [str(fifo)]


@needs_fifo
def test_while_the_cap_of_reads_still_runs_no_other_environment_is_read(
    tmp_path: Path, deadline: float, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ab, "MAX_ENVIRON_READS", 1)
    fifo = held(tmp_path / "held")
    readable = tmp_path / "readable"
    readable.write_bytes(environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    with monkeypatch.context() as patched:
        patched.setattr(ab, "ENVIRON_READ_SECS", 0)
        assert ab._read_environ(str(fifo), deadline=deadline, clock=clock.monotonic) is None
    try:
        # The held read keeps its thread, so this one is never started.
        assert ab._read_environ(str(readable), deadline=deadline, clock=clock.monotonic) is None
        assert list(ab._reads) == [str(fifo)]
    finally:
        release(fifo)
    data = ab._read_environ(str(readable), deadline=deadline, clock=clock.monotonic)
    assert data == environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN)


def test_no_environment_is_read_past_the_deadline(
    tmp_path: Path, clock: ManualClock, expired: float
) -> None:
    readable = tmp_path / "readable"
    readable.write_bytes(environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    assert ab._read_environ(str(readable), deadline=expired, clock=clock.monotonic) is None
    assert not ab._reads


def test_the_first_entry_of_a_variable_decides(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    other = "unix:path=/tmp/second-bus"
    data = environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN) + environ(DBUS_SESSION_BUS_ADDRESS=other)
    process(proc, 700, data)
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [runtime_bus(me), HIDDEN]


@pytest.mark.parametrize(
    ("raw", "address"),
    [
        (HIDDEN.encode("ascii"), HIDDEN),
        (b"", ""),
        (b"unix:path=/" + b"a" * ab.MAX_ADDRESS_BYTES, ""),
        ("unix:path=/tmp/café".encode("utf-8"), ""),
        (b"unix:path=/tmp/\x1b[31mbus", ""),
    ],
    ids=["address", "empty", "too-long", "not-ascii", "control"],
)
def test_only_a_printable_bounded_value_is_an_address(raw: bytes, address: str) -> None:
    assert ab._address(raw) == address


def test_the_launcher_then_leaders_then_the_rest_are_asked_oldest_first(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    named = {
        500: "unix:path=/tmp/launcher",
        410: "unix:path=/tmp/old-leader",
        400: "unix:path=/tmp/new-leader",
        300: "unix:path=/tmp/oldest-other",
        310: "unix:path=/tmp/newer-other",
    }
    launcher = environ(DBUS_SESSION_BUS_ADDRESS=named[500])
    process(proc, 500, launcher, start=900, exe="/usr/libexec/at-spi-bus-launcher")
    process(proc, 400, environ(DBUS_SESSION_BUS_ADDRESS=named[400]), session=400, start=200)
    process(proc, 410, environ(DBUS_SESSION_BUS_ADDRESS=named[410]), session=410, start=150)
    process(proc, 310, environ(DBUS_SESSION_BUS_ADDRESS=named[310]), start=60)
    process(proc, 300, environ(DBUS_SESSION_BUS_ADDRESS=named[300]), start=50)
    # A process whose stat cannot be read is never ranked, so never read.
    unranked = process(proc, 200, environ(DBUS_SESSION_BUS_ADDRESS="unix:path=/tmp/unranked"))
    (unranked / "stat").unlink()
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [runtime_bus(me)] + [named[pid] for pid in (500, 410, 400, 300, 310)]


def test_the_scan_stops_at_its_entry_cap(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [runtime_bus(me)]
    # The bus may be one the scan never reached, so it is not called not running.
    assert str(raised.value) == ab.ERR_ATSPI_SEARCH_CUT
    state = probe({}, clock, Connector(), proc, deadline, uid=me)
    assert state == ab.BusState(ab.BUS_SEARCH_CUT, None, ab.SEARCH_CUT_DETAIL)
    # Setup reads the bus through the same walk and names the same reason.
    reason, _enabled = ls._bus(
        {},
        uid=me,
        deadline=deadline,
        clock=clock.monotonic,
        probe=functools.partial(ab.bus_state, connect=Connector(), proc_root=proc),
    )
    assert reason == ab.ERR_ATSPI_SEARCH_CUT


def test_other_users_processes_do_not_use_up_the_scan_cap(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    owners = {"700": me}
    monkeypatch.setattr(ab, "_owner", lambda path: owners.get(os.path.basename(path), me + 1))
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 1)
    for pid in (600, 601, 602, 700, 701):
        process(proc, pid)

    def ranked(clock: Callable[[], float], deadline: float) -> tuple[list[int], bool]:
        walk = ab._Walk()
        pids = ab._ranked_pids(proc_root=proc, uid=me, deadline=deadline, clock=clock, walk=walk)
        return pids, walk.cut

    assert ranked(clock.monotonic, deadline) == ([700], False)
    # The deadline covers their entries too.
    ticks = iter(range(10))
    del owners["700"]
    assert ranked(lambda: next(ticks), 3) == ([], True)
    assert next(ticks) == 4
    # One more process of this user is past the cap.
    owners.update({"700": me, "701": me})
    pids, cut = ranked(clock.monotonic, deadline)
    assert len(pids) == 1 and cut


def test_a_ranked_process_is_still_tried_after_a_walk_that_ran_out_of_time(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The user's process is listed first; each of the others then costs 30% of the time.
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    for pid in (800, 801, 802, 803):
        process(proc, pid)
    step = (deadline - clock.monotonic()) * 0.3
    real_scandir = os.scandir

    class Listed:
        """The entries in a fixed order, as an iterator that is also a context manager."""

        def __init__(self, entries: list[Any]) -> None:
            self._left = iter(entries)

        def __iter__(self) -> "Listed":
            return self

        def __next__(self) -> Any:
            return next(self._left)

        def __enter__(self) -> "Listed":
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def close(self) -> None:
            return None

    def scandir(path: Any = ".") -> Any:
        if path != proc:
            return real_scandir(path)
        with real_scandir(path) as entries:
            return Listed(sorted(entries, key=lambda entry: entry.name))

    def owner(path: str) -> int:
        if os.path.basename(path) == "700":
            return me
        clock.advance(step)
        return me + 1

    monkeypatch.setattr(ab.os, "scandir", scandir)
    monkeypatch.setattr(ab, "_owner", owner)
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [runtime_bus(me), HIDDEN]
    assert str(raised.value) == ab.ERR_ATSPI_SEARCH_CUT


def test_an_activatable_session_bus_keeps_its_reason_when_the_scan_did_not_finish(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The session bus said its a11y bus starts on first use, which the cut scan does
    # not undo: the call and setup both name a bus that is not running.
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)

    def connector() -> Connector:
        session = FakeAtspiBus([], clock=clock, a11y_owned=False, a11y_activatable=True)
        return Connector({runtime_bus(me): session})

    state = probe({}, clock, connector(), proc, deadline, uid=me)
    assert state == ab.BusState(ab.BUS_ACTIVATABLE, None, "starts on first use")
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, connector(), proc, deadline, uid=me)
    assert str(raised.value) == ab.ERR_ATSPI_NOT_RUNNING


def test_a_session_bus_that_is_not_running_gives_way_to_a_scan_that_did_not_finish(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)

    def connector() -> Connector:
        return Connector({runtime_bus(me): FakeAtspiBus([], clock=clock, a11y_owned=False)})

    state = probe({}, clock, connector(), proc, deadline, uid=me)
    assert state.state == ab.BUS_SEARCH_CUT
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, connector(), proc, deadline, uid=me)
    assert str(raised.value) == ab.ERR_ATSPI_SEARCH_CUT


def test_the_scan_stops_at_the_deadline(
    expired: float, clock: ManualClock, me: int, proc: str
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, connect, proc, expired, uid=me)
    assert connect.asked == [runtime_bus(me)]
    assert str(raised.value) == ab.ERR_ATSPI_SEARCH_CUT


def test_a_deadline_that_passes_between_environments_is_named(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    process(proc, 700, environ(HOME="/home/u"), start=50)
    process(proc, 701, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN), start=60)
    environ_addresses = ab._environ_addresses
    read: list[str] = []

    def slow(proc_dir: str, uid: int, **bounds: Any) -> dict[str, str]:
        # The first environment takes the rest of the search's time.
        read.append(os.path.basename(proc_dir))
        found = environ_addresses(proc_dir, uid, **bounds)
        clock.advance(deadline - clock.monotonic())
        return found

    monkeypatch.setattr(ab, "_environ_addresses", slow)
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, Connector(), proc, deadline, uid=me)
    assert read == ["700"]
    assert str(raised.value) == ab.ERR_ATSPI_SEARCH_CUT


def test_a_finished_scan_that_found_no_bus_says_it_is_not_running(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    process(proc, 700, environ(HOME="/home/u"))
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, Connector(), proc, deadline, uid=me)
    assert str(raised.value) == ab.ERR_ATSPI_NOT_RUNNING


def test_an_environment_past_its_cap_before_a_bus_variable_is_named(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The bus variable sits after the bytes one read keeps, so it was never seen.
    process(proc, 700, environ(PADDING="x" * 64, DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    monkeypatch.setattr(ab, "MAX_ENVIRON_BYTES", 32)
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, Connector(), proc, deadline, uid=me)
    assert str(raised.value) == ab.ERR_ATSPI_SEARCH_CUT


def test_no_environment_content_reaches_a_log_or_an_error(
    deadline: float, clock: ManualClock, me: int, proc: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="kiro_crew")
    process(proc, 700, environ(TOKEN=CANARY, DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    process(proc, 701, environ(AT_SPI_BUS_ADDRESS=A11Y, PASSWORD=CANARY))
    connect = Connector()
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find({}, clock, connect, proc, deadline, uid=me)
    state = probe({}, clock, connect, proc, deadline, uid=me)
    # Both processes were read and their buses refused, each logged by its error's name.
    assert HIDDEN in connect.asked and A11Y in connect.asked
    assert "bus candidate skipped: local.ConnectError" in caplog.text
    for text in (caplog.text, str(raised.value), repr(state)):
        for value in (CANARY, HIDDEN, A11Y, "TOKEN", "PASSWORD"):
            assert value not in text


# ---------------------------------------------------------------------------
# The X root window
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("posix_uid")
def test_the_root_window_property_names_the_a11y_bus(
    deadline: float, clock: ManualClock, proc: str, x_display: Any
) -> None:
    display, _server, conn = x_display
    display.set_property(display.root, ab.ROOT_PROPERTY, "STRING", 8, A11Y.encode("ascii"))
    connect = Connector({A11Y: tree(clock)})
    client = find({}, clock, connect, proc, deadline, uid=None, x_conn=conn)
    assert connect.asked == [A11Y]
    assert_tree(client, deadline)
    a11y = FakeAtspiBus(clock=clock)
    state = probe({}, clock, Connector({A11Y: a11y}), proc, deadline, uid=None, x_conn=conn)
    assert state == ab.BusState(ab.BUS_REACHABLE, None, ab.FROM_ROOT_WINDOW)
    assert a11y.closed


def test_the_root_window_comes_after_the_processes(
    deadline: float, clock: ManualClock, me: int, proc: str, x_display: Any
) -> None:
    display, _server, conn = x_display
    display.set_property(display.root, ab.ROOT_PROPERTY, "STRING", 8, A11Y.encode("ascii"))
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=HIDDEN))
    connect = Connector({A11Y: tree(clock)})
    find({}, clock, connect, proc, deadline, uid=me, x_conn=conn)
    assert connect.asked == [runtime_bus(me), HIDDEN, A11Y]


@pytest.mark.usefixtures("posix_uid")
def test_the_root_window_is_not_read_once_a_bus_answers(
    deadline: float, clock: ManualClock, proc: str, x_display: Any
) -> None:
    display, server, conn = x_display
    display.set_property(display.root, ab.ROOT_PROPERTY, "STRING", 8, b"unix:path=/tmp/root")
    connect = Connector({SESSION: FakeAtspiBus(clock=clock), A11Y: tree(clock)})
    find(ENV, clock, connect, proc, deadline, uid=None, x_conn=conn)
    assert connect.asked == [SESSION, A11Y]
    assert not [r for r in server.requests if r.opcode == xw.OP_GET_PROPERTY]


def test_an_absent_root_property_is_looked_up_never_created(x_display: Any) -> None:
    display, _server, conn = x_display
    assert ab.root_window_address(conn) == ""
    assert ab.ROOT_PROPERTY not in display.atoms


@pytest.mark.parametrize(
    ("type_", "fmt", "value"),
    [
        ("CARDINAL", 32, [1, 2]),
        ("STRING", 16, b"unix:path=/tmp/bus"),
        ("STRING", 8, b"unix:path=/" + b"a" * ab.MAX_ADDRESS_BYTES),
        ("STRING", 8, b"unix:path=/tmp/\x07bus"),
        ("STRING", 8, b""),
    ],
    ids=["wrong-type", "wrong-format", "too-long", "control", "empty"],
)
def test_an_unusable_root_property_names_no_bus(
    x_display: Any, type_: str, fmt: int, value: Any
) -> None:
    display, _server, conn = x_display
    display.set_property(display.root, ab.ROOT_PROPERTY, type_, fmt, value)
    assert ab.root_window_address(conn) == ""


# ---------------------------------------------------------------------------
# A bus the agent's sandbox started is never used
# ---------------------------------------------------------------------------

#: An a11y bus and a session bus a sandboxed process of this user listens on.
SANDBOX_A11Y = "unix:abstract=/tmp/dbus-sandboxed-a11y,guid=89ab"
SANDBOX_SESSION = "unix:abstract=/tmp/dbus-sandboxed-session,guid=cdef"
#: The pid that listens on them, in a user namespace below the gateway's.
SANDBOXED_PID = 4100


@pytest.fixture
def namespaces(monkeypatch: pytest.MonkeyPatch) -> dict[int, Any]:
    """Each listener pid's namespace relation; a pid not listed is in this namespace."""
    relations: dict[int, Any] = {SANDBOXED_PID: platform_compat.UserNamespaceRelation.DESCENDANT}
    desktop_peer_fake.plant(
        monkeypatch, lambda pid: relations.get(pid, platform_compat.UserNamespaceRelation.SAME)
    )
    return relations


def sandboxed(clock: ManualClock, uid: int, **kwargs: Any) -> FakeAtspiBus:
    return FakeAtspiBus(clock=clock, peer=(SANDBOXED_PID, uid), **kwargs)


@pytest.mark.usefixtures("namespaces")
def test_an_a11y_bus_a_process_names_is_skipped_when_the_sandbox_started_it(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    process(proc, 700, environ(AT_SPI_BUS_ADDRESS=SANDBOX_A11Y), start=100)
    process(proc, 701, environ(AT_SPI_BUS_ADDRESS=A11Y), start=200)
    refused = sandboxed(clock, me)
    connect = Connector({SANDBOX_A11Y: refused, A11Y: tree(clock)})
    client = find({}, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [runtime_bus(me), SANDBOX_A11Y, A11Y]
    assert_tree(client, deadline)
    assert refused.closed and refused.calls == []
    state = probe({}, clock, connect, proc, deadline, uid=me)
    assert state == ab.BusState(ab.BUS_REACHABLE, None, ab.FROM_PROCESS)
    assert connect.asked[-2:] == [SANDBOX_A11Y, A11Y]


@pytest.mark.usefixtures("namespaces")
def test_a_session_bus_a_process_names_is_skipped_when_the_sandbox_started_it(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=SANDBOX_SESSION))
    refused = sandboxed(clock, me)
    connect = Connector({SANDBOX_SESSION: refused, A11Y: tree(clock)})
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    # Never asked for an address, so the a11y bus it would name is never dialled.
    assert connect.asked == [runtime_bus(me), SANDBOX_SESSION]
    assert refused.closed and refused.calls == []
    state = probe({}, clock, connect, proc, deadline, uid=me)
    assert state == ab.BusState(ab.BUS_REFUSED, None, desktop_peer.REFUSED_SANDBOXED)
    assert refused.calls == []


@pytest.mark.usefixtures("namespaces")
def test_the_a11y_bus_a_session_bus_names_is_checked_too(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    # The session bus is this desktop's, but the a11y bus its org.a11y.Bus owner
    # names was started in the sandbox: another process named it.
    session = FakeAtspiBus(clock=clock, a11y_address=SANDBOX_A11Y)
    refused = sandboxed(clock, me)
    connect = Connector({SESSION: session, SANDBOX_A11Y: refused})
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find(ENV, clock, connect, proc, deadline, uid=me)
    assert connect.asked == [SESSION, SANDBOX_A11Y, runtime_bus(me)]
    assert refused.closed and refused.calls == []
    # The call and setup name the same reason: the bus was refused, not missing.
    assert raised.value.refused == desktop_peer.REFUSED_SANDBOXED
    assert str(raised.value) == ab.ERR_ATSPI_REFUSED.format(why=desktop_peer.REFUSED_SANDBOXED)
    session = FakeAtspiBus(clock=clock, a11y_address=SANDBOX_A11Y)
    refused = sandboxed(clock, me)
    connect = Connector({SESSION: session, SANDBOX_A11Y: refused})
    state = probe(ENV, clock, connect, proc, deadline, uid=me)
    assert state == ab.BusState(ab.BUS_REFUSED, None, desktop_peer.REFUSED_SANDBOXED)
    assert [c[3] for c in session.calls] == ["NameHasOwner", "GetAddress"]
    assert refused.closed and refused.calls == []


@pytest.mark.usefixtures("namespaces")
def test_the_first_candidate_that_answered_says_why_no_bus_is_used(
    deadline: float, clock: ManualClock, me: int, proc: str
) -> None:
    # This session's own bus answers first with no a11y bus; the sandbox's comes later.
    process(proc, 700, environ(DBUS_SESSION_BUS_ADDRESS=SANDBOX_SESSION))

    def connector() -> Connector:
        unowned = FakeAtspiBus(clock=clock, a11y_owned=False)
        return Connector({SESSION: unowned, SANDBOX_SESSION: sandboxed(clock, me)})

    connect = connector()
    with pytest.raises(ab.AtspiUnavailable) as raised:
        find(ENV, clock, connect, proc, deadline, uid=me)
    # The runtime path between them is this uid's, and the same as SESSION for 1000.
    assert (connect.asked[0], connect.asked[-1]) == (SESSION, SANDBOX_SESSION)
    assert raised.value.refused == ""
    assert str(raised.value) == ab.ERR_ATSPI_NOT_RUNNING
    connect = connector()
    assert probe(ENV, clock, connect, proc, deadline, uid=me) == ab.BusState(
        ab.BUS_NOT_RUNNING, None, "not running"
    )
    assert connect.buses[SANDBOX_SESSION].calls == []


@pytest.mark.usefixtures("namespaces")
def test_the_root_windows_bus_is_skipped_when_the_sandbox_started_it(
    deadline: float, clock: ManualClock, me: int, proc: str, x_display: Any
) -> None:
    display, _server, conn = x_display
    raw = SANDBOX_A11Y.encode("ascii")
    display.set_property(display.root, ab.ROOT_PROPERTY, "STRING", 8, raw)
    refused = sandboxed(clock, me)
    connect = Connector({SANDBOX_A11Y: refused})
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me, x_conn=conn)
    assert refused.closed and refused.calls == []
    state = probe({}, clock, connect, proc, deadline, uid=me, x_conn=conn)
    assert state == ab.BusState(ab.BUS_REFUSED, None, desktop_peer.REFUSED_SANDBOXED)


@pytest.mark.parametrize("relation", [None, "unread"], ids=["unreadable", "no-credentials"])
def test_a_bus_whose_origin_cannot_be_read_is_skipped(
    deadline: float,
    clock: ManualClock,
    me: int,
    proc: str,
    namespaces: dict[int, Any],
    relation: Any,
) -> None:
    process(proc, 700, environ(AT_SPI_BUS_ADDRESS=SANDBOX_A11Y))
    if relation is None:
        namespaces[SANDBOXED_PID] = None
        unknown = sandboxed(clock, me)
    else:
        unknown = FakeAtspiBus(clock=clock, peer=None)
    connect = Connector({SANDBOX_A11Y: unknown})
    with pytest.raises(ab.AtspiUnavailable):
        find({}, clock, connect, proc, deadline, uid=me)
    assert unknown.closed and unknown.calls == []


@pytest.mark.parametrize(
    "relation",
    [
        platform_compat.UserNamespaceRelation.SAME,
        platform_compat.UserNamespaceRelation.OUTSIDE,
        platform_compat.UserNamespaceRelation.SAME_MAP,
    ],
)
def test_a_bus_in_this_namespace_or_outside_it_is_used(
    deadline: float,
    clock: ManualClock,
    me: int,
    proc: str,
    namespaces: dict[int, Any],
    relation: Any,
) -> None:
    process(proc, 700, environ(AT_SPI_BUS_ADDRESS=A11Y))
    namespaces[701] = relation
    bus = tree(clock)
    bus.peer = (701, me)
    client = find({}, clock, Connector({A11Y: bus}), proc, deadline, uid=me)
    assert_tree(client, deadline)


def test_another_users_bus_is_used_with_no_namespace_read(
    deadline: float, clock: ManualClock, me: int, proc: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unread(pid: int) -> None:
        pytest.fail("another user's listener had its namespace read")

    desktop_peer_fake.plant(monkeypatch, unread)
    process(proc, 700, environ(AT_SPI_BUS_ADDRESS=A11Y))
    bus = tree(clock)
    bus.peer = (1, me + 1)
    client = find({}, clock, Connector({A11Y: bus}), proc, deadline, uid=me)
    assert_tree(client, deadline)
