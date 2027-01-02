"""Finding the AT-SPI bus, its state for setup, and an app's own bridge switch.

AT-SPI is a D-Bus protocol on its own bus, the a11y bus. This module finds that bus
and connects to it (:func:`open_client`), and tells setup whether it answers
(:func:`bus_state`). ``AT_SPI_BUS_ADDRESS`` in the environment is used as it is.
Otherwise the address comes from the first of these candidates that answers:

1. a session bus from the environment (``dbus_client.session_bus_addresses``:
   ``DBUS_SESSION_BUS_ADDRESS``, ``$XDG_RUNTIME_DIR/bus``, ``/run/user/<uid>/bus``),
   asked ``org.a11y.Bus.GetAddress``;
2. the exec-time environment of this user's own processes, for a gateway started
   over ssh or as a service with none of those (:func:`_proc_candidates`). Only
   ``AT_SPI_BUS_ADDRESS``, which names the a11y bus itself, and
   ``DBUS_SESSION_BUS_ADDRESS`` are taken from it. ``at-spi-bus-launcher`` is asked
   first, then the session leaders, then the rest, each oldest first, so the
   desktop's own processes are asked before any process started after them;
3. the X root window's ``AT_SPI_BUS`` property, which ``at-spi-bus-launcher``
   publishes on an X11 desktop and which names the a11y bus itself. It is read only
   through the X connection the caller already holds for its own call, so asking
   the bus never connects to an X server.

A candidate that does not connect, or a session bus where ``org.a11y.Bus`` has no
owner, gives way to the next one. So does a bus the agent's sandbox started
(``desktop_peer.socket_refusal``, which ``dbus_client.connect`` asks before the
connection's first byte): the a11y bus is checked whatever named it, since a
process's environment, the root window and the owner of ``org.a11y.Bus`` on a
session bus are all other processes, and a session bus is checked too when a
process's environment named it. :func:`open_client` and :func:`bus_state` walk the
candidates the same way, so setup reports the bus a call would use: a session bus
whose ``org.a11y.Bus`` has an owner is reachable only once the a11y bus it names
connects and is not refused. A refused socket gets no byte, and its reason is logged
at debug level. The first candidate that answered decides what a failure says: when
it was refused, the error and the status name why (:data:`ERR_ATSPI_REFUSED`,
:data:`BUS_REFUSED`), and when it was a session bus with no running a11y bus, they
say that. When nothing said more than that and the process search stopped at a
bound, both name the cut search instead (:data:`ERR_ATSPI_SEARCH_CUT`,
:data:`BUS_SEARCH_CUT`). ``GetAddress`` is sent only to an owned name, so asking never starts the
bus launcher, and every session connection is closed before a function here
returns. Every address found is handed to ``dbus_client.connect`` as an argument:
nothing here writes ``os.environ``, and no address or other environment content is
logged, kept or put in an error.

Every read is bounded. The /proc scan ranks at most ``linux_session.MAX_PROC_SCAN``
processes of this uid, stops at half of the caller's time, and reads one process's
environment up to :data:`MAX_ENVIRON_BYTES`. That read waits on the process's memory
lock, which a busy process can hold, so it runs on a thread of its own: a caller waits for it at most
:data:`ENVIRON_READ_SECS`, and while :data:`MAX_ENVIRON_READS` reads still run no
other environment is read. A process is read only while its /proc entry belongs to
this uid, checked again once its environment is read, so a pid another user's
process took over in between is dropped. Its start time and session come from
``platform_compat.read_proc_stat``, its program from ``launch_linux.exe_name``. The
root property is read up to :data:`MAX_ADDRESS_BYTES` through requests the X
connection bounds by its own deadline. When a bound stops the search (the entry cap,
the deadline, an environment read that did not finish or could not start, or a file
past its cap before a bus variable was found) and no bus was found, the error and
setup's state say the search did not finish instead of calling the bus not running.

An app's process can publish no tree because its own environment switches its
bridge off. :func:`bridge_switched_off` reads that one process's environment through
the same bounded reader, for ``NO_AT_BRIDGE`` alone, so the driver's no-tree reason
can name the switch.
"""

