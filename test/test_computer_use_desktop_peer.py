"""Which listener a display or bus may come from (``computer_use/desktop_peer.py``).

The rule reads a listener's credentials and, for this user's, its user namespace.
The namespace relation is planted per pid (``desktop_peer_fake``), so the rule runs
on every OS; the socket reads run against real listeners of this process on Linux.
A listener in a user namespace of its own, and one whose pid number another process
took, are in ``test_desktop_peer_real_userns.py``.
"""

from __future__ import annotations

import contextlib
import os
import select
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import desktop_peer_fake
import pytest
from pid_lifecycle_helpers import reaped_pid

from kiro_crew import platform_compat
from kiro_crew.computer_use import desktop_peer, unix_listener
from kiro_crew.platform_compat import UserNamespaceRelation
from kiro_crew.testing.wait import default_timeout

LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="SO_PEERCRED and user namespaces")

UID = 1000
SANDBOXED = 4100
UNREAD = 4200


def _frozen() -> float:
    return 0.0


@pytest.fixture
def relations(monkeypatch: pytest.MonkeyPatch) -> dict[int, Any]:
    """Each pid's namespace relation, read through the one seam the rule reads."""
    found: dict[int, Any] = {
        SANDBOXED: UserNamespaceRelation.DESCENDANT,
        UNREAD: None,
    }
    asked: list[int] = []

    def relation(pid: int) -> Any:
        asked.append(pid)
        return found.get(pid, UserNamespaceRelation.SAME)

    desktop_peer_fake.plant(monkeypatch, relation)
    found["asked"] = asked
    return found


@pytest.mark.parametrize(
    ("credentials", "reason"),
    [
        ((SANDBOXED, UID), desktop_peer.REFUSED_SANDBOXED),
        ((UNREAD, UID), desktop_peer.REFUSED_UNKNOWN),
        (None, desktop_peer.REFUSED_UNKNOWN),
        ((900, UID), ""),
    ],
    ids=["descendant", "unreadable-vanished-or-reused", "no-credentials", "same"],
)
def test_the_rule_for_a_listener_of_this_user(
    relations: dict[int, Any], credentials: Any, reason: str
) -> None:
    assert desktop_peer_fake.refusal(credentials, uid=UID) == reason


@pytest.mark.parametrize(
    "relation",
    [UserNamespaceRelation.OUTSIDE, UserNamespaceRelation.SAME_MAP],
    ids=["outside", "unopened-with-our-map"],
)
def test_a_listener_outside_our_namespace_or_with_our_map_is_used(
    relations: dict[int, Any], relation: UserNamespaceRelation
) -> None:
    # OUTSIDE is the initial namespace too, read by its map from inside a container;
    # SAME_MAP is a listener of ours the kernel will not open (not dumpable).
    relations[901] = relation
    assert desktop_peer_fake.refusal((901, UID), uid=UID) == ""


def test_a_place_the_rule_does_not_name_is_refused(relations: dict[int, Any]) -> None:
    # Used is a list of named places, never "anything but DESCENDANT".
    relations[902] = "a place added later"
    assert desktop_peer_fake.refusal((902, UID), uid=UID) == desktop_peer.REFUSED_UNKNOWN


@pytest.mark.parametrize("peer_uid", [0, UID + 1])
def test_another_users_listener_is_used_with_no_namespace_read(
    relations: dict[int, Any], peer_uid: int
) -> None:
    assert desktop_peer_fake.refusal((SANDBOXED, peer_uid), uid=UID) == ""
    assert relations["asked"] == []


def test_with_no_uid_given_this_processs_is_compared(
    relations: dict[int, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: UID)
    assert desktop_peer_fake.refusal((SANDBOXED, UID), uid=None) == (desktop_peer.REFUSED_SANDBOXED)
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: None)
    assert desktop_peer_fake.refusal((900, UID), uid=None) == desktop_peer.REFUSED_UNKNOWN


def test_off_linux_nothing_is_read_and_everything_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    def unread(*_args: Any) -> None:
        pytest.fail("a listener was read off Linux")

    monkeypatch.setattr(desktop_peer, "_applies", lambda: False)
    monkeypatch.setattr(unix_listener, "namespace_relation", unread)
    monkeypatch.setattr(platform_compat, "unix_socket_peer_credentials", unread)

    assert desktop_peer.socket_refusal(object(), uid=UID) == ""  # type: ignore[arg-type]
    assert desktop_peer.x_display_refusal(1, uid=UID, deadline=0.0) == ""
    assert desktop_peer.wayland_display_refusal("/run/w", uid=UID, deadline=0.0) == ""


