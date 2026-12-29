"""The X display and cookie a gateway started as a service finds (``x11_discovery.py``).

Every /proc tree, X socket directory, DCV directory and home is written under
``tmp_path``, and the user manager's answer is an injected reader, so nothing here
reads the host's desktop. A process of another user is simulated by patching the
one place the /proc scan reads an owner (``linux_session._process_uid``). The X
server is the fake one over ``socket.socketpair()`` on a frozen clock, and it refuses
any cookie but the one a test planted, so a supported verdict proves the cookie was
found and sent.
"""

from __future__ import annotations

import functools
import logging
import ntpath
import os
import posixpath
import struct
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import desktop_peer_fake
import pytest
from computer_use_x11_fake import FakeDisplay, FakeXServer, connect_fake

from kiro_crew import platform_compat
from kiro_crew.computer_use import atspi_bus, desktop_peer, desktop_session
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import unix_listener
from kiro_crew.computer_use import x11_discovery as xd
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.testing.clock import ManualClock

OWN_UID = 1000
OTHER_UID = 1001
COOKIE = bytes.fromhex("5eed00c0ffee5eed00c0ffee5eed0042")
REACHABLE = atspi_bus.BusState(atspi_bus.BUS_REACHABLE, True, "running")
#: The variables that name a session, removed from ``os.environ`` for a service.
SESSION_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE")


def _clock() -> float:
    return 0.0


def _no_manager() -> dict[str, str]:
    return {}


def _xauth(number: int, data: bytes = COOKIE) -> bytes:
    """One FamilyWild MIT-MAGIC-COOKIE-1 entry for display *number*, any host."""
    out = struct.pack(">H", xw.FAMILY_WILD)
    for part in (b"", str(number).encode("ascii"), xw.COOKIE_NAME.encode("ascii"), data):
        out += struct.pack(">H", len(part)) + part
    return out


def _cookie_file(path: Path, number: int, data: bytes = COOKIE) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_xauth(number, data))
    return str(path)