from __future__ import annotations

import functools
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import dbus_client, platform_compat
from kiro_crew.bounded_read import bounded_read
from kiro_crew.computer_use import desktop_peer, launch_linux
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.atspi_tree import AtspiClient
from kiro_crew.computer_use.types import ComputerUseError
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    BUS_PATH,
    DBusConnection,
    DBusError,
    DBusRemoteError,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.x11_wire import X11Connection

logger = logging.getLogger(__name__)

ATSPI_BUS_NAME = "org.a11y.Bus"
ATSPI_BUS_PATH = "/org/a11y/bus"
ATSPI_BUS_IFACE = "org.a11y.Bus"
ATSPI_STATUS_IFACE = "org.a11y.Status"

#: The variable that names the a11y bus itself.
ENV_ATSPI = "AT_SPI_BUS_ADDRESS"
#: The variable that names the session bus, where ``org.a11y.Bus`` answers.
ENV_SESSION = "DBUS_SESSION_BUS_ADDRESS"
#: The X root window property ``at-spi-bus-launcher`` names the a11y bus in.
ROOT_PROPERTY = "AT_SPI_BUS"
#: The program file of the AT-SPI bus launcher, asked first in the /proc scan.
LAUNCHER_PROGRAM = "at-spi-bus-launcher"

#: Bytes of one process's environment read. A variable the cap cuts is not taken.
MAX_ENVIRON_BYTES = 128 * 1024
#: Seconds a caller waits for one process's environment. Reading it waits on that
#: process's memory lock, which a busy process can hold, so the read runs on a thread
#: of its own and a caller takes the environment as unreadable past this.
ENVIRON_READ_SECS = 0.5
#: Environment reads running at once, at most. A read held by a busy process keeps
#: its thread until that process lets the lock go, so while this many still run no
#: other environment is read.
MAX_ENVIRON_READS = 4
#: The longest bus address taken from an environment or the root window. A real one
#: is a socket path or an abstract name and a GUID, well under this.
MAX_ADDRESS_BYTES = 1024

#: The environment keys a process's environment is read for; every other is skipped.
_ENVIRON_KEYS: Mapping[bytes, str] = {
    ENV_ATSPI.encode("ascii"): ENV_ATSPI,
    ENV_SESSION.encode("ascii"): ENV_SESSION,
}
#: The variable that switches an app's accessibility bridge off: the bridge GTK 3 and
#: other ATK toolkits load stays unloaded when it reads as 1. GTK 4 does not read it.
ENV_NO_BRIDGE = "NO_AT_BRIDGE"
#: The one key an app's environment is read for when its window publishes no tree.
_BRIDGE_KEYS: Mapping[bytes, str] = {ENV_NO_BRIDGE.encode("ascii"): ENV_NO_BRIDGE}
#: What C's ``isspace`` skips before ``atoi`` reads a number.
_C_SPACE = b" \t\n\v\f\r"
_DIGITS = b"0123456789"
#: The /proc scan's ranks, asked in this order.
_RANK_LAUNCHER = 0
_RANK_LEADER = 1
_RANK_OTHER = 2

#: Where the bus was found, as :class:`BusState` reports a bus reached by its address.
FROM_PROCESS = "named by a process of this user"
FROM_ROOT_WINDOW = "named by the X root window"

ERR_ATSPI_NOT_RUNNING = (
    "the accessibility (AT-SPI) bus is not running in this session, so no app's controls "
    "can be read. Log in to a desktop session that starts it, or start at-spi-bus-launcher"
)
#: The first bus that answered was refused by ``desktop_peer``; ``{why}`` is its phrase.
ERR_ATSPI_REFUSED = (
    "the accessibility (AT-SPI) bus that was found was not used because {why}, so no "
    "app's controls can be read. Kiro Crew reads controls only over a bus your desktop "
    "session started, outside the agent's sandbox. Start Kiro Crew from inside your "
    "desktop session, outside any container"
)


