"""Where a process's user namespace sits against ours, and who listens on a unix socket.

``platform_compat.user_namespace_relation`` walks a namespace's parents, places one
the kernel will not open by its uid map, and pins the process for the reads, by a
pidfd the caller holds when it has one and with a proof asked inside the pin;
``unix_socket_peer_credentials`` reads ``SO_PEERCRED`` and ``unix_socket_peer_pidfd``
reads ``SO_PEERPIDFD``. The walk, the map shapes and the pin are driven here through
their own seams with real descriptors standing in for namespaces, so they run on every
OS. The reads of this host's own processes run on Linux alone. A child process in a
user namespace of its own, and one that is not dumpable, are in
``test_desktop_peer_real_userns.py``.
"""

from __future__ import annotations

import errno
import os
import socket
import struct
import subprocess
import sys
from collections.abc import Iterator

import pytest

from kiro_crew import _process_group_supervisor, platform_compat, platform_compat_identity
from kiro_crew.platform_compat import UserNamespaceRelation
from kiro_crew.testing.wait import default_timeout, wait_until

LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="Linux user namespaces only")

OWN = (7, 100)


class Namespaces:
    """Namespaces as open descriptors: each descriptor's identity and its parent's.

    Every descriptor is a real one onto the null device, so closing it is real and a
    descriptor the walk forgot to close is still open at the end of the test.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ids: dict[int, tuple[int, int]] = {}
        self.parents: dict[tuple[int, int], tuple[int, int] | OSError] = {}
        self.handed: list[int] = []
        monkeypatch.setattr(platform_compat_identity, "_namespace_id", self.ids.__getitem__)
        monkeypatch.setattr(platform_compat_identity, "_namespace_parent", self.parent)

    def open(self, ident: tuple[int, int]) -> int:
        fd = os.open(os.devnull, os.O_RDONLY)
        self.ids[fd] = ident
        return fd

    def chain(self, *idents: tuple[int, int]) -> None:
        """Each namespace's parent is the next one."""
        for child, parent in zip(idents, idents[1:]):
            self.parents[child] = parent

    def parent(self, fd: int) -> int:
        found = self.parents.get(self.ids[fd], OSError(errno.EPERM, "no parent in scope"))
        if isinstance(found, OSError):
            raise PermissionError(*found.args) if found.errno == errno.EPERM else found
        opened = self.open(found)
        self.handed.append(opened)
        return opened

    def left_open(self) -> list[int]:
        still: list[int] = []
        for fd in self.handed:
            try:
                os.fstat(fd)
            except OSError:
                continue
            still.append(fd)
        return still


@pytest.fixture
def ns(monkeypatch: pytest.MonkeyPatch) -> Iterator[Namespaces]:
    found = Namespaces(monkeypatch)
    yield found
    for fd in found.ids:
        try:
            os.close(fd)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# The walk
# ---------------------------------------------------------------------------


def test_the_very_namespace_is_the_same_one(ns: Namespaces) -> None:
    assert platform_compat._walk_user_namespaces(ns.open(OWN), OWN) is UserNamespaceRelation.SAME
    assert ns.handed == []


@pytest.mark.parametrize("depth", [1, 2, 5, platform_compat.USER_NAMESPACE_WALK_LIMIT])
def test_a_namespace_nested_at_any_depth_below_ours_is_a_descendant(
    ns: Namespaces, depth: int
) -> None:
    levels = [(7, 200 + level) for level in range(depth)]
    ns.chain(*levels, OWN)
    walked = platform_compat._walk_user_namespaces(ns.open(levels[0]), OWN)
    assert walked is UserNamespaceRelation.DESCENDANT
    assert len(ns.handed) == depth
    assert ns.left_open() == []


def test_a_namespace_the_kernel_will_not_walk_up_from_is_outside_ours(ns: Namespaces) -> None:
    # An ancestor of ours, or another branch: its parent lies outside our subtree.
    ancestor = (7, 50)
    assert platform_compat._walk_user_namespaces(ns.open(ancestor), OWN) is (
        UserNamespaceRelation.OUTSIDE
    )
    # A branch below an ancestor, walked up to where the kernel stops it.
    ns.chain((7, 300), (7, 301), ancestor)
    walked = platform_compat._walk_user_namespaces(ns.open((7, 300)), OWN)
    assert walked is UserNamespaceRelation.OUTSIDE
    assert ns.left_open() == []