class Host:
    """One fake host: /proc, the X socket directory, a DCV directory and a home."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path
        self.proc = tmp_path / "proc"
        self.proc.mkdir()
        self.sockets = tmp_path / "x11-unix"
        self.sockets.mkdir()
        self.dcv = tmp_path / "run-user" / "dcv"
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.owners: dict[str, int] = {}
        monkeypatch.setattr(ls, "_process_uid", lambda entry: self.owners.get(entry.name))

    def process(self, pid: int, argv: list[str], *, uid: int = OWN_UID, comm: bool = True) -> None:
        """A process of *uid* running *argv*; with *comm* false its kernel name is unreadable."""
        d = self.proc / str(pid)
        d.mkdir()
        if comm:
            (d / "comm").write_bytes(os.path.basename(argv[0]).encode() + b"\n")
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        self.owners[str(pid)] = uid

    def socket(self, number: int) -> None:
        (self.sockets / f"X{number}").write_bytes(b"")

    def discover(self, env: Mapping[str, str] | None = None, **kw: Any) -> dict[str, str]:
        kw.setdefault("user_manager", _no_manager)
        return xd.discover(
            {} if env is None else env,
            deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
            clock=_clock,
            proc_root=str(self.proc),
            uid=OWN_UID,
            home=str(self.home),
            socket_dir=str(self.sockets),
            dcv_dir=str(self.dcv),
            **kw,
        )


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    return Host(tmp_path, monkeypatch)


class Listeners:
    """Who listens on each X display and Wayland socket, as ``desktop_peer`` reads it.

    Every display and socket is this user's and in this namespace unless a test says
    otherwise, and the rule that decides is ``desktop_peer``'s own: only the socket
    read is replaced, and the namespace relation is the one a test plants per pid
    (``desktop_peer_fake``).
    """

    def __init__(self) -> None:
        self.x: dict[int, tuple[int, int] | None] = {}
        self.wayland: dict[str, tuple[int, int] | None] = {}
        self.relations: dict[int, platform_compat.UserNamespaceRelation | None] = {}
        self.asked: list[object] = []
        #: The program name of the compositor at each Wayland socket name; none is read.
        self.compositors: dict[str, str] = {}

    def relation(self, pid: int) -> platform_compat.UserNamespaceRelation | None:
        return self.relations.get(pid, platform_compat.UserNamespaceRelation.SAME)

    def x_refusal(self, number: int, *, uid: int | None, **_kw: Any) -> str:
        self.asked.append(number)
        return desktop_peer_fake.refusal(self.x.get(number, (1, uid or 0)), uid=uid)

    def wayland_refusal(self, path: str, *, uid: int | None, **_kw: Any) -> str:
        self.asked.append(path)
        name = posixpath.basename(path)
        return desktop_peer_fake.refusal(self.wayland.get(name, (1, uid or 0)), uid=uid)

    def compositor(self, path: str, **_kw: Any) -> str:
        return self.compositors.get(posixpath.basename(path), "")


@pytest.fixture(autouse=True)
def listeners(_floor_monkeypatch: pytest.MonkeyPatch) -> Listeners:
    """Every socket discovery checks is answered by :class:`Listeners`, on every OS."""
    found = Listeners()
    desktop_peer_fake.plant(_floor_monkeypatch, found.relation)
    _floor_monkeypatch.setattr(desktop_peer, "x_display_refusal", found.x_refusal)
    _floor_monkeypatch.setattr(desktop_peer, "wayland_display_refusal", found.wayland_refusal)
    _floor_monkeypatch.setattr(desktop_peer, "wayland_compositor", found.compositor, raising=False)
    return found


#: A listener of this user in a namespace nested below the gateway's: the sandbox's.
SANDBOXED_PID = 4100


def _opener(server: FakeXServer, home: Path) -> Callable[..., xw.X11Connection]:
    """An ``open_display`` that reads the cookie from *env* as ``x11_wire`` does."""

    def open_display(env: Mapping[str, str], *, deadline: float, clock: Any) -> xw.X11Connection:
        number = xw.parse_display(env["DISPLAY"]).number
        cookie = xw.read_cookie(env, display=number, home=str(home))
        return connect_fake(server, cookie=cookie)

    return open_display


# ---------------------------------------------------------------------------
# Which display
# ---------------------------------------------------------------------------


def test_a_second_users_x_server_on_1_is_skipped(host: Host) -> None:
    host.process(700, ["/usr/bin/Xvfb", ":1", "-screen", "0", "1280x800x24"], uid=OTHER_UID)
    host.process(812, ["/usr/lib/xorg/Xorg", ":0", "-nolisten", "tcp"])
    host.socket(0)
    host.socket(1)
    assert host.discover() == {"DISPLAY": ":0"}


def test_only_another_users_x_server_finds_nothing(host: Host) -> None:
    host.process(700, ["/usr/bin/Xvfb", ":1"], uid=OTHER_UID)
    host.socket(1)
    assert host.discover() == {}


@pytest.mark.parametrize(
    ("numbers", "chosen"),
    [((0, 1, 5), ":1"), ((5, 0), ":0"), ((7, 3), ":3"), ((1,), ":1")],
)
def test_1_comes_before_0_among_this_users_servers(
    host: Host, numbers: tuple[int, ...], chosen: str
) -> None:
    for pid, number in enumerate(numbers, start=900):
        host.process(pid, ["Xvfb", f":{number}"])
        host.socket(number)
    assert host.discover() == {"DISPLAY": chosen}


def test_a_server_whose_socket_is_gone_is_not_chosen(host: Host) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.process(901, ["Xorg", ":0"])
    host.socket(0)
    assert host.discover() == {"DISPLAY": ":0"}


def test_a_socket_with_no_server_of_this_user_is_not_chosen(host: Host) -> None:
    host.process(900, ["/usr/bin/xterm", "-display", ":1"])
    host.process(901, ["Xorg", "vt2", "-displayfd", "3"])
    host.socket(1)
    host.socket(0)
    assert host.discover() == {}


def test_an_unreadable_name_counts_only_with_an_x_server_program(host: Host) -> None:
    host.process(900, ["/usr/bin/xterm", "-display", ":1"], comm=False)
    host.socket(1)
    host.socket(0)
    assert host.discover() == {}
    host.process(901, ["/usr/bin/Xvfb", ":0"], comm=False)
    assert host.discover() == {"DISPLAY": ":0"}


def test_a_display_the_sandbox_started_is_skipped_on_the_proc_scan(
    host: Host, listeners: Listeners
) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.process(901, ["Xorg", ":0"])
    host.socket(1)
    host.socket(0)
    listeners.x[1] = (SANDBOXED_PID, OWN_UID)
    listeners.relations[SANDBOXED_PID] = platform_compat.UserNamespaceRelation.DESCENDANT
    assert host.discover() == {"DISPLAY": ":0"}
    assert listeners.asked == [1, 0]
    listeners.x[0] = (SANDBOXED_PID, OWN_UID)
    assert host.discover() == {}


def test_the_user_managers_display_is_skipped_when_the_sandbox_started_it(
    host: Host, listeners: Listeners
) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.process(901, ["Xorg", ":0"])
    host.socket(0)
    host.socket(1)
    listeners.x[1] = (SANDBOXED_PID, OWN_UID)
    listeners.relations[SANDBOXED_PID] = platform_compat.UserNamespaceRelation.DESCENDANT
    managed = _cookie_file(host.root / "gdm" / "Xauthority", 0)
    found = host.discover(user_manager=lambda: {"DISPLAY": ":1", "XAUTHORITY": managed})
    # The scan's own server is used, and its cookie still found where the manager said.
    assert found == {"DISPLAY": ":0", "XAUTHORITY": managed}
    # :1 was asked once, though both sources named it.
    assert listeners.asked == [1, 0]


def test_a_display_whose_origin_cannot_be_read_is_skipped(host: Host, listeners: Listeners) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    listeners.x[1] = (SANDBOXED_PID, OWN_UID)
    listeners.relations[SANDBOXED_PID] = None
    assert host.discover(user_manager=lambda: {"DISPLAY": ":1"}) == {}
    listeners.x[1] = None
    assert host.discover() == {}


def _session_env(host: Host, base: dict[str, str]) -> Mapping[str, str]:
    return xd.session_env(
        base,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
        home=str(host.home),
        socket_dir=str(host.sockets),
        dcv_dir=str(host.dcv),
        user_manager=_no_manager,
    )


def test_a_search_that_refused_every_display_says_why_none_was_used(
    host: Host, listeners: Listeners
) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.process(901, ["Xorg", ":0"])
    host.socket(1)
    host.socket(0)
    listeners.x[1] = (SANDBOXED_PID, OWN_UID)
    listeners.x[0] = (SANDBOXED_PID + 1, OWN_UID)
    listeners.relations[SANDBOXED_PID] = platform_compat.UserNamespaceRelation.DESCENDANT
    listeners.relations[SANDBOXED_PID + 1] = None
    base = {"PATH": "/usr/bin"}
    env = _session_env(host, base)
    assert env == base
    # The first display found decides, as the scan asked it first.
    assert isinstance(env, desktop_session.DiscoveredEnv)
    assert env.display_refused == desktop_peer.REFUSED_SANDBOXED
    verdict = ls.classify(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
    )
    assert (verdict.code, verdict.reason) == (
        ls.CODE_NO_DESKTOP_SESSION,
        ls.R_DISPLAY_REFUSED.format(why=desktop_peer.REFUSED_SANDBOXED),
    )


def test_a_refused_compositor_with_no_display_says_no_desktop_display_was_used(
    host: Host, listeners: Listeners
) -> None:
    # The user manager names a compositor this backend cannot place, and no X server
    # of this user runs: the refusal names no X11 display it never found.
    listeners.wayland["wayland-0"] = (SANDBOXED_PID, OWN_UID)
    listeners.relations[SANDBOXED_PID] = None
    env = xd.session_env(
        {"PATH": "/usr/bin"},
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
        home=str(host.home),
        socket_dir=str(host.sockets),
        dcv_dir=str(host.dcv),
        user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-0"},
    )
    assert isinstance(env, desktop_session.DiscoveredEnv)
    assert env.display_refused == desktop_peer.REFUSED_UNKNOWN
    verdict = ls.classify(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
    )
    assert (verdict.code, verdict.reason) == (
        ls.CODE_NO_DESKTOP_SESSION,
        ls.R_DISPLAY_REFUSED.format(why=desktop_peer.REFUSED_UNKNOWN),
    )
    assert "X11" not in verdict.reason and "WAYLAND_DISPLAY" in verdict.reason


def test_a_display_that_accepts_no_connection_is_no_refusal_to_name(
    host: Host, listeners: Listeners, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        desktop_peer, "x_display_refusal", lambda *_a, **_kw: desktop_peer.REFUSED_UNREACHABLE
    )
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    base = {"PATH": "/usr/bin"}
    env = _session_env(host, base)
    assert env is base
    assert desktop_session.env_facts(env).display_refused == ""


@pytest.mark.parametrize(
    "relation",
    [
        platform_compat.UserNamespaceRelation.SAME,
        platform_compat.UserNamespaceRelation.OUTSIDE,
        platform_compat.UserNamespaceRelation.SAME_MAP,
    ],
)
def test_a_display_in_this_namespace_or_outside_it_is_used(
    host: Host, listeners: Listeners, relation: platform_compat.UserNamespaceRelation
) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    listeners.x[1] = (900, OWN_UID)
    listeners.relations[900] = relation
    assert host.discover() == {"DISPLAY": ":1"}
    assert host.discover(user_manager=lambda: {"DISPLAY": ":1"}) == {"DISPLAY": ":1"}


def test_another_users_display_is_used_with_no_namespace_read(
    host: Host, listeners: Listeners, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unread(_sock: object, pid: int) -> None:
        pytest.fail("another user's listener had its namespace read")

    monkeypatch.setattr(unix_listener, "namespace_relation", unread)
    listeners.x[0] = (700, 0)
    found = host.discover(user_manager=lambda: {"DISPLAY": ":0"})
    assert found == {"DISPLAY": ":0"}


def test_a_network_display_from_the_user_manager_is_never_dialled(
    host: Host, listeners: Listeners
) -> None:
    assert host.discover(user_manager=lambda: {"DISPLAY": "localhost:10"}) == {
        "DISPLAY": "localhost:10"
    }
    assert listeners.asked == []


def test_a_wayland_display_the_sandbox_started_is_left_out(
    host: Host, listeners: Listeners
) -> None:
    host.process(900, ["/usr/bin/Xwayland", ":0", "-rootless"])
    host.socket(0)
    listeners.wayland["wayland-1"] = (SANDBOXED_PID, OWN_UID)
    listeners.relations[SANDBOXED_PID] = platform_compat.UserNamespaceRelation.DESCENDANT
    runtime = str(host.root / "runtime")
    found = host.discover(
        {"XDG_RUNTIME_DIR": runtime}, user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-1"}
    )
    assert found == {"DISPLAY": ":0"}
    assert listeners.asked == [posixpath.join(runtime, "wayland-1"), 0]


def test_the_user_managers_answer_is_used_first(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    managed = _cookie_file(host.root / "run" / "gdm" / "Xauthority", 0)
    scans: list[object] = []
    real = ls.server_argvs
    monkeypatch.setattr(ls, "server_argvs", lambda *a, **kw: scans.append(a) or real(*a, **kw))
    found = host.discover(user_manager=lambda: {"DISPLAY": ":0", "XAUTHORITY": managed})
    assert found == {"DISPLAY": ":0", "XAUTHORITY": managed}
    # The manager named the display and its cookie, so /proc was never scanned.
    assert scans == []


def test_a_wayland_display_from_the_user_manager_is_carried(
    host: Host, listeners: Listeners
) -> None:
    host.process(900, ["/usr/bin/Xwayland", ":0", "-rootless"])
    host.socket(0)
    found = host.discover(user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-0"})
    path, _number = listeners.asked
    assert found == {
        "WAYLAND_DISPLAY": "wayland-0",
        "XDG_RUNTIME_DIR": posixpath.dirname(path),
        "DISPLAY": ":0",
    }


def test_a_wayland_display_alone_from_the_user_manager_is_route_wa(
    host: Host, listeners: Listeners
) -> None:
    # No X server of this user: the Wayland desktop itself is found, read through
    # accessibility alone, and no DISPLAY is made up for it.
    found = host.discover(user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-0"})
    (path,) = listeners.asked
    assert found == {"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": posixpath.dirname(path)}
    assert ls.env_route(found) == ls.ROUTE_WA


def test_the_runtime_dir_a_wayland_name_was_found_in_is_carried_with_it(
    host: Host, listeners: Listeners
) -> None:
    # The environment names no runtime directory: the one the compositor was checked
    # in goes on the overlay, so a client resolving the name reaches the same socket.
    found = host.discover({"PATH": "/usr/bin"}, user_manager=lambda: {"WAYLAND_DISPLAY": "w-1"})
    (path,) = listeners.asked
    assert posixpath.join(found["XDG_RUNTIME_DIR"], found["WAYLAND_DISPLAY"]) == path


def test_an_explicit_runtime_dir_is_where_the_name_is_checked_and_is_never_overlaid(
    host: Host, listeners: Listeners
) -> None:
    runtime = str(host.root / "runtime")
    found = host.discover(
        {"XDG_RUNTIME_DIR": runtime}, user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-0"}
    )
    assert found == {"WAYLAND_DISPLAY": "wayland-0"}
    assert listeners.asked == [posixpath.join(runtime, "wayland-0")]


class _WindowsPathsOs:
    """This host's ``os`` as a module reads it on Windows, where ``os.path`` is ``ntpath``."""

    path = ntpath

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)