#: No bus was found, and the search of this user's processes stopped at a bound first.
ERR_ATSPI_SEARCH_CUT = (
    "no accessibility (AT-SPI) bus was found, but the search of this user's processes for "
    "one did not finish: there were too many, or they were too slow to read. Try again "
    "when the computer is less busy, or start Kiro Crew from inside your desktop session"
)
#: :class:`BusState` detail for the same.
SEARCH_CUT_DETAIL = "not found, and the search of this user's processes did not finish"


class AtspiUnavailable(ComputerUseError):
    """The a11y bus is not running, or not reachable, in this session.

    *refused* is ``desktop_peer``'s reason when the first bus that answered was
    refused, and the error then says so instead of calling the bus not running.
    *search_cut* says the search stopped at a bound before every process of this
    user was read, so the bus may be one it never reached.
    """

    def __init__(self, refused: str = "", *, search_cut: bool = False) -> None:
        if refused:
            text = ERR_ATSPI_REFUSED.format(why=refused)
        else:
            text = ERR_ATSPI_SEARCH_CUT if search_cut else ERR_ATSPI_NOT_RUNNING
        super().__init__(text)
        self.refused = refused


@dataclass(frozen=True)
class BusState:
    """The a11y bus as setup reports it. ``detail`` is a short phrase, never a reply body."""

    state: str
    enabled: bool | None
    detail: str


BUS_REACHABLE = "reachable"
BUS_NOT_RUNNING = "not_running"
BUS_ACTIVATABLE = "activatable"
BUS_NO_SESSION = "no_session_bus"
#: The first bus that answered was refused by ``desktop_peer``; ``detail`` is its reason.
BUS_REFUSED = "refused"
#: No bus was found, none said why, and the process search stopped at a bound first.
BUS_SEARCH_CUT = "search_cut"
#: A session bus with no ``org.a11y.Bus`` owner, or none that gives an address.
_NOT_RUNNING = BusState(BUS_NOT_RUNNING, None, "not running")
#: A session bus whose ``org.a11y.Bus`` owner names an a11y bus that does not answer.
_A11Y_SILENT = BusState(BUS_NOT_RUNNING, None, "the a11y bus it names does not answer")

Connect = Callable[..., DBusConnection]


@dataclass(frozen=True)
class _Candidate:
    """One address to try. ``a11y`` when it names the a11y bus itself, else a session bus.

    ``named`` when another process named it (its environment, the X root window), so
    the listener there is checked before the bus is used.
    """

    address: str
    a11y: bool
    source: str = ""
    named: bool = False


# ---------------------------------------------------------------------------
# The candidates
# ---------------------------------------------------------------------------


def _address(raw: bytes) -> str:
    """*raw* as a bus address, or ``""`` when it cannot be one: empty, long or not text."""
    if not raw or len(raw) > MAX_ADDRESS_BYTES or not raw.isascii():
        return ""
    text = raw.decode("ascii")
    return text if text.isprintable() else ""


def _owner(path: str) -> int | None:
    """The uid that owns the /proc entry at *path*, or None when it cannot be read."""
    try:
        return os.stat(path, follow_symlinks=False).st_uid
    except OSError:
        return None


