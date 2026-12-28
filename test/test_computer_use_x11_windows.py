"""Tests for the X11 window list, owner proof and stacking (``computer_use/x11_windows.py``).

Every test runs the real :class:`~kiro_crew.computer_use.x11_wire.X11Connection`
against the fake X server over ``socket.socketpair()``, with a frozen clock and
a far deadline, so no outcome depends on the runner's speed. The /proc tree the
owner rule reads is written under ``tmp_path``.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import Callable

import pytest
from computer_use_x11_fake import (
    DEFAULT_RID_BASE,
    DEFAULT_XRES_OPCODE,
    FakeDisplay,
    FakeRequest,
    FakeXServer,
)
from computer_use_x11_fake import connect_fake as _connect
from computer_use_x11_fake import error as x11_error

from kiro_crew.computer_use import x11_windows as xwin
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.x11_windows import OwnerUnprovable, X11Window

OWN_PID = 4242
HOST = "kc-test-host"

# Client bases: the window manager, two apps, and a third app. Kiro Crew's own
# connection is DEFAULT_RID_BASE (0xa00000).
WM = 0x00200000
CALC = 0x00600002
CALC_CHILD = 0x00600004
CALC_POPUP = 0x00600006
FIXTURE = 0x00800002
OTHER = 0x00C00002
CALC_PID = 3101
FIXTURE_PID = 3202
OTHER_PID = 3303
CALC_CLASS = ("gnome-calculator", "Gnome-calculator")


def _proc(tmp_path: Path, *entries: tuple[int, str, str]) -> str:
    """A /proc tree: ``(pid, comm, NSpid field)`` per process."""
    root = tmp_path / "proc"
    for pid, comm, nspid in entries:
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "comm").write_text(comm + "\n", encoding="utf-8")
        status = f"Name:\t{comm}\nUmask:\t0022\nPid:\t{pid}\n"
        if nspid:
            status += f"NSpid:\t{nspid}\n"
        (d / "status").write_text(status + "Threads:\t4\n", encoding="utf-8")
    root.mkdir(exist_ok=True)
    return str(root)


def _default_proc(tmp_path: Path) -> str:
    return _proc(
        tmp_path,
        (CALC_PID, "gnome-calculato", str(CALC_PID)),
        (FIXTURE_PID, "python3", str(FIXTURE_PID)),
        (OTHER_PID, "xterm", str(OTHER_PID)),
    )


def _app(
    d: FakeDisplay,
    xid: int,
    pid: int,
    *,
    title: str | None = "Calculator",
    wm_class: tuple[str, str] | None = CALC_CLASS,
    net_wm_pid: int | None = None,
    **attrs: object,
) -> None:
    d.add_window(xid, net_wm_name=title, wm_class=wm_class, net_wm_pid=net_wm_pid, **attrs)
    d.set_client_pids(xid, pid)


def _list(conn: xw.X11Connection, proc_root: str, **kwargs: object) -> tuple[X11Window, ...]:
    kwargs.setdefault("flatpak_id", lambda pid: "")
    kwargs.setdefault("hostname", HOST)
    return xwin.list_windows(
        conn, xres_opcode=DEFAULT_XRES_OPCODE, proc_root=proc_root, **kwargs  # type: ignore[arg-type]
    )


def _listed(d: FakeDisplay, proc_root: str, **kwargs: object) -> tuple[X11Window, ...]:
    with FakeXServer(display=d) as server, _connect(server) as conn:
        return _list(conn, proc_root, **kwargs)


def _ids(windows: tuple[X11Window, ...]) -> list[int]:
    return [w.xid for w in windows]


# Sources and ordering.


def test_with_no_window_manager_the_root_children_that_are_app_windows_are_listed(
    tmp_path: Path,
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID, x=10, y=20, width=360, height=400)
    _app(d, 0x00600010, CALC_PID, title="leader", map_state=xw.MAP_UNMAPPED)
    _app(d, 0x00700002, CALC_PID, title="menu", override_redirect=True)
    _app(d, 0x00700004, CALC_PID, title="input", klass=xw.CLASS_INPUT_ONLY)
    _app(d, 0x00700006, CALC_PID, title="no class", wm_class=None)
    _app(d, FIXTURE, FIXTURE_PID, title="KC Text Fixture", wm_class=("textfixture", "Textfixture"))

    windows = _listed(d, _default_proc(tmp_path), flatpak_id=lambda pid: f"flat-{pid}")

    assert _ids(windows) == [FIXTURE, CALC]
    fixture, calc = windows
    assert calc == X11Window(
        xid=CALC,
        frame=CALC,
        pid=CALC_PID,
        title="Calculator",
        wm_instance="gnome-calculator",
        wm_class="Gnome-calculator",
        comm="gnome-calculato",
        exe_name="",
        flatpak_id=f"flat-{CALC_PID}",
        bounds=(10, 20, 360, 400),
        viewable=True,
        hidden=False,
        stack_index=1,
    )
    assert (fixture.stack_index, fixture.title, fixture.comm) == (0, "KC Text Fixture", "python3")


def _framed(
    d: FakeDisplay,
    frame: int,
    client: int,
    pid: int,
    *,
    x: int,
    y: int,
    title: str = "Calculator",
    **attrs: object,
) -> None:
    """A window manager frame on the root holding one client, as reparenting WMs do."""
    d.add_window(frame, x=x, y=y, width=368, height=430, border_width=1)
    d.add_window(
        client,
        parent=frame,
        x=4,
        y=24,
        width=360,
        height=400,
        net_wm_name=title,
        wm_class=CALC_CLASS,
        **attrs,
    )
    d.set_client_pids(client, pid)


def test_the_stacking_list_gives_the_order_and_each_window_names_its_frame(
    tmp_path: Path,
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _framed(d, WM | 1, CALC, CALC_PID, x=100, y=50)
    _framed(d, WM | 3, FIXTURE, FIXTURE_PID, x=300, y=80, title="Fixture")
    # The tree puts the fixture's frame on top; the window manager's list,
    # bottom to top, puts the calculator on top. The list wins.
    d.set_property(d.root, "_NET_CLIENT_LIST_STACKING", "WINDOW", 32, [FIXTURE, CALC])
    d.set_property(d.root, "_NET_CLIENT_LIST", "WINDOW", 32, [FIXTURE, CALC])

    windows = _listed(d, _default_proc(tmp_path))

    assert _ids(windows) == [CALC, FIXTURE]
    assert [w.frame for w in windows] == [WM | 1, WM | 3]
    # Root position of the client's inside: frame (100, 50) plus its border,
    # plus the client's place inside the frame.
    assert windows[0].bounds == (105, 75, 360, 400)


def test_the_client_list_is_ordered_by_where_each_frame_sits_in_the_root_tree(
    tmp_path: Path,
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _framed(d, WM | 3, FIXTURE, FIXTURE_PID, x=0, y=0)
    _framed(d, WM | 5, OTHER, OTHER_PID, x=0, y=0)
    _framed(d, WM | 1, CALC, CALC_PID, x=0, y=0)
    d.set_property(d.root, "_NET_CLIENT_LIST", "WINDOW", 32, [CALC, FIXTURE, OTHER])

    windows = _listed(d, _default_proc(tmp_path))

    assert _ids(windows) == [CALC, OTHER, FIXTURE]
    assert [w.stack_index for w in windows] == [0, 1, 2]


def test_an_empty_stacking_list_falls_back_to_the_client_list(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _framed(d, WM | 1, CALC, CALC_PID, x=0, y=0)
    d.set_property(d.root, "_NET_CLIENT_LIST_STACKING", "WINDOW", 32, [])
    d.set_property(d.root, "_NET_CLIENT_LIST", "WINDOW", 32, [CALC])

    assert _ids(_listed(d, _default_proc(tmp_path))) == [CALC]


def test_a_window_listed_twice_is_listed_once(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _framed(d, WM | 1, CALC, CALC_PID, x=0, y=0)
    d.set_property(d.root, "_NET_CLIENT_LIST_STACKING", "WINDOW", 32, [CALC, CALC])

    assert _ids(_listed(d, _default_proc(tmp_path))) == [CALC]


def test_a_managed_window_that_is_minimized_is_listed_as_hidden_and_not_viewable(
    tmp_path: Path,
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _framed(d, WM | 1, CALC, CALC_PID, x=0, y=0, map_state=xw.MAP_UNMAPPED)
    hidden = d.atom("_NET_WM_STATE_HIDDEN")
    d.set_property(CALC, "_NET_WM_STATE", "ATOM", 32, [d.atom("_NET_WM_STATE_ABOVE"), hidden])
    d.set_property(d.root, "_NET_CLIENT_LIST_STACKING", "WINDOW", 32, [CALC])

    (calc,) = _listed(d, _default_proc(tmp_path))

    assert (calc.viewable, calc.hidden) == (False, True)


# Window types and names.


@pytest.mark.parametrize(
    ("types", "listed"),
    [
        (None, True),
        (["_NET_WM_WINDOW_TYPE_NORMAL"], True),
        (["_NET_WM_WINDOW_TYPE_DIALOG"], True),
        (["_NET_WM_WINDOW_TYPE_UTILITY"], True),
        ([], True),
        (["_NET_WM_WINDOW_TYPE_DOCK"], False),
        (["_NET_WM_WINDOW_TYPE_DESKTOP"], False),
        (["_NET_WM_WINDOW_TYPE_NOTIFICATION"], False),
        # Only the first type counts, as EWMH orders them by preference.
        (["_KDE_NET_WM_WINDOW_TYPE_OVERRIDE", "_NET_WM_WINDOW_TYPE_NORMAL"], False),
    ],
)
def test_only_app_window_types_are_listed(
    tmp_path: Path, types: list[str] | None, listed: bool
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    if types is not None:
        d.set_property(CALC, "_NET_WM_WINDOW_TYPE", "ATOM", 32, [d.atom(t) for t in types])

    assert _ids(_listed(d, _default_proc(tmp_path))) == ([CALC] if listed else [])


def test_a_window_type_of_the_wrong_type_is_left_out(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    d.set_property(CALC, "_NET_WM_WINDOW_TYPE", "CARDINAL", 32, [1])

    assert _listed(d, _default_proc(tmp_path)) == ()


def _titled(d: FakeDisplay, xid: int, pid: int) -> None:
    d.add_window(xid, wm_class=CALC_CLASS)
    d.set_client_pids(xid, pid)


def test_the_title_is_net_wm_name_then_wm_name(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    windows = [0x00600002, 0x00600022, 0x00600042, 0x00600062, 0x00600082, 0x006000A2]
    for xid in windows:
        _titled(d, xid, CALC_PID)
    utf8 = "UTF8_STRING"
    d.set_property(windows[0], "_NET_WM_NAME", utf8, 8, "Rechner ✓".encode("utf-8"))
    d.set_property(windows[0], "WM_NAME", "STRING", 8, b"fallback")
    d.set_property(windows[1], "WM_NAME", "STRING", 8, "Café".encode("latin-1"))
    d.set_property(windows[2], "_NET_WM_NAME", utf8, 8, b"ab\xffcd")
    d.set_property(
        windows[3], "_NET_WM_NAME", utf8, 8, ("x" * (xwin.MAX_TITLE_CHARS + 90)).encode("ascii")
    )
    d.set_property(windows[4], "_NET_WM_NAME", utf8, 8, b"")
    d.set_property(windows[4], "WM_NAME", "STRING", 8, b"plain\0junk")

    titles = {w.xid: w.title for w in _listed(d, _default_proc(tmp_path))}

    assert titles == {
        windows[0]: "Rechner ✓",
        windows[1]: "Café",
        windows[2]: "ab�cd",
        windows[3]: "x" * xwin.MAX_TITLE_CHARS,
        windows[4]: "plain",
        windows[5]: "",
    }


def test_a_name_that_gives_no_text_is_not_read_and_one_that_is_absent_or_empty_is(
    tmp_path: Path,
) -> None:
    """A ``_NET_WM_NAME`` that is there and gives no text leaves the title unknown, and so
    does a ``WM_NAME`` that is there and gives no text where there is no ``_NET_WM_NAME``
    text, so the listing leaves the window out; a window with no name property, or whose
    only name property is an empty ``_NET_WM_NAME`` of type ``UTF8_STRING`` in format 8 or
    an empty ``WM_NAME`` in format 8, is untitled. A window whose only name property is an
    empty ``WM_NAME`` in format 16 is not read, nor is one whose empty ``_NET_WM_NAME`` in
    format 16 sits over a ``WM_NAME`` that gives text, while one whose ``_NET_WM_NAME``
    gives its text in full is read under that title over an empty ``WM_NAME`` in format
    32."""
    d = FakeDisplay(own_pid=OWN_PID)
    windows = [0x00600002 + 0x20 * at for at in range(13)]
    for xid in windows:
        _titled(d, xid, CALC_PID)
    utf8 = "UTF8_STRING"
    d.set_property(windows[1], "_NET_WM_NAME", utf8, 8, b"")
    d.set_property(windows[2], "_NET_WM_NAME", utf8, 8, b"\0Payroll")
    d.set_property(windows[3], "_NET_WM_NAME", "STRING", 8, b"Payroll")
    d.set_property(windows[4], "WM_NAME", "STRING", 32, [1, 2])
    d.set_property(windows[5], "_NET_WM_NAME", utf8, 8, b"\0Payroll")
    d.set_property(windows[5], "WM_NAME", "STRING", 8, b"Payroll")
    d.set_property(windows[6], "_NET_WM_NAME", utf8, 8, b"Pay\xffroll")
    d.set_property(windows[7], "WM_NAME", "STRING", 8, b"\0Payroll")
    d.set_property(windows[8], "_NET_WM_NAME", "STRING", 8, b"Payroll")
    d.set_property(windows[8], "WM_NAME", "STRING", 8, b"")
    d.set_property(windows[9], "WM_NAME", "STRING", 8, b"")
    d.set_property(windows[10], "WM_NAME", "STRING", 16, b"")
    d.set_property(windows[11], "_NET_WM_NAME", utf8, 16, b"")
    d.set_property(windows[11], "WM_NAME", "STRING", 8, b"Payroll")
    d.set_property(windows[12], "_NET_WM_NAME", utf8, 8, b"Payroll")
    d.set_property(windows[12], "WM_NAME", "STRING", 32, b"")

    read = {w.xid: (w.title, w.title_read) for w in _listed(d, _default_proc(tmp_path))}

    assert read == {
        windows[0]: ("", True),
        windows[1]: ("", True),
        windows[2]: ("", False),
        windows[3]: ("", False),
        windows[4]: ("", False),
        windows[5]: ("Payroll", False),
        windows[6]: ("Pay\ufffdroll", True),
        windows[7]: ("", False),
        windows[8]: ("", False),
        windows[9]: ("", True),
        windows[10]: ("", False),
        windows[11]: ("Payroll", False),
        windows[12]: ("Payroll", True),
    }


_NET_NAMES_THAT_GIVE_NO_TEXT = [
    ("UTF8_STRING", 8, b"\0Payroll"),
    ("STRING", 8, b"Payroll"),
    ("UTF8_STRING", 16, b"P\0a\0y\0r\0"),
    ("UTF8_STRING", 32, b"Payr"),
]
_NET_IDS = ["nul-first", "type-string", "format-16", "format-32"]


@pytest.mark.parametrize("net", _NET_NAMES_THAT_GIVE_NO_TEXT, ids=_NET_IDS)
def test_a_net_wm_name_that_gives_no_text_leaves_the_title_unread_whatever_wm_name_gives(
    tmp_path: Path, net: tuple[str, int, bytes]
) -> None:
    """A ``_NET_WM_NAME`` that is there and gives no text hides what the window calls
    itself, so the title is not read even when ``WM_NAME`` reads in full: the target
    policy would judge ``WM_NAME``'s text and never the word in the other property. The
    title kept is ``WM_NAME``'s, the one every other reader reads."""
    d = FakeDisplay(own_pid=OWN_PID)
    windows = [0x00600002 + 0x20 * at for at in range(4)]
    for xid in windows:
        _titled(d, xid, CALC_PID)
        d.set_property(xid, "_NET_WM_NAME", *net)
    d.set_property(windows[0], "WM_NAME", "STRING", 8, b"Safe")
    d.set_property(windows[2], "WM_NAME", "STRING", 8, b"")
    d.set_property(windows[3], "WM_NAME", "STRING", 16, b"S\0a\0")

    read = {w.xid: (w.title, w.title_read) for w in _listed(d, _default_proc(tmp_path))}

    assert read == {
        windows[0]: ("Safe", False),
        windows[1]: ("", False),
        windows[2]: ("", False),
        windows[3]: ("", False),
    }