def test_a_host_that_joins_paths_with_a_backslash_checks_the_same_socket(
    host: Host, listeners: Listeners, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The runtime directory and the name are Linux's: a host whose own path rules are
    # Windows' checks the socket ``linux_session`` later reads, never a spelling of its own.
    monkeypatch.setattr(xd, "os", _WindowsPathsOs())
    found = host.discover(
        {"XDG_RUNTIME_DIR": "/run/user/1000"},
        user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-0"},
    )
    assert found == {"WAYLAND_DISPLAY": "wayland-0"}
    assert listeners.asked == ["/run/user/1000/wayland-0"]


def test_a_refused_wayland_name_carries_no_runtime_dir(host: Host, listeners: Listeners) -> None:
    listeners.wayland["wayland-0"] = (SANDBOXED_PID, OWN_UID)
    listeners.relations[SANDBOXED_PID] = platform_compat.UserNamespaceRelation.DESCENDANT
    assert host.discover(user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-0"}) == {}


@pytest.mark.parametrize(
    ("manager", "found"),
    [
        ({"DISPLAY": ":1"}, {"DISPLAY": ":1"}),
        ({"WAYLAND_DISPLAY": "wayland-0"}, {"WAYLAND_DISPLAY": "wayland-0"}),
    ],
    ids=["its-display", "its-compositor"],
)
def test_the_user_managers_desktop_name_comes_with_its_own_display_or_compositor(
    host: Host, manager: dict[str, str], found: dict[str, str]
) -> None:
    runtime = {"XDG_RUNTIME_DIR": str(host.root / "runtime")}
    plasma = {**manager, "XDG_CURRENT_DESKTOP": "KDE", "KDE_SESSION_VERSION": "6"}
    # The Plasma version comes with the name: xdg-open's KDE opener needs both.
    overlay = host.discover(runtime, user_manager=lambda: plasma)
    assert overlay == {**found, "XDG_CURRENT_DESKTOP": "KDE", "KDE_SESSION_VERSION": "6"}
    assert host.discover(
        runtime, user_manager=lambda: {**manager, "XDG_CURRENT_DESKTOP": "GNOME"}
    ) == ({**found, "XDG_CURRENT_DESKTOP": "GNOME"})
    # The gateway's own name stays as it is, and takes no version from another desktop.
    mine = {**runtime, "XDG_CURRENT_DESKTOP": "GNOME"}
    assert host.discover(mine, user_manager=lambda: plasma) == found
    # A version the gateway has already is kept.
    assert host.discover({**runtime, "KDE_SESSION_VERSION": "5"}, user_manager=lambda: plasma) == (
        {**found, "XDG_CURRENT_DESKTOP": "KDE"}
    )


def test_a_display_the_scan_found_takes_no_desktop_name_from_the_user_manager(
    host: Host, listeners: Listeners
) -> None:
    host.process(901, ["Xorg", ":0"])
    host.socket(0)
    listeners.x[1] = (SANDBOXED_PID, OWN_UID)
    listeners.relations[SANDBOXED_PID] = platform_compat.UserNamespaceRelation.DESCENDANT
    manager = {"DISPLAY": ":1", "XDG_CURRENT_DESKTOP": "GNOME"}
    assert host.discover(user_manager=lambda: manager) == {"DISPLAY": ":0"}


@pytest.mark.parametrize("route", ["x", "wa"])
def test_a_service_keeps_a_desktop_check_per_desktop_the_user_manager_names(
    host: Host, listeners: Listeners, tmp_path: Path, route: str
) -> None:
    # A gateway started as a service, once on GNOME and once on KDE: the same uid,
    # display (or compositor socket name) and version.
    session = {"DISPLAY": ":1"} if route == "x" else {"WAYLAND_DISPLAY": "wayland-0"}
    listeners.compositors["wayland-0"] = "kc-compositor"
    runtime = {"XDG_RUNTIME_DIR": str(host.root / "runtime")}
    identities = []
    for desktop in ("GNOME", "KDE"):
        manager = functools.partial(dict, session, XDG_CURRENT_DESKTOP=desktop)
        found = host.discover(runtime, user_manager=manager)
        with FakeXServer(display=FakeDisplay()) as server:
            info = ls.setup_session_info(
                {**runtime, **found},
                clock=_clock,
                proc_root=str(host.proc),
                uid=OWN_UID,
                open_display=_opener(server, tmp_path / "home"),
                bus_state=lambda env, **_kw: REACHABLE,
            )
        assert info.supported and dict(info.check_identity)["route"] == route
        identities.append(info.check_identity)
    gnome, kde = identities
    assert dict(gnome)["desktop"] == "GNOME" and dict(kde)["desktop"] == "KDE"
    assert gnome != kde


def test_a_user_manager_that_raises_falls_back_to_the_scan(host: Host) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)

    def broken() -> dict[str, str]:
        raise RuntimeError("no manager")

    assert host.discover(user_manager=broken) == {"DISPLAY": ":1"}


def test_a_scan_that_did_not_finish_finds_nothing(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)
    assert host.discover() == {}


def test_a_scan_that_did_not_finish_is_named_instead_of_an_unset_display(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The display the scan never reached would otherwise read as DISPLAY not set.
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)
    base = {"PATH": "/usr/bin"}
    env = _session_env(host, base)
    assert env == base
    assert isinstance(env, desktop_session.DiscoveredEnv)
    assert env.search_cut and env.display_refused == ""
    verdict = ls.classify(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
    )
    assert (verdict.code, verdict.reason) == (ls.CODE_NO_DESKTOP_SESSION, ls.R_DISPLAY_SEARCH_CUT)


def _manager_session_env(host: Host, manager: Callable[[], dict[str, str]]) -> Mapping[str, str]:
    return xd.session_env(
        {"PATH": "/usr/bin"},
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
        home=str(host.home),
        socket_dir=str(host.sockets),
        dcv_dir=str(host.dcv),
        user_manager=manager,
    )


def test_a_cookie_search_whose_scan_did_not_finish_says_so(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The user manager names the display, and only the -auth file on the X server's
    # command line holds its cookie: the scan that finds that file stopped first.
    auth = _cookie_file(host.root / "gdm" / "Xauthority", 0)
    host.process(900, ["Xorg", ":0", "-auth", auth])
    host.socket(0)
    manager = functools.partial(dict, DISPLAY=":0")
    assert host.discover(user_manager=manager) == {"DISPLAY": ":0", "XAUTHORITY": auth}
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)
    stopped: list[bool] = []
    assert host.discover(user_manager=manager, stopped=stopped) == {"DISPLAY": ":0"}
    assert stopped == [True]
    env = _manager_session_env(host, manager)
    assert env == {"PATH": "/usr/bin", "DISPLAY": ":0"}
    assert isinstance(env, desktop_session.DiscoveredEnv) and env.cookie_search_cut
    assert not env.search_cut and env.display_refused == ""


def test_a_dcv_directory_past_its_entry_cap_is_named_when_the_server_refuses(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The directory lists more entries than one read takes, so its session's cookie
    # may be one never read, and the refusal says the search did not finish.
    for index in range(4):
        (host.dcv / f"pad-{index}").parent.mkdir(parents=True, exist_ok=True)
        (host.dcv / f"pad-{index}").write_bytes(b"")
    host.process(900, ["/usr/bin/Xdcv", ":1"])
    host.socket(1)
    stopped: list[bool] = []
    assert host.discover(stopped=stopped) == {"DISPLAY": ":1"} and stopped == []
    monkeypatch.setattr(xd, "MAX_DCV_ENTRIES", 3)
    assert host.discover(stopped=stopped) == {"DISPLAY": ":1"} and stopped == [True]
    env = _manager_session_env(host, dict)
    assert isinstance(env, desktop_session.DiscoveredEnv) and env.cookie_search_cut
    with FakeXServer(display=FakeDisplay(), expect_cookie=COOKIE) as server:
        verdict = _classify(host, env, server)
    assert verdict.code == ls.CODE_NO_DESKTOP_SESSION
    assert verdict.reason.startswith("the X server for DISPLAY :1 refused the connection (")
    assert verdict.reason.endswith(ls.R_AUTH_SEARCH_CUT.split("{reason}")[1]), verdict.reason


def test_a_cookie_search_that_did_not_finish_says_nothing_once_a_file_holds_one(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _cookie_file(host.home / ".Xauthority", 0)
    host.process(900, ["Xorg", ":0"])
    host.socket(0)
    monkeypatch.setattr(xd, "MAX_DCV_ENTRIES", 0)
    (host.dcv / "pad").parent.mkdir(parents=True, exist_ok=True)
    (host.dcv / "pad").write_bytes(b"")
    stopped: list[bool] = []
    found = host.discover(user_manager=functools.partial(dict, DISPLAY=":0"), stopped=stopped)
    assert found == {"DISPLAY": ":0", "XAUTHORITY": home} and stopped == []


def test_a_wayland_desktop_whose_x_server_search_did_not_finish_says_x_apps_may_be_missing(
    host: Host, monkeypatch: pytest.MonkeyPatch, listeners: Listeners
) -> None:
    # Route wa still reads the Wayland desktop, but an Xwayland the scan never reached
    # would have added the X apps that publish no tree, so setup names the cut.
    host.process(900, ["/usr/bin/Xwayland", ":0", "-rootless"])
    host.socket(0)
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)
    env = _manager_session_env(host, functools.partial(dict, WAYLAND_DISPLAY="wayland-0"))
    assert env["WAYLAND_DISPLAY"] == "wayland-0" and "DISPLAY" not in env
    assert isinstance(env, desktop_session.DiscoveredEnv) and env.search_cut
    info = ls.setup_session_info(
        env,
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
        bus_state=lambda env, **_kw: REACHABLE,
    )
    assert info.supported and ls.LIMIT_X_SEARCH_CUT in info.limitations


@pytest.mark.parametrize("compositor", [True, False])
def test_the_x_server_search_leaves_time_to_try_a_known_compositor(
    host: Host, monkeypatch: pytest.MonkeyPatch, listeners: Listeners, compositor: bool
) -> None:
    # Each process of another user costs 30% of the time.
    clock = ManualClock()
    deadline = clock.monotonic() + 10
    for pid in (900, 901, 902, 903):
        host.process(pid, ["sleep"], uid=OTHER_UID)

    def owner(_entry: Any) -> int:
        clock.advance(3)
        return OTHER_UID

    monkeypatch.setattr(ls, "_process_uid", owner)
    manager = functools.partial(dict, WAYLAND_DISPLAY="wayland-0") if compositor else dict
    where: dict[str, Any] = dict(proc_root=str(host.proc), uid=OWN_UID)
    env = xd.session_env(
        {"PATH": "/usr/bin"},
        deadline=deadline,  # flake-ok: a deadline on the manual clock, never a real wait
        clock=clock.monotonic,
        home=str(host.home),
        socket_dir=str(host.sockets),
        dcv_dir=str(host.dcv),
        user_manager=manager,
        **where,
    )
    # With no compositor to try, the search has all of the time and reaches its end.
    assert getattr(env, "search_cut", False) is compositor
    asked: list[float] = []

    def bus(_env: Any, *, deadline: float, **_kw: Any) -> Any:
        asked.append(deadline - clock.monotonic())
        return REACHABLE

    verdict = ls.classify(
        env,
        deadline=deadline,  # flake-ok: a deadline on the manual clock, never a real wait
        clock=clock.monotonic,
        bus_state=bus,
        **where,
    )
    assert verdict.supported is compositor
    assert [left > 0 for left in asked] == [True] * compositor


def test_a_finished_scan_that_found_nothing_still_says_display_is_not_set(host: Host) -> None:
    base = {"PATH": "/usr/bin"}
    env = _session_env(host, base)
    assert env == base and not isinstance(env, desktop_session.DiscoveredEnv)


def test_a_spent_deadline_finds_nothing(host: Host) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    found = xd.discover(
        {},
        deadline=0.0,
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
        socket_dir=str(host.sockets),
        dcv_dir="",
        user_manager=_no_manager,
    )
    assert found == {}


# ---------------------------------------------------------------------------
# Which cookie
# ---------------------------------------------------------------------------


def test_auth_is_read_only_from_a_process_of_this_user(host: Host) -> None:
    other = _cookie_file(host.root / "other" / "auth", 0)
    host.process(700, ["Xorg", ":0", "-auth", other], uid=OTHER_UID)
    host.socket(0)
    found = host.discover(user_manager=lambda: {"DISPLAY": ":0"})
    assert found == {"DISPLAY": ":0"}


def test_the_auth_file_of_this_users_server_is_used(host: Host) -> None:
    auth = _cookie_file(host.root / "xvfb-run" / "Xauthority", 1)
    host.process(900, ["Xvfb", ":1", "-screen", "0", "800x600x24", "-auth", auth])
    host.socket(1)
    assert host.discover() == {"DISPLAY": ":1", "XAUTHORITY": auth}


def test_a_relative_auth_file_is_not_used(host: Host) -> None:
    host.process(900, ["Xvfb", ":1", "-auth", "Xauthority"])
    host.socket(1)
    assert host.discover() == {"DISPLAY": ":1"}


def test_the_dcv_cookie_is_used(host: Host) -> None:
    _cookie_file(host.dcv / "other-session.xauth", 2)
    session = _cookie_file(host.dcv / "my-session.xauth", 1)
    _cookie_file(host.home / ".Xauthority", 1)
    host.process(900, ["/usr/bin/Xdcv", ":1"])
    host.socket(1)
    assert host.discover() == {"DISPLAY": ":1", "XAUTHORITY": session}


def test_the_dcv_directory_is_read_only_up_to_its_entry_cap(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ten session files hold no cookie for :1, so each one read is tried; the cap
    # stops the directory read after three entries whichever order it yields them.
    for index in range(10):
        _cookie_file(host.dcv / f"s{index}.xauth", 9)
    host.process(900, ["/usr/bin/Xdcv", ":1"])
    host.socket(1)
    monkeypatch.setattr(xd, "MAX_DCV_ENTRIES", 3)
    tried: list[str] = []
    real = xw.read_cookie

    def counting(env: Mapping[str, str], **kw: Any) -> xw.XAuthCookie | None:
        tried.append(env["XAUTHORITY"])
        return real(env, **kw)

    monkeypatch.setattr(xw, "read_cookie", counting)
    assert host.discover() == {"DISPLAY": ":1"}
    assert len([path for path in tried if path.startswith(str(host.dcv))]) == 3


def test_a_file_with_no_cookie_for_the_display_is_passed_over(host: Host) -> None:
    gateway = _cookie_file(host.root / "gateway" / "Xauthority", 5)
    home = _cookie_file(host.home / ".Xauthority", 1)
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    found = host.discover({"XAUTHORITY": gateway})
    assert found == {"DISPLAY": ":1", "XAUTHORITY": home}


@pytest.mark.parametrize("skip", range(5))
def test_the_cookie_files_are_tried_in_d2_order(host: Host, skip: int) -> None:
    # Five files hold the cookie; with the first *skip* of them holding none, the
    # next one is chosen.
    paths = [
        host.root / "env" / "Xauthority",
        host.root / "manager" / "Xauthority",
        host.dcv / "s.xauth",
        host.home / ".Xauthority",
        host.root / "server" / "auth",
    ]
    for index, path in enumerate(paths):
        _cookie_file(path, 1 if index >= skip else 9)
    host.process(900, ["Xvfb", ":1", "-auth", str(paths[4])])
    host.socket(1)
    found = host.discover(
        {"XAUTHORITY": str(paths[0])},
        user_manager=lambda: {"DISPLAY": ":1", "XAUTHORITY": str(paths[1])},
    )
    assert found == {"DISPLAY": ":1", "XAUTHORITY": str(paths[skip])}


def test_no_file_holding_a_cookie_leaves_no_xauthority(host: Host) -> None:
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    assert host.discover() == {"DISPLAY": ":1"}


# ---------------------------------------------------------------------------
# The environment it is asked for, and the routes a found display gets
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env", [{"DISPLAY": ":0"}, {"WAYLAND_DISPLAY": "wayland-0"}, {"DISPLAY": "remote:0"}]
)
def test_an_environment_that_names_a_display_server_is_used_as_it_is(
    env: dict[str, str],
) -> None:
    def never() -> dict[str, str]:
        pytest.fail("the user manager was asked")

    found = xd.session_env(
        env,
        deadline=1e9,  # flake-ok: never waited on, the environment names a display
        user_manager=never,
    )
    assert found is env


def test_a_tcp_display_in_the_environment_gets_the_tcp_refusal() -> None:
    env = xd.session_env(
        {"DISPLAY": "localhost:10.0"},
        deadline=1e9,  # flake-ok: never waited on, the environment names a display
    )
    verdict = ls.classify(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root="/nonexistent",
        uid=None,
    )
    assert (verdict.code, verdict.reason) == (
        ls.CODE_UNSUPPORTED_SESSION,
        ls.R_TCP.format(display="localhost:10.0"),
    )


def test_a_tcp_display_the_user_manager_names_gets_the_tcp_refusal(host: Host) -> None:
    found = host.discover(user_manager=lambda: {"DISPLAY": "localhost:10"})
    assert found == {"DISPLAY": "localhost:10"}
    verdict = ls.classify(
        found,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=None,
    )
    assert (verdict.code, verdict.reason) == (
        ls.CODE_UNSUPPORTED_SESSION,
        ls.R_TCP.format(display="localhost:10"),
    )


def _classify(host: Host, env: Mapping[str, str], server: FakeXServer) -> ls.SessionVerdict:
    return ls.classify(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
        open_display=_opener(server, host.home),
        bus_state=lambda env, **_kw: REACHABLE,
    )


def test_a_unit_started_gateway_finds_its_x_display_and_authenticates(host: Host) -> None:
    auth = _cookie_file(host.root / "xvfb-run" / "Xauthority", 1)
    host.process(900, ["Xvfb", ":1", "-auth", auth])
    host.socket(1)
    base = {"PATH": "/usr/bin", "XDG_RUNTIME_DIR": "/run/user/1000"}
    env = xd.session_env(
        base,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=str(host.proc),
        uid=OWN_UID,
        home=str(host.home),
        socket_dir=str(host.sockets),
        dcv_dir=str(host.dcv),
        user_manager=_no_manager,
    )
    assert env == {**base, "DISPLAY": ":1", "XAUTHORITY": auth}
    assert base == {"PATH": "/usr/bin", "XDG_RUNTIME_DIR": "/run/user/1000"}
    with FakeXServer(display=FakeDisplay(), expect_cookie=COOKIE) as server:
        verdict = _classify(host, env, server)
        sent = server.setup_request
    assert (verdict.supported, verdict.route) == (True, ls.ROUTE_X)
    assert sent is not None and sent.auth_data == COOKIE


def test_without_the_found_cookie_the_server_refuses(host: Host) -> None:
    # The control for the test above: the same server refuses a connection with no
    # cookie, so its pass is the cookie's doing.
    host.process(900, ["Xvfb", ":1"])
    host.socket(1)
    env = host.discover()
    with FakeXServer(display=FakeDisplay(), expect_cookie=COOKIE) as server:
        verdict = _classify(host, env, server)
    assert verdict.code == ls.CODE_NO_DESKTOP_SESSION
    assert "refused the connection (Authorization required" in verdict.reason


def test_a_discovered_xwayland_display_gets_route_wx(host: Host) -> None:
    auth = _cookie_file(host.root / "run" / ".mutter-Xwaylandauth.ABC123", 0)
    host.process(900, ["/usr/bin/Xwayland", ":0", "-rootless", "-auth", auth, "-displayfd", "6"])
    host.socket(0)
    env = host.discover()
    assert env == {"DISPLAY": ":0", "XAUTHORITY": auth}
    # The server answers no XWAYLAND query, as Xwayland 22.1 does not: the /proc
    # scan alone shows it is Xwayland.
    with FakeXServer(display=FakeDisplay(xwayland=False), expect_cookie=COOKIE) as server:
        verdict = _classify(host, env, server)
    assert (verdict.supported, verdict.route) == (True, ls.ROUTE_WX)
    caps = ls.capabilities(verdict)
    assert caps["background_input"] is False
    assert caps["foreground_input"] is False


def test_a_discovered_wayland_session_connects_as_route_wx(host: Host) -> None:
    host.process(900, ["/usr/bin/Xwayland", ":0", "-rootless"])
    host.socket(0)
    env = host.discover(user_manager=lambda: {"WAYLAND_DISPLAY": "wayland-0"})
    assert ls.env_route(env) == ls.ROUTE_WX
    with FakeXServer(display=FakeDisplay()) as server:
        with ls.connect(
            env,
            deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
            clock=_clock,
            proc_root=str(host.proc),
            uid=OWN_UID,
            open_display=_opener(server, host.home),
        ) as sess:
            assert sess.route == ls.ROUTE_WX


# ---------------------------------------------------------------------------
# The process environment and the log
# ---------------------------------------------------------------------------


@pytest.fixture
def service_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    """``os.environ`` as a systemd unit leaves it: no session variable at all.

    The gateway runs as :data:`OWN_UID` on every OS, so a listener the planted
    namespaces place is judged against a POSIX uid.
    """
    for name in SESSION_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: OWN_UID)


@pytest.mark.usefixtures("service_environ")
def test_the_driver_hands_the_found_display_on_and_writes_no_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    managed = _cookie_file(tmp_path / "gdm" / "Xauthority", 1)
    monkeypatch.setattr(
        platform_compat,
        "_user_manager_desktop_session",
        lambda: {"DISPLAY": ":1", "XAUTHORITY": managed},
    )
    seen: list[Mapping[str, str]] = []

    def classify(env: Mapping[str, str], **_kw: Any) -> ls.SessionVerdict:
        seen.append(env)
        return ls.SessionVerdict(supported=True, code="", kind="x11", reason="")

    before = dict(os.environ)
    status = LinuxBackend(classify=classify, proc_root=str(tmp_path / "proc")).status()
    assert dict(os.environ) == before
    assert status.supported
    assert [(env.get("DISPLAY"), env.get("XAUTHORITY")) for env in seen] == [(":1", managed)]
    assert "DISPLAY" not in os.environ


@pytest.mark.usefixtures("service_environ")
def test_an_injected_environment_is_never_searched(monkeypatch: pytest.MonkeyPatch) -> None:
    def never() -> dict[str, str]:
        pytest.fail("the user manager was asked for an injected environment")

    monkeypatch.setattr(platform_compat, "_user_manager_desktop_session", never)
    seen: list[Mapping[str, str]] = []

    def classify(env: Mapping[str, str], **_kw: Any) -> ls.SessionVerdict:
        seen.append(env)
        return ls.SessionVerdict(supported=False, code="", kind="none", reason="none")

    LinuxBackend(env={}, classify=classify).status()
    assert seen == [{}]


@pytest.mark.usefixtures("service_environ")
def test_setup_reads_the_found_display_and_writes_no_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    managed = _cookie_file(tmp_path / "gdm" / "Xauthority", 1)
    monkeypatch.setattr(
        platform_compat,
        "_user_manager_desktop_session",
        lambda: {"DISPLAY": ":1", "XAUTHORITY": managed},
    )
    before = dict(os.environ)
    with FakeXServer(display=FakeDisplay(), expect_cookie=COOKIE) as server:
        info = ls.setup_session_info(
            clock=_clock,
            proc_root=str(proc),
            uid=None,
            open_display=_opener(server, tmp_path / "home"),
            bus_state=lambda env, **_kw: REACHABLE,
        )
    assert dict(os.environ) == before
    assert (info.supported, info.detail) == (True, "X11 display :1 (Fake X Server)")


def test_the_cookie_never_reaches_the_log(
    host: Host, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = _cookie_file(host.root / "xvfb-run" / "Xauthority", 1)
    host.process(900, ["Xvfb", ":1", "-auth", auth])
    host.socket(1)
    caplog.set_level(logging.DEBUG)
    env = host.discover()
    with FakeXServer(display=FakeDisplay(), expect_cookie=COOKIE) as server:
        assert _classify(host, env, server).supported
    # A failing manager and a scan that stops both log, and neither names the cookie.
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)

    def broken() -> dict[str, str]:
        raise RuntimeError(COOKIE.hex())

    host.discover(user_manager=broken)
    assert caplog.records, "nothing was logged, so this test proved nothing"
    for shown in (COOKIE.hex(), repr(COOKIE), COOKIE.decode("latin-1")):
        assert shown not in caplog.text
    assert all(COOKIE.hex() not in value for value in env.values())