def _ranked_pids(
    *,
    proc_root: str,
    uid: int,
    deadline: float,
    clock: Callable[[], float],
    walk: _Walk | None = None,
) -> list[int]:
    """This user's pids in the order the scan asks them: launcher, leaders, the rest.

    Each rank is oldest first. A process whose ``stat`` cannot be read is left out.
    Only this user's entries count against the cap. A scan that passes it or reaches
    *deadline* keeps what it ranked so far and marks *walk* cut: every address it
    yields must still connect and answer.
    """
    # Imported here: linux_session imports this module for its bus probe.
    from kiro_crew.computer_use.linux_session import MAX_PROC_SCAN

    ranked: list[tuple[int, float, int]] = []
    try:
        entries = os.scandir(proc_root)
    except OSError:
        return []
    scanned = 0
    with entries:
        for entry in entries:
            if not (entry.name.isascii() and entry.name.isdecimal()):
                continue
            stopped = clock() >= deadline
            if not stopped:
                if _owner(entry.path) != uid:
                    continue
                scanned += 1
                stopped = scanned > MAX_PROC_SCAN
            if stopped:
                logger.debug("the /proc scan for a bus address stopped at its bound")
                if walk is not None:
                    walk.cut = True
                break
            pid = int(entry.name)
            stat = platform_compat.read_proc_stat(pid, proc_root=Path(proc_root))
            if stat is None:
                continue
            if launch_linux.exe_name(pid, proc_root=proc_root) == LAUNCHER_PROGRAM:
                rank = _RANK_LAUNCHER
            elif stat.session == pid:
                rank = _RANK_LEADER
            else:
                rank = _RANK_OTHER
            started = math.inf if stat.start_ticks is None else float(stat.start_ticks)
            ranked.append((rank, started, pid))
    return [pid for _rank, _started, pid in sorted(ranked)]


@dataclass
class _Read:
    """One read of one environment file, shared by every caller asking for it meanwhile."""

    done: threading.Event = field(default_factory=threading.Event)
    data: bytes | None = None


_reads_lock = threading.Lock()
#: The environment reads still running, by file.
_reads: dict[str, _Read] = {}


def _run_read(path: str, read: _Read) -> None:
    try:
        with open(path, "rb") as handle:
            read.data = bounded_read(handle, MAX_ENVIRON_BYTES + 1)
    except OSError:
        pass
    finally:
        with _reads_lock:
            _reads.pop(path, None)
        read.done.set()


def _read_environ(path: str, *, deadline: float, clock: Callable[[], float]) -> bytes | None:
    """The environment file at *path*, up to one byte past the cap, or ``None``.

    The read runs on a thread of its own, and a caller asking for a file whose read
    is still running waits on that read. ``None`` when the file cannot be read, when
    the read has not finished within :data:`ENVIRON_READ_SECS` or by *deadline*, and
    while :data:`MAX_ENVIRON_READS` reads are running.
    """
    if clock() >= deadline:
        return None
    with _reads_lock:
        read = _reads.get(path)
        started = read is None
        if read is None:
            if len(_reads) >= MAX_ENVIRON_READS:
                logger.debug("no environment is read while %d reads still run", len(_reads))
                return None
            read = _reads[path] = _Read()
    if started:
        try:
            threading.Thread(
                target=_run_read, args=(path, read), name="kc-proc-environ", daemon=True
            ).start()
        except RuntimeError:
            with _reads_lock:
                _reads.pop(path, None)
            read.done.set()
    if not read.done.wait(max(0.0, min(ENVIRON_READ_SECS, deadline - clock()))):
        logger.debug("a process's environment was not read in time")
        return None
    return read.data


def _read_pending(path: str) -> bool:
    """Whether the read of *path* is still running, or no read could start for others."""
    with _reads_lock:
        return path in _reads or len(_reads) >= MAX_ENVIRON_READS


def _environ_entries(
    proc_dir: str,
    uid: int,
    keys: Mapping[bytes, str],
    *,
    deadline: float,
    clock: Callable[[], float],
    walk: _Walk | None = None,
) -> dict[str, bytes]:
    """The *keys* in the exec-time environment at *proc_dir*, by name, as raw values.

    Every other variable is skipped unread, and the first entry of a key decides, as
    ``getenv`` reads it. ``{}`` when the environment cannot be read in time
    (:func:`_read_environ`), or when the entry belongs to another uid once it is read.
    *walk* is marked cut when a bound left keys unread: the read did not finish in
    time or could not start, or the file is past :data:`MAX_ENVIRON_BYTES` and a
    key was not found before it.
    """
    path = os.path.join(proc_dir, "environ")
    data = _read_environ(path, deadline=deadline, clock=clock)
    if data is None and walk is not None and (clock() >= deadline or _read_pending(path)):
        walk.cut = True
    if data is None or _owner(proc_dir) != uid:
        return {}
    items = data[:MAX_ENVIRON_BYTES].split(b"\0")
    if len(data) > MAX_ENVIRON_BYTES:
        items.pop()
    found: dict[str, bytes] = {}
    for item in items:
        key, sep, value = item.partition(b"=")
        name = keys.get(key)
        if sep and name is not None and name not in found:
            found[name] = value
    if walk is not None and len(data) > MAX_ENVIRON_BYTES and len(found) < len(keys):
        walk.cut = True
    return found