def test_a_name_cut_by_a_nul_or_its_length_is_not_read_in_full(tmp_path: Path) -> None:
    """The text stops at a NUL wherever it is, and a name past ``MAX_TITLE_CHARS`` or
    the read is cut, so the title is not read in full and the listing leaves the
    window out; the title kept is the one every other reader reads."""
    d = FakeDisplay(own_pid=OWN_PID)
    windows = [0x00600002 + 0x20 * at for at in range(7)]
    for xid in windows:
        _titled(d, xid, CALC_PID)
    utf8 = "UTF8_STRING"
    d.set_property(windows[0], "_NET_WM_NAME", utf8, 8, b"Safe\0Payroll")
    d.set_property(windows[1], "_NET_WM_NAME", utf8, 8, b"Safe\0")
    d.set_property(windows[2], "_NET_WM_NAME", utf8, 8, b"Safe\0\0Payroll")
    d.set_property(windows[3], "WM_NAME", "STRING", 8, b"Safe\0Payroll")
    d.set_property(windows[4], "_NET_WM_NAME", utf8, 8, b"x" * (xwin.MAX_TITLE_CHARS + 1))
    # Four bytes a character: the read stops at MAX_TITLE_CHARS characters, so only
    # the bytes left after it tell that the name goes on.
    d.set_property(windows[5], "_NET_WM_NAME", utf8, 8, "😀".encode() * (xwin.MAX_TITLE_CHARS + 1))
    d.set_property(windows[6], "_NET_WM_NAME", utf8, 8, b"z" * xwin.MAX_TITLE_CHARS)

    read = {w.xid: (w.title, w.title_read) for w in _listed(d, _default_proc(tmp_path))}

    cap = xwin.MAX_TITLE_CHARS
    assert read == {
        windows[0]: ("Safe", False),
        windows[1]: ("Safe", False),
        windows[2]: ("Safe", False),
        windows[3]: ("Safe", False),
        windows[4]: ("x" * cap, False),
        windows[5]: ("😀" * cap, False),
        windows[6]: ("z" * cap, True),
    }