def test_a_walk_past_the_limit_is_unknown(ns: Namespaces) -> None:
    levels = [(7, 400 + level) for level in range(platform_compat.USER_NAMESPACE_WALK_LIMIT + 1)]
    ns.chain(*levels, OWN)
    assert platform_compat._walk_user_namespaces(ns.open(levels[0]), OWN) is None
    assert ns.left_open() == []


def test_a_kernel_without_the_parent_ioctl_raises_and_closes_what_it_opened(
    ns: Namespaces,
) -> None:
    ns.chain((7, 500), (7, 501))
    ns.parents[(7, 501)] = OSError(errno.ENOTTY, "no NS_GET_PARENT")
    with pytest.raises(OSError):
        platform_compat._walk_user_namespaces(ns.open((7, 500)), OWN)
    assert ns.left_open() == []


# ---------------------------------------------------------------------------
# The pin
# ---------------------------------------------------------------------------


class Pids:
    """``pidfd_open``, ``pidfd_send_signal`` and the start id, as one test plants them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.starts: list[str | None] = ["100"]
        self.open_error: OSError | None = None
        self.signal_error: OSError | None = None
        self.pidfds: list[int] = []
        monkeypatch.setattr(_process_group_supervisor, "_pidfd_open", self.pidfd_open)
        monkeypatch.setattr(_process_group_supervisor, "_pidfd_send_signal", self.send)
        monkeypatch.setattr(platform_compat, "get_process_start_id", self.start)

    def pidfd_open(self, pid: int) -> int:
        if self.open_error is not None:
            raise self.open_error
        fd = os.open(os.devnull, os.O_RDONLY)
        self.pidfds.append(fd)
        return fd

    def send(self, fd: int, sig: int) -> None:
        assert sig == 0
        if self.signal_error is not None:
            raise self.signal_error

    def start(self, pid: int) -> str | None:
        return self.starts.pop(0) if len(self.starts) > 1 else self.starts[0]

    def all_closed(self) -> bool:
        for fd in self.pidfds:
            try:
                os.fstat(fd)
            except OSError:
                continue
            return False
        return True


@pytest.fixture
def pids(monkeypatch: pytest.MonkeyPatch) -> Pids:
    return Pids(monkeypatch)


def test_a_pin_holds_while_the_process_and_its_start_stay(pids: Pids) -> None:
    pin = platform_compat._pin_process(4242)
    assert pin is not None
    assert platform_compat._still_pinned(4242, pin)
    assert pids.all_closed()


def test_a_kernel_without_pidfd_open_pins_by_start_time_alone(pids: Pids) -> None:
    # Linux 4.14 (Amazon Linux 2) has no pidfd_open.
    pids.open_error = OSError(errno.ENOSYS, "no pidfd_open")
    pin = platform_compat._pin_process(4242)
    assert pin == (-1, "100")
    assert platform_compat._still_pinned(4242, pin)
    pids.starts = ["100", "999"]
    pin = platform_compat._pin_process(4242)
    assert pin is not None and not platform_compat._still_pinned(4242, pin)


def test_a_reused_pid_breaks_the_pin(pids: Pids) -> None:
    pids.starts = ["100", "999"]
    pin = platform_compat._pin_process(4242)
    assert pin is not None
    assert not platform_compat._still_pinned(4242, pin)
    assert pids.all_closed()


def test_a_process_that_ended_breaks_the_pin(pids: Pids) -> None:
    pin = platform_compat._pin_process(4242)
    assert pin is not None
    pids.signal_error = ProcessLookupError(errno.ESRCH, "gone")
    assert not platform_compat._still_pinned(4242, pin)
    assert pids.all_closed()


@pytest.mark.parametrize(
    "error",
    [ProcessLookupError(errno.ESRCH, "gone"), OSError(errno.EMFILE, "no descriptors")],
    ids=["gone", "unreadable"],
)
def test_a_process_that_cannot_be_pinned_has_no_pin(pids: Pids, error: OSError) -> None:
    pids.open_error = error
    assert platform_compat._pin_process(4242) is None


def test_a_process_with_no_start_id_has_no_pin(pids: Pids) -> None:
    pids.starts = [None]
    assert platform_compat._pin_process(4242) is None
    assert pids.all_closed()


# ---------------------------------------------------------------------------
# The relation, end to end
# ---------------------------------------------------------------------------


def test_off_linux_or_for_a_bad_pid_the_relation_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for pid in (0, -1, True):
        assert platform_compat.user_namespace_relation(pid) is None  # type: ignore[arg-type]
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    assert platform_compat.user_namespace_relation(os.getpid()) is None


@pytest.mark.parametrize("case", ["vanished", "reused"])
def test_a_process_that_ended_or_was_replaced_is_unknown(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    # Driven through the pin's own seams, so it runs on every OS: off Linux the
    # namespace read is the one for a kernel without user namespaces.
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    if case == "vanished":
        monkeypatch.setattr(platform_compat_identity, "_pin_process", lambda pid: None)
    else:
        monkeypatch.setattr(platform_compat_identity, "_pin_process", lambda pid: (-1, "100"))
        monkeypatch.setattr(platform_compat_identity, "_still_pinned", lambda pid, pin: False)
    assert platform_compat.user_namespace_relation(os.getpid()) is None


@LINUX_ONLY
def test_this_process_is_in_its_own_namespace() -> None:
    assert platform_compat.user_namespace_relation(os.getpid()) is UserNamespaceRelation.SAME


@LINUX_ONLY
def test_a_child_in_this_namespace_is_in_the_same_one_and_a_reaped_one_is_unknown() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
    )
    try:
        assert platform_compat.user_namespace_relation(child.pid) is UserNamespaceRelation.SAME
    finally:
        assert child.stdin is not None
        child.stdin.close()
        child.wait(timeout=default_timeout())
    assert platform_compat.user_namespace_relation(child.pid) is None


# ---------------------------------------------------------------------------
# The peer credentials
# ---------------------------------------------------------------------------


@LINUX_ONLY
def test_the_peer_of_a_socket_pair_is_this_process() -> None:
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        expected = (os.getpid(), os.geteuid())
        assert platform_compat.unix_socket_peer_credentials(left) == expected
        assert platform_compat.unix_socket_peer_uid(left) == os.geteuid()


def test_off_linux_or_on_a_failed_read_there_are_no_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Broken:
        def getsockopt(self, *args: object) -> bytes:
            raise OSError(errno.EBADF, "closed")

    class Short:
        def getsockopt(self, *args: object) -> bytes:
            return b"\0\0"

    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)
    for sock in (Broken(), Short()):
        assert platform_compat.unix_socket_peer_credentials(sock) is None  # type: ignore[arg-type]
        assert platform_compat.unix_socket_peer_uid(sock) is None  # type: ignore[arg-type]
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    assert platform_compat.unix_socket_peer_credentials(Short()) is None  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# A pin the caller holds, and a proof asked inside the pin
# ---------------------------------------------------------------------------


def _relation_events(pids: Pids, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The order the pin's reads and the proof happen in, recorded as they run."""
    events: list[str] = []
    start, send = pids.start, pids.send

    def recorded_start(pid: int) -> str | None:
        events.append("start")
        return start(pid)

    def recorded_send(fd: int, sig: int) -> None:
        events.append("signal")
        send(fd, sig)

    monkeypatch.setattr(platform_compat, "get_process_start_id", recorded_start)
    monkeypatch.setattr(_process_group_supervisor, "_pidfd_send_signal", recorded_send)
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    return events