def _environ_addresses(
    proc_dir: str,
    uid: int,
    *,
    deadline: float,
    clock: Callable[[], float],
    walk: _Walk | None = None,
) -> dict[str, str]:
    """The two bus variables in the exec-time environment at *proc_dir*, by name.

    Only :data:`_ENVIRON_KEYS` are kept, each only when its value can be an address.
    """
    found = _environ_entries(
        proc_dir, uid, _ENVIRON_KEYS, deadline=deadline, clock=clock, walk=walk
    )
    addresses = {name: _address(value) for name, value in found.items()}
    return {name: address for name, address in addresses.items() if address}


def _proc_candidates(
    *,
    proc_root: str,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
    walk: _Walk | None = None,
) -> Iterator[_Candidate]:
    """The bus addresses in the environment of this user's processes, in the scan's order.

    A process's ``AT_SPI_BUS_ADDRESS`` comes before its ``DBUS_SESSION_BUS_ADDRESS``.
    With no *uid* (no POSIX ids here) nothing is read: no process is provably this
    user's. Each environment is read only when the candidates before it failed. The
    walk that ranks them gets half of the time left, so those it ranked are still
    tried. A bound that stops the search early marks *walk* cut.
    """
    from kiro_crew.computer_use.linux_session import candidate_deadline

    if uid is None:
        return
    until = candidate_deadline(deadline, clock)
    pids = _ranked_pids(proc_root=proc_root, uid=uid, deadline=until, clock=clock, walk=walk)
    for pid in pids:
        if clock() >= deadline:
            if walk is not None:
                walk.cut = True
            return
        found = _environ_addresses(
            os.path.join(proc_root, str(pid)), uid, deadline=deadline, clock=clock, walk=walk
        )
        if found.get(ENV_ATSPI):
            yield _Candidate(found[ENV_ATSPI], a11y=True, source=FROM_PROCESS, named=True)
        if found.get(ENV_SESSION):
            yield _Candidate(found[ENV_SESSION], a11y=False, named=True)


def root_window_address(conn: X11Connection) -> str:
    """The a11y bus address the X root window's ``AT_SPI_BUS`` property names, or ``""``.

    The atom is looked up, never created. A property of another type or format, one
    longer than :data:`MAX_ADDRESS_BYTES`, and an X error all name no bus.
    """
    try:
        atom = conn.intern_atom(ROOT_PROPERTY)
        if not atom:
            return ""
        reply = conn.get_property(
            conn.root, atom, type_=xw.ATOM_STRING, long_length=MAX_ADDRESS_BYTES // 4
        )
    except xw.X11Error as exc:
        logger.debug("the root window's bus property is unreadable (%s)", type(exc).__name__)
        return ""
    if reply is None or reply.type != xw.ATOM_STRING or reply.format != 8 or reply.bytes_after:
        return ""
    return _address(reply.value)


def _candidates(
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
    proc_root: str,
    x_conn: X11Connection | None,
    walk: _Walk | None = None,
) -> Iterator[_Candidate]:
    """Every candidate in order, each produced only when the ones before it failed."""
    seen: set[tuple[str, bool]] = set()

    def found() -> Iterator[_Candidate]:
        for address in dbus_client.session_bus_addresses(env, uid=uid):
            yield _Candidate(address, a11y=False)
        yield from _proc_candidates(
            proc_root=proc_root, uid=uid, deadline=deadline, clock=clock, walk=walk
        )
        if x_conn is not None:
            address = root_window_address(x_conn)
            if address:
                yield _Candidate(address, a11y=True, source=FROM_ROOT_WINDOW, named=True)

    for candidate in found():
        key = (candidate.address, candidate.a11y)
        if key not in seen:
            seen.add(key)
            yield candidate