def test_wm_class_takes_utf8_and_falls_back_to_latin1(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID, wm_class=None)
    d.set_property(CALC, "WM_CLASS", "STRING", 8, "rechner\0Rechner✓\0".encode("utf-8"))
    _app(d, FIXTURE, FIXTURE_PID, wm_class=None)
    d.set_property(FIXTURE, "WM_CLASS", "STRING", 8, b"caf\xe9\0Caf\xe9\0")

    by_id = {w.xid: (w.wm_instance, w.wm_class) for w in _listed(d, _default_proc(tmp_path))}

    assert by_id == {CALC: ("rechner", "Rechner✓"), FIXTURE: ("café", "Café")}


@pytest.mark.skipif(sys.platform == "win32", reason="the exe link is a POSIX symlink")
def test_exe_name_is_the_basename_of_the_exe_link(tmp_path: Path) -> None:
    proc_root = _default_proc(tmp_path)
    os.symlink("/usr/bin/gnome-calculator (deleted)", os.path.join(proc_root, str(CALC_PID), "exe"))
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)

    (calc,) = _listed(d, proc_root)

    assert calc.exe_name == "gnome-calculator"


# The owner rule.


def test_a_window_of_the_server_itself_is_never_attributed(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, 0x00000123, CALC_PID)
    _app(d, CALC, CALC_PID)

    with FakeXServer(display=d) as server, _connect(server) as conn:
        windows = _list(conn, _default_proc(tmp_path))
        asked = [r.unpack("II", 8)[0] for r in server.requests if r.opcode == DEFAULT_XRES_OPCODE]

    assert _ids(windows) == [CALC]
    assert asked == [CALC]