def test_the_listener_is_read_through_the_socket_not_its_number(
    relations: dict[int, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The socket itself reaches the namespace read, so the listener it names, not
    whichever process holds the number now, is the one judged."""
    seen: list[tuple[object, int]] = []

    def relation(sock: object, pid: int) -> Any:
        seen.append((sock, pid))
        return UserNamespaceRelation.SAME

    monkeypatch.setattr(unix_listener, "namespace_relation", relation)
    sock = desktop_peer_fake.PeerSocket((900, UID))
    assert desktop_peer.socket_refusal(sock, uid=UID) == ""  # type: ignore[arg-type]
    assert seen == [(sock, 900)]


# ---------------------------------------------------------------------------
# Real listeners of this process
# ---------------------------------------------------------------------------


@pytest.fixture
def short_dir(short_sock_dir: Path) -> str:
    """A directory whose socket paths fit ``sun_path`` on any runner."""
    return str(short_sock_dir)


def _listen(address: str) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(address)
    server.listen(4)
    return server


@LINUX_ONLY
def test_an_x_display_this_process_listens_on_is_used(short_dir: str) -> None:
    # Abstract first, as libxcb and the session connect: the name needs no directory.
    with _listen("\0" + os.path.join(short_dir, "X7")):
        reason = desktop_peer.x_display_refusal(
            7, uid=os.geteuid(), deadline=default_timeout(), clock=_frozen, socket_dir=short_dir
        )
    assert reason == ""


@LINUX_ONLY
def test_an_x_display_nobody_listens_on_is_refused(short_dir: str) -> None:
    reason = desktop_peer.x_display_refusal(
        7, uid=os.geteuid(), deadline=default_timeout(), clock=_frozen, socket_dir=short_dir
    )
    assert reason == desktop_peer.REFUSED_UNREACHABLE


@LINUX_ONLY
def test_a_wayland_socket_is_judged_by_its_listener(
    short_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = os.path.join(short_dir, "wayland-7")

    def refusal(where: str) -> str:
        return desktop_peer.wayland_display_refusal(
            where, uid=os.geteuid(), deadline=default_timeout(), clock=_frozen
        )

    with _listen(path):
        assert refusal(path) == ""
        monkeypatch.setattr(
            unix_listener, "namespace_relation", lambda _s, _p: UserNamespaceRelation.DESCENDANT
        )
        assert refusal(path) == desktop_peer.REFUSED_SANDBOXED
    assert refusal(path) == desktop_peer.REFUSED_UNREACHABLE
    assert refusal("wayland-7") == desktop_peer.REFUSED_UNREACHABLE


@LINUX_ONLY
@pytest.mark.parametrize("kernel", ["peer-pidfd", "no-peer-pidfd"])
def test_a_listener_of_this_process_reads_as_ours_through_its_socket(
    short_dir: str, monkeypatch: pytest.MonkeyPatch, kernel: str
) -> None:
    """Queued and accepted, the real socket names this process as its listener, with
    the kernel's pidfd and, as on a kernel before it, with the listening socket."""
    if kernel == "no-peer-pidfd":
        monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", lambda _sock: -1)
    path = os.path.join(short_dir, "s")
    with _listen(path) as server, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(path)
        assert unix_listener.namespace_relation(client, os.getpid()) is UserNamespaceRelation.SAME
        conn, _ = server.accept()
        with conn:
            assert unix_listener.namespace_relation(client, os.getpid()) is (
                UserNamespaceRelation.SAME
            )
            assert desktop_peer.socket_refusal(client, uid=os.geteuid()) == ""


# ---------------------------------------------------------------------------
# The compositor's program name
# ---------------------------------------------------------------------------


class _Connected(desktop_peer_fake.PeerSocket):
    """A connected socket the name read closes."""

    def __enter__(self) -> _Connected:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class Pin:
    """A listener placed through its socket, its name read inside that pin."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sock: _Connected | None = _Connected((900, UID))
        self.relation: Any = UserNamespaceRelation.SAME
        self.names = {900: "gnome-shell"}
        self.events: list[str] = []
        desktop_peer_fake.plant(monkeypatch, lambda _pid: None)
        monkeypatch.setattr(desktop_peer, "_connected", lambda _path, **_kw: self.sock)
        monkeypatch.setattr(unix_listener, "namespace_relation", self.place)
        monkeypatch.setattr(desktop_peer, "_program_name", self.name)

    def place(self, sock: object, pid: int, *, inside: Any) -> Any:
        assert sock is self.sock
        self.events.append("pin")
        proven = inside(pid)
        self.events.append("unpin")
        return self.relation if proven else None

    def name(self, pid: int) -> str:
        self.events.append(f"read {pid}")
        return self.names.get(pid, "")

    def read(self) -> str:
        return desktop_peer.wayland_compositor("/run/user/1000/wayland-0", deadline=0.0)


@pytest.fixture
def pin(monkeypatch: pytest.MonkeyPatch) -> Pin:
    return Pin(monkeypatch)


@pytest.mark.parametrize(
    "relation",
    [UserNamespaceRelation.SAME, UserNamespaceRelation.SAME_MAP, UserNamespaceRelation.OUTSIDE],
)
def test_a_compositor_is_named_inside_the_pin_that_places_it(
    pin: Pin, relation: UserNamespaceRelation
) -> None:
    # SAME_MAP is a compositor the kernel will not open, as one installed with a
    # capability: its executable link is hidden, its kernel name is not.
    pin.relation = relation
    assert pin.read() == "gnome-shell"
    assert pin.events == ["pin", "read 900", "unpin"]


@pytest.mark.parametrize(
    "case", ["sandboxed", "unplaced", "unread-name", "no-credentials", "nothing-listening"]
)
def test_a_compositor_that_cannot_be_named_through_its_socket_has_no_name(
    pin: Pin, case: str
) -> None:
    if case == "sandboxed":
        pin.relation = UserNamespaceRelation.DESCENDANT
    elif case == "unplaced":
        # The listener ended, or its number is another process's now.
        pin.relation = None
    elif case == "unread-name":
        pin.names = {}
    elif case == "no-credentials":
        pin.sock = _Connected(None)
    else:
        pin.sock = None
    assert pin.read() == ""


def test_off_linux_no_compositor_is_named(pin: Pin, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_peer, "_applies", lambda: False)
    assert pin.read() == "" and pin.events == []


def test_a_process_that_has_ended_has_no_name() -> None:
    assert desktop_peer._program_name(reaped_pid()) == ""


def test_a_platform_with_no_local_sockets_reaches_no_compositor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    path = "/run/user/1000/wayland-0"
    assert desktop_peer._connected(path, deadline=default_timeout(), clock=_frozen) is None


#: Names itself ``argv[2]``, as a compositor's program is named, then listens on the
#: socket path ``argv[1]`` until its stdin closes.
_COMPOSITOR = r"""
import ctypes, socket, sys

libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(15, sys.argv[2].encode(), 0, 0, 0) != 0:  # PR_SET_NAME
    raise OSError(ctypes.get_errno(), "prctl")
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(sys.argv[1])
server.listen(4)
print("READY", flush=True)
sys.stdin.read()
"""


def _named_by(path: str, program: str) -> tuple[int, str]:
    """The pid of a compositor named *program* at *path*, and the name read for it."""
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", _COMPOSITOR, path, program],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=os.path.dirname(path),
        start_new_session=True,
    )
    assert child.stdin is not None and child.stdout is not None
    try:
        ready, _, _ = select.select([child.stdout], [], [], default_timeout())
        assert ready and child.stdout.readline() == b"READY\n"
        return child.pid, desktop_peer.wayland_compositor(
            path, deadline=default_timeout(), clock=_frozen
        )
    finally:
        child.stdin.close()
        try:
            child.wait(timeout=default_timeout())
        finally:
            platform_compat.kill_popen_tree(child)
            child.wait(timeout=default_timeout())
            child.stdout.close()
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)


@LINUX_ONLY
@pytest.mark.parametrize("kernel", ["peer-pidfd", "no-peer-pidfd"])
def test_a_real_compositor_keeps_its_name_across_a_restart_and_another_has_its_own(
    short_dir: str, monkeypatch: pytest.MonkeyPatch, kernel: str
) -> None:
    if kernel == "no-peer-pidfd":
        monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", lambda _sock: -1)
    path = os.path.join(short_dir, "wayland-0")
    first_pid, first = _named_by(path, "kc-shell")
    # A new process listening on a new socket at the same path.
    again_pid, again = _named_by(path, "kc-shell")
    _other_pid, other = _named_by(path, "kc-kwin")
    assert (first, again, other) == ("kc-shell", "kc-shell", "kc-kwin")
    assert again_pid != first_pid