# ---------------------------------------------------------------------------
# Asking the buses
# ---------------------------------------------------------------------------


class _Walk:
    """What the first candidate that answered said, so a call's error and setup's
    status name the same reason. A refused listener answered: a call fails with it.
    ``cut`` is set when a bound stopped the process search before it read them all."""

    def __init__(self) -> None:
        self.first: BusState | None = None
        self.cut = False

    def says(self, state: BusState) -> None:
        if self.first is None:
            self.first = state

    def refused(self) -> str:
        """``desktop_peer``'s reason when the first answer was a refusal, else ``""``."""
        if self.first is not None and self.first.state == BUS_REFUSED:
            return self.first.detail
        return ""

    def search_cut(self) -> bool:
        """Whether the cut search is the reason: no answer, or only "not running", came
        first. A refused listener or a bus that starts on first use says more."""
        return self.cut and (self.first is None or self.first.state == BUS_NOT_RUNNING)


def _connected(
    address: str,
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
    connect: Connect,
    walk: _Walk,
    checked: bool = False,
) -> DBusConnection | None:
    """A connection to *address*, or ``None`` when it does not connect.

    With *checked*, ``dbus_client.connect`` asks ``desktop_peer`` about the listener
    before the first byte, and a refused one is ``None`` too, its reason told to
    *walk*.
    """
    refusal = functools.partial(desktop_peer.socket_refusal, uid=uid) if checked else None
    try:
        return connect(address, uid=uid, deadline=deadline, clock=clock, refusal=refusal)
    except dbus_client.DBusPeerRefused as exc:
        logger.debug("bus candidate skipped: %s", exc.reason)
        walk.says(BusState(BUS_REFUSED, None, exc.reason))
        return None
    except DBusError as exc:
        logger.debug("bus candidate skipped: %s", exc.name)
        return None


def _name_has_owner(session: DBusConnection, name: str, *, deadline: float) -> bool:
    reply = session.call(
        BUS_NAME, BUS_PATH, BUS_INTERFACE, "NameHasOwner", "s", (name,), deadline=deadline
    )
    return len(reply) == 1 and reply[0] is True


def _owner_address(session: DBusConnection, *, deadline: float) -> str:
    """``GetAddress`` on ``org.a11y.Bus``, known to have an owner, or ``""`` with no answer."""
    try:
        reply = session.call(
            ATSPI_BUS_NAME, ATSPI_BUS_PATH, ATSPI_BUS_IFACE, "GetAddress", deadline=deadline
        )
    except DBusRemoteError:
        return ""
    return reply[0] if len(reply) == 1 and isinstance(reply[0], str) else ""


def _is_enabled(session: DBusConnection, *, deadline: float) -> bool | None:
    try:
        value = session.get_property(
            ATSPI_BUS_NAME, ATSPI_BUS_PATH, ATSPI_STATUS_IFACE, "IsEnabled", deadline=deadline
        )
    except DBusError:
        return None
    return value if isinstance(value, bool) else None