@pytest.mark.parametrize("proven", [True, False])
def test_a_proof_is_asked_inside_the_pin_and_a_failed_one_is_unknown(
    pids: Pids, monkeypatch: pytest.MonkeyPatch, proven: bool
) -> None:
    events = _relation_events(pids, monkeypatch)

    def proof(pid: int) -> bool:
        assert pid == os.getpid()
        events.append("proof")
        return proven

    relation = platform_compat.user_namespace_relation(os.getpid(), proof=proof)
    assert relation is (UserNamespaceRelation.SAME if proven else None)
    assert events == ["start", "proof", "signal", "start"]
    assert pids.all_closed()


def test_a_pidfd_the_caller_holds_is_the_pin_and_stays_the_callers(
    pids: Pids, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _relation_events(pids, monkeypatch)
    signalled: list[int] = []
    send = _process_group_supervisor._pidfd_send_signal

    def opened(pid: int) -> int:
        raise AssertionError("a pidfd was opened by number")

    def sent(fd: int, sig: int) -> None:
        signalled.append(fd)
        send(fd, sig)

    monkeypatch.setattr(_process_group_supervisor, "_pidfd_open", opened)
    monkeypatch.setattr(_process_group_supervisor, "_pidfd_send_signal", sent)
    held = os.open(os.devnull, os.O_RDONLY)
    try:
        relation = platform_compat.user_namespace_relation(os.getpid(), pidfd=held)
        assert relation is UserNamespaceRelation.SAME
        # The pin was a copy of the caller's descriptor, closed; the caller's is open.
        assert len(signalled) == 1 and signalled[0] != held
        with pytest.raises(OSError):
            os.fstat(signalled[0])
        os.fstat(held)
    finally:
        os.close(held)
    assert events == ["start", "signal", "start"]


@pytest.mark.parametrize("case", ["ended", "number-taken"])
def test_a_held_pidfd_whose_process_is_gone_reads_as_unknown(
    pids: Pids, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    _relation_events(pids, monkeypatch)
    if case == "ended":
        pids.signal_error = ProcessLookupError(errno.ESRCH, "gone")
    else:
        pids.starts = ["100", "999"]
    held = os.open(os.devnull, os.O_RDONLY)
    try:
        assert platform_compat.user_namespace_relation(os.getpid(), pidfd=held) is None
    finally:
        os.close(held)


@LINUX_ONLY
def test_a_childs_pidfd_reads_it_and_once_reaped_reads_as_unknown() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
    )
    try:
        held = _process_group_supervisor._pidfd_open(child.pid)
    except OSError as exc:
        child.kill()
        child.wait(timeout=default_timeout())
        if exc.errno == errno.ENOSYS:
            pytest.skip("this kernel has no pidfd_open")
        raise
    try:
        relation = platform_compat.user_namespace_relation(child.pid, pidfd=held)
        assert relation is UserNamespaceRelation.SAME
        assert child.stdin is not None
        child.stdin.close()
        child.wait(timeout=default_timeout())
        assert platform_compat.user_namespace_relation(child.pid, pidfd=held) is None
    finally:
        os.close(held)
        if child.poll() is None:
            child.kill()
            child.wait(timeout=default_timeout())


# ---------------------------------------------------------------------------
# A namespace the kernel will not open, placed by its uid map
# ---------------------------------------------------------------------------


def _uid_map(*extents: tuple[int, int, int]) -> bytes:
    """A uid map as the kernel writes it: one ``%10u %10u %10u`` line per extent."""
    return b"".join(b"%10d %10d %10d\n" % extent for extent in extents)


#: The initial namespace's map, read from inside it and from inside a container.
INITIAL = _uid_map((0, 0, 4294967295))
INITIAL_FROM_BELOW = _uid_map((0, 4294967295, 4294967295))
#: One uid mapped to itself, as the sandbox maps it.
ONE_UID = _uid_map((1000, 1000, 1))
#: A rootless container's map: subordinate ranges around the user's own uid.
CONTAINER = _uid_map((0, 1, 1000), (1000, 0, 1), (1001, 1001, 64536))


class Unopened:
    """A namespace open the kernel refuses, and the uid maps read in its place.

    The pin's own seams are :class:`Pids`; this process's namespace is :data:`OWN`,
    so the open is reached on every OS.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
        self.own: bytes | None = INITIAL
        self.theirs: bytes | None = INITIAL
        self.error = errno.EACCES
        self.events = events
        monkeypatch.setattr(platform_compat, "IS_LINUX", True)
        monkeypatch.setattr(platform_compat_identity, "_own_user_namespace", lambda: OWN)
        monkeypatch.setattr(platform_compat_identity, "_open_user_namespace", self.refuse)
        monkeypatch.setattr(platform_compat_identity, "_read_uid_map", self.uid_map)

    def refuse(self, pid: int) -> int:
        self.events.append("open")
        raise OSError(self.error, os.strerror(self.error))

    def uid_map(self, which: str) -> bytes | None:
        self.events.append(f"map:{which}")
        return self.own if which == "self" else self.theirs


@pytest.fixture
def unopened(pids: Pids, monkeypatch: pytest.MonkeyPatch) -> Unopened:
    return Unopened(monkeypatch, _relation_events(pids, monkeypatch))


@pytest.mark.parametrize("error", [errno.EACCES, errno.EPERM], ids=["EACCES", "EPERM"])
@pytest.mark.parametrize(
    "own", [INITIAL, ONE_UID, CONTAINER], ids=["initial", "one-uid", "container"]
)
def test_an_unopened_namespace_whose_map_reads_as_ours_is_the_same_map(
    unopened: Unopened, pids: Pids, error: int, own: bytes
) -> None:
    # A listener of ours that is not dumpable, or holds capabilities we lack.
    unopened.error, unopened.own, unopened.theirs = error, own, own
    assert platform_compat.user_namespace_relation(4242) is UserNamespaceRelation.SAME_MAP
    # Both maps are read inside the pin, after the open was refused.
    assert unopened.events == ["start", "open", "map:4242", "map:self", "signal", "start"]
    assert pids.all_closed()


@pytest.mark.parametrize("own", [ONE_UID, CONTAINER], ids=["one-uid", "container"])
def test_an_unopened_namespace_of_every_uid_is_outside(unopened: Unopened, own: bytes) -> None:
    # The host's server, read from a backend inside a container of its own.
    unopened.own, unopened.theirs = own, INITIAL_FROM_BELOW
    assert platform_compat.user_namespace_relation(4242) is UserNamespaceRelation.OUTSIDE


@pytest.mark.parametrize(
    ("own", "theirs"),
    [
        (INITIAL, ONE_UID),
        (INITIAL, _uid_map((0, 1000, 1))),
        (INITIAL, CONTAINER),
        (ONE_UID, _uid_map((0, 1000, 1))),
        (ONE_UID, _uid_map((1000, 1001, 1))),
        (CONTAINER, CONTAINER.splitlines(keepends=True)[0]),
        (CONTAINER, CONTAINER + _uid_map((70000, 70000, 1))),
        (INITIAL, b"\n" + INITIAL),
        (ONE_UID, _uid_map((0, 0, 4294967294))),
        (ONE_UID, _uid_map((0, 100000, 65536))),
        (ONE_UID, _uid_map((0, 0, 2147483648), (2147483648, 2147483648, 2147483647))),
        (ONE_UID, INITIAL_FROM_BELOW.rstrip(b"\n")),
        (ONE_UID, INITIAL_FROM_BELOW.replace(b"4294967295\n", b"4294967295 0\n")),
        (ONE_UID, INITIAL_FROM_BELOW.replace(b"         0", b"        -0")),
        (ONE_UID, None),
        (ONE_UID, b""),
        (b"", b""),
        (None, None),
    ],
    ids=[
        "one-uid-below-the-initial",
        "unshare-r-below-the-initial",
        "container-below-the-initial",
        "one-uid-mapped-to-another-number",
        "one-uid-another-lower",
        "a-prefix-of-ours",
        "ours-and-one-more",
        "ours-after-a-blank-line",
        "all-but-one-uid",
        "a-subordinate-range",
        "every-uid-in-two-extents",
        "every-uid-with-no-newline",
        "every-uid-with-a-fourth-field",
        "every-uid-with-a-sign",
        "unreadable",
        "empty",
        "both-empty",
        "neither-readable",
    ],
)
def test_every_other_map_of_an_unopened_namespace_is_unknown(
    unopened: Unopened, own: bytes | None, theirs: bytes | None
) -> None:
    unopened.own, unopened.theirs = own, theirs
    assert platform_compat.user_namespace_relation(4242) is None


@pytest.mark.parametrize("error", [errno.ENOENT, errno.ESRCH, errno.EMFILE, errno.EINVAL])
def test_any_other_failure_of_the_open_is_unknown_and_reads_no_map(
    unopened: Unopened, error: int
) -> None:
    unopened.error, unopened.own, unopened.theirs = error, INITIAL, INITIAL
    assert platform_compat.user_namespace_relation(4242) is None
    assert not [event for event in unopened.events if event.startswith("map:")]


@pytest.mark.parametrize("case", ["number-taken", "ended"])
def test_a_pid_that_changes_hands_between_the_open_and_the_map_read_is_unknown(
    unopened: Unopened, pids: Pids, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    unopened.own = unopened.theirs = INITIAL
    read = unopened.uid_map

    def map_then_gone(which: str) -> bytes | None:
        # The process at the number ends as its map is read, and another takes it.
        if which != "self":
            if case == "number-taken":
                pids.starts = ["999"]
            else:
                pids.signal_error = ProcessLookupError(errno.ESRCH, "gone")
        return read(which)

    monkeypatch.setattr(platform_compat_identity, "_read_uid_map", map_then_gone)
    assert platform_compat.user_namespace_relation(4242) is None
    held = os.open(os.devnull, os.O_RDONLY)
    try:
        pids.starts, pids.signal_error = ["100"], None
        assert platform_compat.user_namespace_relation(4242, pidfd=held) is None
    finally:
        os.close(held)
    assert pids.all_closed()


def test_a_failed_proof_reads_no_map(unopened: Unopened) -> None:
    assert platform_compat.user_namespace_relation(4242, proof=lambda _pid: False) is None
    assert unopened.events == ["start", "signal", "start"]


def test_a_uid_map_that_cannot_be_read_or_is_too_long_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert platform_compat_identity._read_uid_map("0") is None
    if sys.platform != "linux":
        return
    own = platform_compat_identity._read_uid_map("self")
    with open("/proc/self/uid_map", "rb") as fh:
        assert own == fh.read()
    assert own and platform_compat_identity._read_uid_map(str(os.getpid())) == own
    monkeypatch.setattr(platform_compat_identity, "_UID_MAP_READ_LIMIT", len(own) - 1)
    assert platform_compat_identity._read_uid_map("self") is None


# ---------------------------------------------------------------------------
# The listener's pidfd
# ---------------------------------------------------------------------------


class _Sock:
    """A socket stand-in whose ``getsockopt`` gives *answer*, or raises it."""

    def __init__(self, answer: bytes | OSError) -> None:
        self.answer = answer
        self.asked: list[tuple[int, int, int]] = []

    def getsockopt(self, level: int, name: int, size: int) -> bytes:
        self.asked.append((level, name, size))
        if isinstance(self.answer, OSError):
            raise self.answer
        return self.answer


class _Uname:
    def __init__(self, machine: str) -> None:
        self.machine = machine


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (struct.pack("=i", 7), 7),
        (OSError(errno.ENOPROTOOPT, "no such option"), -1),
        (OSError(errno.EINVAL, "the listener has ended"), None),
        (b"\0\0", None),
        (struct.pack("=i", -1), None),
    ],
    ids=["pidfd", "older-kernel", "listener-ended", "short", "negative"],
)
def test_the_listener_pidfd_as_the_kernel_answers(
    monkeypatch: pytest.MonkeyPatch, answer: bytes | OSError, expected: int | None
) -> None:
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(os, "uname", lambda: _Uname("x86_64"), raising=False)
    sock = _Sock(answer)
    assert platform_compat.unix_socket_peer_pidfd(sock) == expected  # type: ignore[arg-type]
    assert sock.asked == [(socket.SOL_SOCKET, platform_compat._SO_PEERPIDFD, 4)]


def test_the_listener_pidfd_is_not_asked_where_the_option_has_another_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(os, "uname", lambda: _Uname("sparc64"), raising=False)
    sock = _Sock(struct.pack("=i", 7))
    assert platform_compat.unix_socket_peer_pidfd(sock) == -1  # type: ignore[arg-type]
    assert sock.asked == []
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    assert platform_compat.unix_socket_peer_pidfd(sock) is None  # type: ignore[arg-type]
    assert sock.asked == []


@LINUX_ONLY
def test_the_listener_pidfd_of_a_socket_pair_names_this_process() -> None:
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        fd = platform_compat.unix_socket_peer_pidfd(left)
    if fd == -1:
        pytest.skip("this kernel has no SO_PEERPIDFD (Linux 6.5)")
    assert fd is not None
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="utf-8") as fh:
            fields = dict(line.split(":", 1) for line in fh if ":" in line)
        assert int(fields["Pid"]) == os.getpid()
        assert platform_compat.pidfd_is_running(fd, os.getpid())
    finally:
        os.close(fd)


@pytest.mark.skipif(
    not _process_group_supervisor.can_reap(), reason="needs a kernel that has pidfd_open"
)
def test_a_pidfd_is_running_until_its_process_exits() -> None:
    child = subprocess.Popen(["cat"], stdin=subprocess.PIPE)
    try:
        fd = _process_group_supervisor._pidfd_open(child.pid)
        try:
            assert platform_compat.pidfd_is_running(fd, child.pid)
            assert not platform_compat.pidfd_is_running(fd, os.getpid())
            child.kill()
            wait_until(lambda: platform_compat.pid_is_zombie(child.pid))
            assert not platform_compat.pidfd_is_running(fd, child.pid)
            child.wait(timeout=default_timeout())
            assert not platform_compat.pidfd_is_running(fd, child.pid)
        finally:
            os.close(fd)
        assert not platform_compat.pidfd_is_running(-1, os.getpid())
    finally:
        child.kill()
        child.communicate(timeout=default_timeout())
