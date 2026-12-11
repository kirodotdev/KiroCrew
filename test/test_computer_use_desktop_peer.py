"""Which listener a display or bus may come from (``computer_use/desktop_peer.py``).

The rule reads a listener's credentials and, for this user's, its user namespace.
The namespace relation is planted per pid (``desktop_peer_fake``), so the rule runs
on every OS; the socket reads run against real listeners of this process on Linux.
A listener in a user namespace of its own, and one whose pid number another process
took, are in ``test_desktop_peer_real_userns.py``.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import Any

import desktop_peer_fake
import pytest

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