def open_client(
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    connect: Connect = dbus_client.connect,
    proc_root: str = "/proc",
    x_conn: X11Connection | None = None,
) -> AtspiClient:
    """Find the a11y bus and connect to it. Raises :class:`AtspiUnavailable`.

    ``AT_SPI_BUS_ADDRESS`` in *env* is used as it is. Otherwise the first candidate
    that gives a connection wins, and when none does the error names what the first
    candidate that answered said, as :func:`bus_state` reads it: a refusal, a bus
    that is not running, or, when the process search stopped at a bound and nothing
    said more, the cut search. A session bus that connected and then times out or
    drops on ``NameHasOwner``, ``ListActivatableNames`` or ``GetAddress`` propagates.
    *x_conn* is the caller's own X connection, which the root window is read through;
    ``None`` skips it.
    """
    explicit = env.get(ENV_ATSPI, "")
    if explicit:
        try:
            conn = connect(explicit, uid=uid, deadline=deadline, clock=clock)
        except (dbus_client.DBusAddressError, dbus_client.DBusConnectError):
            raise AtspiUnavailable() from None
        return AtspiClient(conn, clock=clock)
    walk = _Walk()
    for candidate in _candidates(
        env,
        uid=uid,
        deadline=deadline,
        clock=clock,
        proc_root=proc_root,
        x_conn=x_conn,
        walk=walk,
    ):
        address = candidate.address
        if not candidate.a11y:
            session = _connected(
                address,
                uid=uid,
                deadline=deadline,
                clock=clock,
                connect=connect,
                walk=walk,
                checked=candidate.named,
            )
            if session is None:
                continue
            try:
                if not _name_has_owner(session, ATSPI_BUS_NAME, deadline=deadline):
                    if walk.first is None:
                        walk.says(_unowned_state(session, deadline=deadline))
                    continue
                address = _owner_address(session, deadline=deadline)
            finally:
                session.close()
            if not address:
                walk.says(_NOT_RUNNING)
                continue
        a11y = _connected(
            address,
            uid=uid,
            deadline=deadline,
            clock=clock,
            connect=connect,
            walk=walk,
            checked=True,
        )
        if a11y is not None:
            return AtspiClient(a11y, clock=clock)
        if not candidate.a11y:
            walk.says(_A11Y_SILENT)
    raise AtspiUnavailable(walk.refused(), search_cut=walk.search_cut())


def bus_state(
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    connect: Connect = dbus_client.connect,
    proc_root: str = "/proc",
    x_conn: X11Connection | None = None,
) -> BusState:
    """The a11y bus's state for setup. Never raises a D-Bus error, and never starts the
    bus launcher.

    With ``AT_SPI_BUS_ADDRESS`` set, the bus is reachable when a connection there
    authenticates. Otherwise the candidates are walked as :func:`open_client` walks
    them: a session bus where ``org.a11y.Bus`` has an owner is reachable once the
    a11y bus its ``GetAddress`` names connects and ``desktop_peer`` does not refuse it
    (``IsEnabled`` is read, never written), and so is an address that names the a11y
    bus itself and connects. When none is, the first candidate that answered says
    why, as it decides :func:`open_client`'s error: a refused listener
    (:data:`BUS_REFUSED`), a session bus whose owner names an a11y bus that does not
    answer, or a session bus with no owner, where an activatable name starts on first
    use and anything else is not running. A session bus that stops answering ends the
    walk as not running. When none is reachable, the process search stopped at a
    bound, and the first answer said no more than "not running", the state is
    :data:`BUS_SEARCH_CUT`: the bus may be one the search never reached.
    """
    explicit = env.get(ENV_ATSPI, "")
    if explicit:
        try:
            connect(explicit, uid=uid, deadline=deadline, clock=clock).close()
        except DBusError:
            return BusState(BUS_NOT_RUNNING, None, "AT_SPI_BUS_ADDRESS does not answer")
        return BusState(BUS_REACHABLE, None, "AT_SPI_BUS_ADDRESS")
    walk = _Walk()
    for candidate in _candidates(
        env,
        uid=uid,
        deadline=deadline,
        clock=clock,
        proc_root=proc_root,
        x_conn=x_conn,
        walk=walk,
    ):
        conn = _connected(
            candidate.address,
            uid=uid,
            deadline=deadline,
            clock=clock,
            connect=connect,
            walk=walk,
            checked=candidate.a11y or candidate.named,
        )
        if conn is None:
            continue
        try:
            if candidate.a11y:
                return BusState(BUS_REACHABLE, None, candidate.source)
            if not _name_has_owner(conn, ATSPI_BUS_NAME, deadline=deadline):
                if walk.first is None:
                    walk.says(_unowned_state(conn, deadline=deadline))
                continue
            address = _owner_address(conn, deadline=deadline)
            a11y = (
                _connected(
                    address,
                    uid=uid,
                    deadline=deadline,
                    clock=clock,
                    connect=connect,
                    walk=walk,
                    checked=True,
                )
                if address
                else None
            )
            if a11y is not None:
                a11y.close()
                return BusState(BUS_REACHABLE, _is_enabled(conn, deadline=deadline), "running")
            walk.says(_A11Y_SILENT)
        except DBusError as exc:
            return BusState(BUS_NOT_RUNNING, None, f"the session bus did not answer ({exc.name})")
        finally:
            conn.close()
    if walk.search_cut():
        return BusState(BUS_SEARCH_CUT, None, SEARCH_CUT_DETAIL)
    return walk.first or BusState(BUS_NO_SESSION, None, "no session bus")