@pytest.mark.parametrize(
    "pids",
    [(), (CALC_PID, FIXTURE_PID), (0,), (9999,), (1 << 31,)],
    ids=["none", "two", "zero", "no-proc-entry", "out-of-range"],
)
def test_a_window_without_exactly_one_local_owner_is_left_out(
    tmp_path: Path, pids: tuple[int, ...]
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    d.set_client_pids(CALC, *pids)
    _app(d, FIXTURE, FIXTURE_PID)

    assert _ids(_listed(d, _default_proc(tmp_path))) == [FIXTURE]


@pytest.mark.parametrize(
    ("machine", "hostname", "listed"),
    [
        (b"kc-test-host", "kc-test-host", True),
        (b"KC-Test-Host", "kc-test-host", True),
        (b"kc-test-host", "kc-test-host.corp.example", True),
        (b"kc-test-host.corp.example", "kc-test-host", True),
        (b"", "kc-test-host", True),
        (b"kc-test-host\0", "kc-test-host", True),
        (b"elsewhere", "kc-test-host", False),
        (b"kc-test-host.other.example", "kc-test-host.corp.example", False),
        (b"kc-test-host", "", False),
    ],
)
def test_wm_client_machine_must_name_this_host(
    tmp_path: Path, machine: bytes, hostname: str, listed: bool
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    d.set_property(CALC, "WM_CLIENT_MACHINE", "STRING", 8, machine)

    windows = _listed(d, _default_proc(tmp_path), hostname=hostname)

    assert _ids(windows) == ([CALC] if listed else [])


def test_wm_client_machine_that_is_not_text_is_left_out(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    d.set_property(CALC, "WM_CLIENT_MACHINE", "CARDINAL", 32, [1])

    assert _listed(d, _default_proc(tmp_path)) == ()


def test_the_hostname_defaults_to_this_machine(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    d.set_property(CALC, "WM_CLIENT_MACHINE", "STRING", 8, socket.gethostname().encode())

    with FakeXServer(display=d) as server, _connect(server) as conn:
        windows = xwin.list_windows(
            conn,
            xres_opcode=DEFAULT_XRES_OPCODE,
            proc_root=_default_proc(tmp_path),
            flatpak_id=lambda pid: "",
        )

    assert _ids(windows) == [CALC]


@pytest.mark.parametrize(
    ("claimed", "nspid", "listed"),
    [
        (CALC_PID, str(CALC_PID), True),
        # A Flatpak app writes its pid inside the sandbox's namespace.
        (2, f"{CALC_PID}\t2", True),
        (2, str(CALC_PID), False),
        (2, "", False),
        (77, f"{CALC_PID}\t2", False),
    ],
)
def test_net_wm_pid_must_match_the_xres_pid_or_its_namespace_pid(
    tmp_path: Path, claimed: int, nspid: str, listed: bool
) -> None:
    proc_root = _proc(tmp_path, (CALC_PID, "gnome-calculato", nspid))
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID, net_wm_pid=claimed)

    assert _ids(_listed(d, proc_root)) == ([CALC] if listed else [])


@pytest.mark.parametrize(
    ("ptype", "fmt", "value"),
    [("STRING", 8, b"3101"), ("CARDINAL", 32, []), ("CARDINAL", 16, [3101])],
    ids=["string", "empty", "format-16"],
)
def test_a_malformed_net_wm_pid_is_left_out(
    tmp_path: Path, ptype: str, fmt: int, value: object
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    d.set_property(CALC, "_NET_WM_PID", ptype, fmt, value)  # type: ignore[arg-type]

    assert _listed(d, _default_proc(tmp_path)) == ()


def test_a_window_that_vanishes_while_listed_is_left_out_and_the_rest_are_listed(
    tmp_path: Path,
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    _app(d, FIXTURE, FIXTURE_PID)

    with FakeXServer(display=d) as server, _connect(server) as conn:
        server.fail_next(xw.OP_GET_WINDOW_ATTRIBUTES, 3, resource=FIXTURE)
        windows = _list(conn, _default_proc(tmp_path))

    assert _ids(windows) == [CALC]
    assert windows[0].stack_index == 0


def test_a_lost_connection_is_raised_rather_than_a_short_list(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)

    with FakeXServer(display=d) as server, _connect(server) as conn:
        server.drop_on(DEFAULT_XRES_OPCODE, minor=xw.XRES_QUERY_CLIENT_IDS)
        with pytest.raises(xw.X11ConnectionLost):
            _list(conn, _default_proc(tmp_path))


def test_a_timeout_is_raised_rather_than_a_short_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)

    def timed_out(opcode: int, xid: int) -> tuple[int, ...]:
        raise xw.X11Timeout("the X server did not answer")

    with FakeXServer(display=d) as server, _connect(server) as conn:
        monkeypatch.setattr(conn, "xres_client_pids", timed_out)
        with pytest.raises(xw.X11Timeout):
            _list(conn, _default_proc(tmp_path))


def test_listing_never_creates_an_atom(tmp_path: Path) -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    before = dict(d.atoms)

    with FakeXServer(display=d) as server, _connect(server) as conn:
        _list(conn, _default_proc(tmp_path))
        interned = [r for r in server.requests if r.opcode == xw.OP_INTERN_ATOM]

    assert interned and all(r.data == 1 for r in interned)
    assert d.atoms == before


def test_no_atom_number_is_carried_from_one_connection_to_the_next(tmp_path: Path) -> None:
    proc_root = _default_proc(tmp_path)
    first = FakeDisplay(own_pid=OWN_PID)
    _app(first, CALC, CALC_PID, title="Before")
    # A restarted server numbers the same names differently.
    second = FakeDisplay(own_pid=OWN_PID)
    for i in range(7):
        second.atom(f"_KC_PADDING_{i}")
    _app(second, CALC, CALC_PID, title="After")
    assert first.atoms["_NET_WM_NAME"] != second.atoms["_NET_WM_NAME"]

    assert [w.title for w in _listed(first, proc_root)] == ["Before"]
    assert [w.title for w in _listed(second, proc_root)] == ["After"]


def test_the_default_flatpak_reader_is_the_launch_catalog_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.computer_use import launch_linux

    roots: list[str] = []

    def reader(pid: int, *, proc_root: str) -> str:
        roots.append(proc_root)
        return f"org.example.App{pid}"

    monkeypatch.setattr(launch_linux, "flatpak_app_id", reader)
    d = FakeDisplay(own_pid=OWN_PID)
    _app(d, CALC, CALC_PID)
    proc_root = _default_proc(tmp_path)

    with FakeXServer(display=d) as server, _connect(server) as conn:
        windows = xwin.list_windows(
            conn, xres_opcode=DEFAULT_XRES_OPCODE, proc_root=proc_root, hostname=HOST
        )

    assert [w.flatpak_id for w in windows] == [f"org.example.App{CALC_PID}"]
    # The injected /proc, never the host's.
    assert roots == [proc_root]


@pytest.mark.parametrize(
    ("machine", "hostname", "local"),
    [
        ("", "", True),
        ("  ", "host", True),
        ("host", "HOST", True),
        ("host.a.example", "host", True),
        ("host", "host.a.example", True),
        ("host.b.example", "host.a.example", False),
        ("other", "host", False),
        ("host", " ", False),
    ],
)
def test_machine_is_local(machine: str, hostname: str, local: bool) -> None:
    assert xwin._machine_is_local(machine, hostname) is local


# The owner channel.


def test_prove_owner_channel_returns_the_xres_opcode() -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.prove_owner_channel(conn, own_pid=OWN_PID) == DEFAULT_XRES_OPCODE


def test_prove_owner_channel_checks_this_process_by_default() -> None:
    d = FakeDisplay()
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.prove_owner_channel(conn) == DEFAULT_XRES_OPCODE


@pytest.mark.parametrize(
    ("display", "own_pid", "text"),
    [
        (lambda: FakeDisplay(own_pid=OWN_PID, xres=False), OWN_PID, xwin.ERR_NO_XRES),
        (
            lambda: FakeDisplay(own_pid=OWN_PID, xres_version=(1, 1)),
            OWN_PID,
            "the X server has X-Resource 1.1, and 1.2 is needed",
        ),
        (lambda: FakeDisplay(own_pid=OWN_PID), 999, xwin.ERR_OWN_PID),
    ],
    ids=["absent", "too-old", "other-process"],
)
def test_prove_owner_channel_refuses_a_server_that_cannot_prove_owners(
    display: Callable[[], FakeDisplay], own_pid: int, text: str
) -> None:
    with FakeXServer(display=display()) as server, _connect(server) as conn:
        with pytest.raises(OwnerUnprovable) as caught:
            xwin.prove_owner_channel(conn, own_pid=own_pid)
    assert str(caught.value) == text
    assert isinstance(caught.value, xw.X11Error)


def test_prove_owner_channel_refuses_two_pids_for_its_own_connection() -> None:
    d = FakeDisplay(own_pid=OWN_PID)
    d.set_client_pids(DEFAULT_RID_BASE, OWN_PID, 7)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        with pytest.raises(OwnerUnprovable, match="different process"):
            xwin.prove_owner_channel(conn, own_pid=OWN_PID)


# Geometry and stacking.


def test_client_base_clears_the_client_local_bits() -> None:
    with FakeXServer(display=FakeDisplay()) as server, _connect(server) as conn:
        assert xwin.client_base(conn, CALC_CHILD) == 0x00600000
        assert xwin.client_base(conn, conn.root) == 0


def test_toplevel_of_walks_up_to_the_child_of_the_root() -> None:
    d = FakeDisplay()
    d.add_window(WM | 1)
    d.add_window(WM | 2, parent=WM | 1)
    d.add_window(CALC, parent=WM | 2)
    d.add_window(FIXTURE)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.toplevel_of(conn, CALC) == WM | 1
        assert xwin.toplevel_of(conn, FIXTURE) == FIXTURE
        assert xwin.toplevel_of(conn, conn.root) == 0
        assert xwin.toplevel_of(conn, CALC, max_hops=2) == 0


def test_stacking_toplevels_are_viewable_drawn_windows_topmost_first() -> None:
    d = FakeDisplay()
    d.add_window(CALC, x=10, y=20, width=100, height=50, border_width=2)
    d.add_window(FIXTURE, map_state=xw.MAP_UNMAPPED)
    d.add_window(OTHER, klass=xw.CLASS_INPUT_ONLY)
    d.add_window(CALC_POPUP, x=30, y=40, width=20, height=10, override_redirect=True)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.stacking_toplevels(conn) == (
            (CALC_POPUP, (30, 40, 20, 10)),
            (CALC, (10, 20, 104, 54)),
        )


def test_a_toplevel_that_vanishes_while_stacked_is_skipped() -> None:
    d = FakeDisplay()
    d.add_window(CALC)
    d.add_window(FIXTURE)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        server.fail_next(xw.OP_GET_GEOMETRY, 9, resource=FIXTURE)
        assert [w for w, _ in xwin.stacking_toplevels(conn)] == [CALC]


def _window(conn: xw.X11Connection, xid: int, *, frame: int = 0) -> X11Window:
    return X11Window(
        xid=xid,
        frame=frame or xid,
        pid=CALC_PID,
        title="Calculator",
        wm_instance="",
        wm_class="",
        comm="",
        exe_name="",
        flatpak_id="",
        bounds=xwin.client_bounds(conn, xid),
        viewable=True,
        hidden=False,
        stack_index=0,
    )


def _calc_display() -> FakeDisplay:
    d = FakeDisplay()
    d.add_window(CALC, x=10, y=20, width=360, height=400)
    d.add_window(CALC_CHILD, parent=CALC, x=20, y=30, width=100, height=40)
    return d


def test_owns_point_is_true_on_the_apps_own_uncovered_area() -> None:
    d = _calc_display()
    d.add_window(OTHER, x=200, y=200, width=100, height=100)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        assert xwin.owns_point(conn, calc, 50, 50)
        assert not xwin.owns_point(conn, calc, 250, 250)
        assert not xwin.owns_point(conn, calc, 5, 5)
        assert not xwin.owns_point(conn, calc, 370, 50)


def test_owns_point_accepts_a_popup_of_the_same_client() -> None:
    d = _calc_display()
    d.add_window(CALC_POPUP, x=40, y=40, width=50, height=50, override_redirect=True)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.owns_point(conn, _window(conn, CALC), 50, 50)


def test_owns_point_refuses_another_normal_window_of_the_same_client() -> None:
    # With no reparenting window manager, a second window of the app is a child of
    # the root that its own client created. It is listed, and judged by the policy,
    # apart from the window the call names: a browser window over the one cleared.
    d = _calc_display()
    d.add_window(CALC_POPUP, x=40, y=40, width=50, height=50)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        assert not xwin.owns_point(conn, calc, 50, 50)
        assert xwin.owns_point(conn, calc, 200, 200)


def test_owns_point_refuses_a_popup_that_vanished_while_it_is_read() -> None:
    d = _calc_display()
    d.add_window(CALC_POPUP, x=40, y=40, width=50, height=50, override_redirect=True)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        server.fail_next(xw.OP_GET_WINDOW_ATTRIBUTES, 3, resource=CALC_POPUP)
        assert not xwin.owns_point(conn, _window(conn, CALC), 50, 50)


def test_owns_point_refuses_the_window_managers_title_bar() -> None:
    d = FakeDisplay()
    _framed(d, WM | 1, CALC, CALC_PID, x=100, y=50)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC, frame=WM | 1)
        assert calc.bounds == (105, 75, 360, 400)
        assert xwin.owns_point(conn, calc, 200, 200)
        assert not xwin.owns_point(conn, calc, 200, 60)


@pytest.mark.parametrize(
    ("other", "above", "obscured"),
    [
        (None, True, False),
        ((300, 300, 200, 200), True, True),
        ((400, 0, 50, 50), True, False),
        ((300, 300, 200, 200), False, False),
    ],
    ids=["alone", "covered", "apart", "beneath"],
)
def test_is_obscured_counts_only_other_clients_above_that_overlap(
    other: tuple[int, int, int, int] | None, above: bool, obscured: bool
) -> None:
    d = FakeDisplay()
    if other is not None and not above:
        x, y, w, h = other
        d.add_window(OTHER, x=x, y=y, width=w, height=h)
    d.add_window(CALC, x=10, y=20, width=360, height=400)
    if other is not None and above:
        x, y, w, h = other
        d.add_window(OTHER, x=x, y=y, width=w, height=h)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.is_obscured(conn, _window(conn, CALC)) is obscured


def test_is_obscured_counts_a_window_of_the_same_client() -> None:
    # A dialog the app opened over its own window, such as a password prompt.
    d = _calc_display()
    d.add_window(CALC_POPUP, x=40, y=40, width=50, height=50)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.is_obscured(conn, _window(conn, CALC))


def test_is_obscured_fails_closed_for_a_window_that_is_not_stacked() -> None:
    d = _calc_display()
    d.windows[CALC].map_state = xw.MAP_UNMAPPED
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.is_obscured(conn, _window(conn, CALC))


# A virtual root: one child of the root that holds every app's window.

VROOT = WM | 1
CALC_BOUNDS = (10, 20, 360, 400)
OVER_CALC = (300, 300, 200, 200)
BESIDE_CALC = (400, 0, 50, 50)


def _vroot_display(
    other: tuple[int, int, int, int] | None = None,
    *,
    above: bool = True,
    origin: tuple[int, int] = (0, 0),
    **other_attrs: object,
) -> FakeDisplay:
    """The calculator inside a virtual root, and *other* above or beneath it there.

    *other* is ``(x, y, width, height)`` inside the virtual root, which sits at
    *origin* on the root.
    """
    d = FakeDisplay()
    d.add_window(VROOT, x=origin[0], y=origin[1], width=1600, height=1000)

    def add_other() -> None:
        if other is not None:
            x, y, w, h = other
            d.add_window(OTHER, parent=VROOT, x=x, y=y, width=w, height=h, **other_attrs)

    if not above:
        add_other()
    x, y, w, h = CALC_BOUNDS
    d.add_window(CALC, parent=VROOT, x=x, y=y, width=w, height=h)
    if above:
        add_other()
    return d


@pytest.mark.parametrize(
    ("display", "obscured"),
    [
        (lambda: _vroot_display(), False),
        (lambda: _vroot_display(OVER_CALC), True),
        (lambda: _vroot_display(BESIDE_CALC), False),
        (lambda: _vroot_display(OVER_CALC, above=False), False),
        (lambda: _vroot_display(OVER_CALC, map_state=xw.MAP_UNMAPPED), False),
        (lambda: _vroot_display(OVER_CALC, klass=xw.CLASS_INPUT_ONLY), False),
        (lambda: _vroot_display((370, 0, 50, 50)), False),
        # Calc starts at y 20. The border is part of what the other window draws.
        (lambda: _vroot_display((100, 0, 50, 18), border_width=1), False),
        (lambda: _vroot_display((100, 0, 50, 19), border_width=1), True),
        # Calc is at root x 410 to 770. Only the place on the root tells these apart.
        (lambda: _vroot_display((380, 100, 50, 50), origin=(400, 0)), False),
        (lambda: _vroot_display((0, 100, 50, 50), origin=(400, 0)), True),
    ],
    ids=[
        "alone",
        "covered",
        "apart",
        "beneath",
        "unmapped",
        "input-only",
        "touching",
        "border-short",
        "border-reaches",
        "moved-root-apart",
        "moved-root-covered",
    ],
)
def test_is_obscured_counts_a_window_above_inside_the_same_root_child(
    display: Callable[[], FakeDisplay], obscured: bool
) -> None:
    with FakeXServer(display=display()) as server, _connect(server) as conn:
        calc = _window(conn, CALC, frame=VROOT)
        assert xwin.toplevel_of(conn, CALC) == VROOT
        assert xwin.is_obscured(conn, calc) is obscured


def _nested_display() -> FakeDisplay:
    """The calculator two levels down: virtual root, then its frame, then the client."""
    d = FakeDisplay()
    d.add_window(VROOT, width=1600, height=1000)
    d.add_window(WM | 2, parent=VROOT, x=10, y=20, width=368, height=430)
    d.add_window(CALC, parent=WM | 2, x=4, y=24, width=360, height=400)
    return d


def test_is_obscured_walks_every_level_between_the_window_and_its_root_child() -> None:
    def obscured(d: FakeDisplay) -> bool:
        with FakeXServer(display=d) as server, _connect(server) as conn:
            calc = _window(conn, CALC, frame=VROOT)
            assert calc.bounds == (14, 44, 360, 400)
            return xwin.is_obscured(conn, calc)

    assert not obscured(_nested_display())
    # Another app's frame above the calculator's frame, inside the virtual root.
    d = _nested_display()
    d.add_window(WM | 4, parent=VROOT, x=300, y=300, width=200, height=200)
    d.add_window(OTHER, parent=WM | 4, x=4, y=24, width=190, height=170)
    assert obscured(d)
    # The same frame clear of the calculator.
    d = _nested_display()
    d.add_window(WM | 4, parent=VROOT, x=400, y=500, width=200, height=200)
    assert not obscured(d)
    # A window above the client inside the calculator's own frame.
    d = _nested_display()
    d.add_window(WM | 6, parent=WM | 2, x=100, y=100, width=50, height=50)
    assert obscured(d)


def test_is_obscured_is_unchanged_for_one_frame_per_root_child() -> None:
    # A reparenting window manager: a frame on the root holding one client and a
    # title bar beside it. The frame has nothing drawn over the client.
    d = FakeDisplay()
    _framed(d, WM | 1, CALC, CALC_PID, x=100, y=50)
    d.add_window(WM | 3, parent=WM | 1, x=0, y=0, width=368, height=24)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC, frame=WM | 1)
        assert not xwin.is_obscured(conn, calc)
    _framed(d, WM | 5, OTHER, OTHER_PID, x=300, y=300)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.is_obscured(conn, _window(conn, CALC, frame=WM | 1))


def test_is_obscured_asks_nothing_more_about_a_window_that_is_its_own_frame() -> None:
    d = _calc_display()
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        before = len(server.requests)
        assert not xwin.is_obscured(conn, calc)
        asked = server.opcodes()[before:]
    assert asked == [xw.OP_QUERY_TREE, xw.OP_GET_WINDOW_ATTRIBUTES, xw.OP_GET_GEOMETRY]


@pytest.mark.parametrize(
    ("opcode", "window", "code"),
    [
        (xw.OP_QUERY_TREE, CALC, 3),
        (xw.OP_TRANSLATE_COORDINATES, VROOT, 3),
        (xw.OP_QUERY_TREE, VROOT, 3),
        (xw.OP_GET_WINDOW_ATTRIBUTES, OTHER, 3),
        (xw.OP_GET_GEOMETRY, OTHER, 9),
    ],
    ids=["parent", "origin", "siblings", "attributes", "geometry"],
)
def test_is_obscured_counts_an_x_error_inside_the_root_child_as_covered(
    opcode: int, window: int, code: int
) -> None:
    # The other window is clear of the calculator, so only the error says covered.
    d = _vroot_display(BESIDE_CALC)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC, frame=VROOT)
        assert not xwin.is_obscured(conn, calc)
        failed: list[int] = []

        def fail(req: FakeRequest) -> object:
            if req.unpack("I")[0] != window:
                return d.handle(req, {})
            failed.append(req.seq)
            return x11_error(req.seq, code, major=opcode, resource=window)

        server.on(opcode, fail)
        assert xwin.is_obscured(conn, calc)
        assert len(failed) == 1


def test_is_obscured_fails_closed_when_the_frame_no_longer_holds_the_window() -> None:
    # The listing named a root child the window has left since.
    d = _vroot_display()
    d.add_window(FIXTURE, x=900, y=900, width=10, height=10)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.is_obscured(conn, _window(conn, CALC, frame=FIXTURE))


def test_is_obscured_fails_closed_when_the_tree_changes_under_the_walk() -> None:
    d = _vroot_display()
    d.children[VROOT].remove(CALC)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.is_obscured(conn, _window(conn, CALC, frame=VROOT))


@pytest.mark.parametrize(
    ("between", "obscured"),
    [(xwin.MAX_TOPLEVEL_HOPS - 1, False), (xwin.MAX_TOPLEVEL_HOPS, True)],
    ids=["at-the-limit", "past-the-limit"],
)
def test_is_obscured_fails_closed_past_the_hop_limit(between: int, obscured: bool) -> None:
    d = FakeDisplay()
    d.add_window(VROOT, width=1600, height=1000)
    parent = VROOT
    for i in range(between):
        d.add_window(WM | (0x100 + i), parent=parent, width=1600, height=1000)
        parent = WM | (0x100 + i)
    d.add_window(CALC, parent=parent, x=10, y=20, width=360, height=400)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.is_obscured(conn, _window(conn, CALC, frame=VROOT)) is obscured


def test_post_target_descends_to_the_apps_deepest_window_under_the_point() -> None:
    d = _calc_display()
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        assert xwin.post_target(conn, calc, 35, 55) == (CALC_CHILD, 5, 5)
        assert xwin.post_target(conn, calc, 300, 300) == (CALC, 290, 280)


def test_post_target_never_enters_a_window_another_client_embedded() -> None:
    d = FakeDisplay()
    d.add_window(CALC, x=10, y=20, width=360, height=400)
    d.add_window(OTHER, parent=CALC, x=20, y=30, width=100, height=40)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.post_target(conn, _window(conn, CALC), 35, 55) == (CALC, 25, 35)


def test_post_target_starts_at_the_apps_popup_above_its_window() -> None:
    d = _calc_display()
    d.add_window(CALC_POPUP, x=40, y=40, width=50, height=50, override_redirect=True)
    d.add_window(OTHER, x=0, y=0, width=20, height=20)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        assert xwin.post_target(conn, calc, 45, 47) == (CALC_POPUP, 5, 7)
        # Another client's window on top is never a target.
        assert xwin.post_target(conn, calc, 15, 25) == (CALC, 5, 5)


def test_post_target_never_starts_at_another_normal_window_of_the_app() -> None:
    # A second window of the app above the one the call names takes no posted
    # event: the policy cleared only the window the call names.
    d = _calc_display()
    d.add_window(CALC_POPUP, x=40, y=40, width=50, height=50)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.post_target(conn, _window(conn, CALC), 45, 47) == (CALC, 35, 27)


def test_post_target_ignores_an_app_popup_beneath_its_window() -> None:
    d = FakeDisplay()
    d.add_window(CALC_POPUP, x=40, y=40, width=50, height=50)
    d.add_window(CALC, x=10, y=20, width=360, height=400)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.post_target(conn, _window(conn, CALC), 45, 47) == (CALC, 35, 27)