def _unowned_state(session: DBusConnection, *, deadline: float) -> BusState:
    """What a session bus with no ``org.a11y.Bus`` owner says: activatable, or not running."""
    reply = session.call(
        BUS_NAME, BUS_PATH, BUS_INTERFACE, "ListActivatableNames", deadline=deadline
    )
    names = reply[0] if len(reply) == 1 and isinstance(reply[0], list) else []
    if ATSPI_BUS_NAME in names:
        return BusState(BUS_ACTIVATABLE, None, "starts on first use")
    return BusState(BUS_NOT_RUNNING, None, "not running")


# ---------------------------------------------------------------------------
# An app's own bridge switch
# ---------------------------------------------------------------------------


def _reads_as_one(value: bytes) -> bool:
    """Whether C's ``atoi`` reads *value* as 1: blanks, an optional ``+``, then digits."""
    text = value.lstrip(_C_SPACE)
    if text[:1] == b"+":
        text = text[1:]
    digits = text[: len(text) - len(text.lstrip(_DIGITS))]
    return digits.lstrip(b"0") == b"1"


def bridge_switched_off(
    pid: int,
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    proc_root: str = "/proc",
) -> bool:
    """Whether process *pid* was started with ``NO_AT_BRIDGE`` reading as 1.

    The bridge reads the variable with ``atoi``, so ``0`` or an empty value leaves
    it on, and only a value that reads as 1 counts. The entry is read only while it
    belongs to *uid*, checked before the read and again after it, and only that one
    variable is kept; nothing from the environment is logged or returned. False
    with no *uid* (no process is provably this user's), past *deadline*, and when
    the environment cannot be read.
    """
    if uid is None or clock() >= deadline:
        return False
    proc_dir = os.path.join(proc_root, str(pid))
    if _owner(proc_dir) != uid:
        return False
    entries = _environ_entries(proc_dir, uid, _BRIDGE_KEYS, deadline=deadline, clock=clock)
    value = entries.get(ENV_NO_BRIDGE)
    return value is not None and _reads_as_one(value)


__all__ = [
    "ATSPI_BUS_IFACE",
    "ATSPI_BUS_NAME",
    "ATSPI_BUS_PATH",
    "ATSPI_STATUS_IFACE",
    "BUS_ACTIVATABLE",
    "BUS_NOT_RUNNING",
    "BUS_NO_SESSION",
    "BUS_REACHABLE",
    "BUS_REFUSED",
    "BUS_SEARCH_CUT",
    "ENV_ATSPI",
    "ENV_NO_BRIDGE",
    "ENV_SESSION",
    "ERR_ATSPI_NOT_RUNNING",
    "ERR_ATSPI_REFUSED",
    "ERR_ATSPI_SEARCH_CUT",
    "FROM_PROCESS",
    "FROM_ROOT_WINDOW",
    "LAUNCHER_PROGRAM",
    "MAX_ADDRESS_BYTES",
    "MAX_ENVIRON_BYTES",
    "ROOT_PROPERTY",
    "SEARCH_CUT_DETAIL",
    "AtspiUnavailable",
    "BusState",
    "Connect",
    "bridge_switched_off",
    "bus_state",
    "open_client",
    "root_window_address",
]
