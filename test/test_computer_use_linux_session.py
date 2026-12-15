"""Tests for the built-in Linux driver's session classification (``linux_session.py``).

The X server is the fake one over ``socket.socketpair()``, handshaken with a frozen
clock and a far deadline; a stub connection stands in where a test needs a request
to time out, so nothing waits on the real clock. /proc trees are written under
``tmp_path`` and handed in through ``proc_root``.
"""

from __future__ import annotations

import os
import string
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import DEFAULT_XRES_OPCODE, FakeDisplay, FakeXServer, connect_fake

from kiro_crew import platform_compat
from kiro_crew.computer_use import atspi_bus
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import desktop_peer, desktop_session
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import setup, x11_windows
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.driver_runtime.backend import CuaBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import (
    DRIVER_AUTO,
    DRIVER_NATIVE,
    DRIVER_UPSTREAM,
    PLATFORM_LINUX,
    REFUSAL_UNSUPPORTED,
    ComputerUseError,
)
from kiro_crew.dashboard.handlers.computer_use_setup import MAX_TEXT

X11_ENV = {"DISPLAY": ":97"}
REACHABLE = atspi_bus.BusState(atspi_bus.BUS_REACHABLE, True, "running")


def _clock() -> float:
    return 0.0


def _proc(tmp_path: Path, *entries: tuple[str, bytes]) -> str:
    """A /proc tree of ``(name, cmdline)`` entries."""
    root = tmp_path / "proc"
    root.mkdir(exist_ok=True)
    for name, cmdline in entries:
        d = root / name
        d.mkdir()
        (d / "cmdline").write_bytes(cmdline)
    return str(root)


def _empty_proc(tmp_path: Path) -> str:
    return _proc(tmp_path, ("1", b"/sbin/init\0"), ("self", b""))


class _Opener:
    """An ``open_display`` that hands out one fake server's connection, and counts."""

    def __init__(self, server: FakeXServer | None = None, *, error: BaseException | None = None):
        self.server = server
        self.error = error
        self.calls = 0
        self.conns: list[xw.X11Connection] = []

    def __call__(self, env: Any, *, deadline: float, clock: Any) -> xw.X11Connection:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.server is not None
        conn = connect_fake(self.server)
        self.conns.append(conn)
        return conn


class _StubConn:
    """A connection whose next request raises *error*. Records whether it was closed."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.closed = False
        self.setup = xw.SetupInfo(
            release=1,
            resource_id_base=0x200000,
            resource_id_mask=0x1FFFFF,
            vendor="Stub",
            max_request_length=65535,
            image_byte_order=0,
            min_keycode=8,
            max_keycode=255,
            formats=(),
            screens=(),
        )

    def query_extension(self, name: str) -> xw.ExtensionInfo:
        raise self.error

    def close(self) -> None:
        self.closed = True


def _connect(env: dict[str, str], opener: Any, proc_root: str, **kwargs: Any) -> ls.X11Session:
    return ls.connect(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=proc_root,
        uid=kwargs.pop("uid", None),
        open_display=opener,
        **kwargs,
    )


def _refusal(env: dict[str, str], opener: Any, proc_root: str, **kwargs: Any) -> ls.SessionRefused:
    with pytest.raises(ls.SessionRefused) as caught:
        _connect(env, opener, proc_root, **kwargs)
    return caught.value


def _never(*_args: Any, **_kwargs: Any) -> Any:
    pytest.fail("the environment alone should have refused this session")


#: A /proc that does not exist: an environment refusal comes before any /proc read.
NO_PROC = "/nonexistent-proc-root"


def _env_verdict(env: dict[str, str]) -> ls.SessionVerdict:
    """The verdict *env* alone gives: :func:`ls.connect` refuses before it connects."""
    return _refusal(env, _never, NO_PROC).verdict


# ---------------------------------------------------------------------------
# The environment alone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("env", [{"WAYLAND_DISPLAY": "wayland-0"}, {"XDG_SESSION_TYPE": "wayland"}])
def test_a_wayland_session_with_no_display_has_no_x_server_to_connect(
    env: dict[str, str],
) -> None:
    verdict = _env_verdict(env)
    assert (verdict.supported, verdict.code, verdict.kind, verdict.route) == (
        False,
        ls.CODE_UNSUPPORTED_SESSION,
        desktop_session.KIND_WAYLAND,
        ls.ROUTE_WA,
    )
    assert verdict.reason == ls.R_WAYLAND


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":97"}, id="wayland-display"),
        pytest.param({"XDG_SESSION_TYPE": "Wayland", "DISPLAY": ":97"}, id="session-type"),
    ],
)
def test_a_wayland_session_with_a_local_display_connects_as_route_wx(env: dict[str, str]) -> None:
    # W alone proves wx, so neither Xwayland check runs: /proc is never read and
    # the server is never asked for XWAYLAND. The owner proof still runs.
    with FakeXServer(display=FakeDisplay()) as server:
        sess = _connect(env, _Opener(server), NO_PROC)
        with sess:
            assert (sess.route, sess.display) == (ls.ROUTE_WX, ":97")
        asked = [r.name() for r in server.requests if r.opcode == xw.OP_QUERY_EXTENSION]
    assert xw.EXT_XWAYLAND not in asked
    assert xw.EXT_XRES in asked


def test_every_wayland_text_leads_with_the_one_limitation() -> None:
    # One sentence for every compositor; only a session with an X server of its
    # own gets the nested-X sentence, and only Xwayland is named as Xwayland.
    reasons = (
        ls.R_WAYLAND,
        ls.R_WAYLAND_DISPLAY.format(display=":0"),
        ls.R_XWAYLAND.format(display=":0"),
    )
    assert all(reason.startswith(ls.LIMIT_WAYLAND) for reason in reasons)
    assert "XDG_SESSION_TYPE=wayland" in ls.R_WAYLAND_DISPLAY
    assert "WAYLAND_DISPLAY" not in ls.R_WAYLAND + ls.R_XWAYLAND


def test_the_upstream_pointer_holds_only_while_linux_upstream_is_the_downloaded_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The pointer is true only while driver: upstream selects the open-source
    # driver on Linux, which drives Xwayland apps and takes a network or socket
    # path DISPLAY. A session with no DISPLAY, or one no X client can read, gets
    # none, since that driver refuses it too. Linux auto is the built-in driver, so
    # no text points at auto.
    texts = (
        ls.R_WAYLAND,
        ls.R_WAYLAND_DISPLAY,
        ls.R_XWAYLAND,
        ls.R_TCP,
        ls.R_PATH,
        ls.R_MALFORMED,
        ls.R_NO_DISPLAY,
    )
    pointing = [text for text in texts if '"driver": "upstream"' in text]
    assert pointing == [ls.R_WAYLAND_DISPLAY, ls.R_XWAYLAND, ls.R_TCP, ls.R_PATH]
    assert not [text for text in texts if "to auto" in text]
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(backend_mod, "_driver_choice", lambda: DRIVER_UPSTREAM)
    assert isinstance(backend_mod.select_default_backend(), CuaBackend)
    assert setup.effective_driver(DRIVER_UPSTREAM) == DRIVER_UPSTREAM
    assert setup.effective_driver(DRIVER_AUTO) == DRIVER_NATIVE


def _fields(text: str) -> set[str]:
    return {field for _, field, _, _ in string.Formatter().parse(text) if field}


def test_every_setup_text_fits_the_dashboard_cap() -> None:
    # The Setup card and dialog cut a string past MAX_TEXT with no mark, while
    # `kirocrew computer setup` prints it whole, so every R_* and LIMIT_* text is
    # formatted with the longest value each placeholder takes. DISPLAY comes from
    # the environment and every text repeats it through _shown: the 4096-character
    # ones hold only because that helper cuts them, escapes included.
    displays = (
        ":0",
        ":1023.7",
        "unix:999999999.999999999",
        "d" * 64,
        "\U0001f600" * 4096,
        "d" * 4096,
    )
    error_names = [*xw.ERROR_NAMES.values(), "error 255"]
    # Every text an OwnerUnprovable carries, read from x11_windows so a new one is
    # measured too, and the X-Resource refusal at its longest error name.
    owner_texts = {
        name: value
        for name, value in vars(x11_windows).items()
        if name.startswith("ERR_") and isinstance(value, str)
    }
    assert {"ERR_NO_XRES", "ERR_OLD_XRES", "ERR_OWN_PID"} <= set(owner_texts)
    owner_details = [ls._OWNER_DETAIL_REFUSED.format(name=max(error_names, key=len))]
    for name, text in owner_texts.items():
        unknown = _fields(text) - {"major", "minor"}
        assert not unknown, f"{name}: give {sorted(unknown)} its longest value in this test"
        owner_details.append(text.format(major=0xFFFF, minor=0xFFFF))
    longest: dict[str, object] = {
        # X11AuthError.reason, which x11_wire cuts.
        "reason": "r" * xw._MAX_REASON_CHARS,
        "secs": xw.REQUEST_TIMEOUT_SECS,
        "detail": max(owner_details, key=len),
        # type(exc).__name__, which _shown cuts too.
        "error": ls._shown("E" * 4096),
        # Why desktop_peer refused a display or bus: one of its fixed phrases.
        "why": max(
            (
                desktop_peer.REFUSED_SANDBOXED,
                desktop_peer.REFUSED_UNKNOWN,
                desktop_peer.REFUSED_UNREACHABLE,
            ),
            key=len,
        ),
    }
    texts = {
        name: value
        for name, value in vars(ls).items()
        if name.startswith(("R_", "LIMIT_")) and isinstance(value, str)
    }
    assert {"R_WAYLAND_DISPLAY", "R_XWAYLAND", "R_AUTH", "LIMIT_FOREGROUND_INPUT"} <= set(texts)
    for name, text in texts.items():
        unknown = _fields(text) - {"display", *longest}
        assert not unknown, f"{name}: give {sorted(unknown)} its longest value in this test"
        for raw in displays:
            formatted = text.format(display=ls._shown(raw), **longest)
            assert len(formatted) <= MAX_TEXT, (name, len(raw), len(formatted))
    # The session line beside them: the display and the vendor, which x11_wire cuts.
    for kind in (desktop_session.KIND_X11, desktop_session.KIND_WAYLAND):
        verdict = ls.SessionVerdict(
            supported=True,
            code="",
            kind=kind,
            reason="",
            display=displays[-1],
            vendor="v" * xw._MAX_REASON_CHARS,
        )
        assert len(ls._detail(verdict)) <= MAX_TEXT


def test_no_display_is_no_desktop_session() -> None:
    verdict = _env_verdict({"XDG_SESSION_TYPE": "x11"})
    assert (verdict.code, verdict.kind, verdict.reason) == (
        ls.CODE_NO_DESKTOP_SESSION,
        desktop_session.KIND_NONE,
        ls.R_NO_DISPLAY,
    )


NOT_LOCAL = [
    pytest.param("localhost:0", ls.CODE_UNSUPPORTED_SESSION, ls.R_TCP, id="tcp-host"),
    pytest.param("10.0.0.5:10.0", ls.CODE_UNSUPPORTED_SESSION, ls.R_TCP, id="tcp-address"),
    pytest.param(
        "/private/tmp/launch-abc/org.xquartz:0", ls.CODE_UNSUPPORTED_SESSION, ls.R_PATH, id="path"
    ),
    pytest.param("not-a-display", ls.CODE_NO_DESKTOP_SESSION, ls.R_MALFORMED, id="no-colon"),
    pytest.param(":x", ls.CODE_NO_DESKTOP_SESSION, ls.R_MALFORMED, id="no-number"),
]


@pytest.mark.parametrize(("display", "code", "template"), NOT_LOCAL)
def test_a_display_that_is_not_local_is_refused_by_kind(
    display: str, code: str, template: str
) -> None:
    verdict = _env_verdict({"DISPLAY": display})
    assert verdict.code == code
    assert verdict.reason == template.format(display=display)


@pytest.mark.parametrize(
    "signal", [{"WAYLAND_DISPLAY": "wayland-0"}, {"XDG_SESSION_TYPE": "wayland"}]
)
@pytest.mark.parametrize(("display", "code", "template"), NOT_LOCAL)
def test_a_wayland_session_with_a_display_that_is_not_local_gets_the_x11_refusal(
    signal: dict[str, str], display: str, code: str, template: str
) -> None:
    # Restarting without the Wayland variables would only lead to this same refusal,
    # so the nested-X text, which says to, is never what such a DISPLAY gets.
    env = {**signal, "DISPLAY": display}
    verdict = _env_verdict(env)
    assert (verdict.code, verdict.reason, verdict.route) == (
        code,
        template.format(display=display),
        ls.ROUTE_NONE,
    )
    if code == ls.CODE_UNSUPPORTED_SESSION:
        assert verdict.kind == desktop_session.KIND_WAYLAND
    assert ls.env_route(env) is None
    opened = _Opener(error=AssertionError("the X server was opened"))
    asked: list[Any] = []
    found = ls.classify(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=NO_PROC,
        uid=None,
        open_display=opened,
        bus_state=lambda env, **_kw: asked.append(env) or REACHABLE,
    )
    assert (found.code, found.reason, opened.calls, asked) == (code, verdict.reason, 0, [])


@pytest.mark.parametrize("display", [":0", ":97.0", "unix:1"])
def test_a_local_display_goes_on_to_connect(tmp_path: Path, display: str) -> None:
    opener = _Opener(error=xw.X11ConnectError("nothing is listening"))
    refused = _refusal(
        {"DISPLAY": display, "XDG_SESSION_TYPE": "x11"}, opener, _empty_proc(tmp_path)
    )
    assert opener.calls == 1
    assert refused.verdict.reason == ls.R_UNREACHABLE.format(display=display)


def test_a_display_a_refusal_repeats_is_escaped_and_cut_with_a_mark() -> None:
    raw = "host\x1b[31m:0" + "x" * 200
    verdict = _env_verdict({"DISPLAY": raw})
    shown = "host\\x1b[31m:0" + "x" * 47 + "..."
    assert len(shown) == ls._MAX_SHOWN_CHARS
    assert verdict.reason == ls.R_TCP.format(display=shown)


@pytest.mark.parametrize(
    ("display", "template", "shown"),
    [
        # A DISPLAY read from a file saved with CRLF line ends.
        pytest.param(":0\r", ls.R_MALFORMED, ":0\\r", id="carriage-return"),
        pytest.param(":0\u200b", ls.R_MALFORMED, ":0\\u200b", id="zero-width-space"),
        pytest.param("\xe9:0", ls.R_TCP, "\\xe9:0", id="non-ascii-host"),
        pytest.param("a\\b:0", ls.R_TCP, "a\\\\b:0", id="backslash"),
    ],
)
def test_a_refusal_shows_the_display_it_refused(display: str, template: str, shown: str) -> None:
    # Dropping the character would show ":0" in a text that refuses it and then
    # asks for a DISPLAY such as :0.
    verdict = _env_verdict({"DISPLAY": display})
    assert verdict.reason == template.format(display=shown)


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        pytest.param("d" * 64, "d" * 64, id="at-the-cap"),
        pytest.param("d" * 65, "d" * 61 + "...", id="past-the-cap"),
        pytest.param("\U0001f600" * 6, "\\U0001f600" * 6, id="escapes-within-the-cap"),
        pytest.param("\xe9" * 40, "\\xe9" * 15 + "...", id="a-cut-never-splits-an-escape"),
    ],
)
def test_shown_keeps_the_cap_and_marks_a_cut(raw: str, shown: str) -> None:
    assert ls._shown(raw) == shown
    assert len(shown) <= ls._MAX_SHOWN_CHARS


@pytest.mark.parametrize(
    ("env", "route"),
    [
        pytest.param({"WAYLAND_DISPLAY": "wayland-0"}, ls.ROUTE_WA, id="wayland-display-only"),
        pytest.param({"XDG_SESSION_TYPE": "wayland"}, ls.ROUTE_WA, id="session-type-only"),
        pytest.param(
            {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, ls.ROUTE_WX, id="with-display"
        ),
        pytest.param(
            {"XDG_SESSION_TYPE": "wayland", "DISPLAY": "unix:1"}, ls.ROUTE_WX, id="session-type"
        ),
        # Only the X server can tell plain X11 from Xwayland with no Wayland variable.
        pytest.param({"DISPLAY": ":0"}, None, id="x11"),
        pytest.param({}, None, id="nothing"),
    ],
)
def test_env_route_is_what_the_environment_alone_proves(
    env: dict[str, str], route: ls.Route | None
) -> None:
    assert ls.env_route(env) == route


def test_the_wayland_text_names_the_one_step_the_guide_gives() -> None:
    # A wa session reads windows but sends no raw input: its text, which the Setup
    # card lists, ends with the step that lifts that, and the guide names the same.
    assert ls.R_WAYLAND.startswith(ls.LIMIT_WAYLAND + " ")
    step = ls.R_WAYLAND[len(ls.LIMIT_WAYLAND) + 1 :]
    assert step.startswith("Log in with an X11 session")
    guide = (Path(ls.__file__).parents[1] / "docs" / "computer-use.md").read_text(encoding="utf-8")
    entry = guide.split("**The built-in Linux driver says this is a Wayland desktop.**", 1)[1]
    entry = " ".join(entry.split("\n\n", 1)[0].split())
    no_display = [sentence for sentence in entry.split(". ") if "no `DISPLAY`" in sentence]
    assert no_display
    words = step.rstrip(".").lower()
    assert all(words in sentence.lower() for sentence in no_display)


def test_refusal_text_formats_only_unsupported_sessions() -> None:
    wayland = _env_verdict({"WAYLAND_DISPLAY": "wayland-0"})
    none = _env_verdict({})
    assert ls.refusal_text(wayland) == REFUSAL_UNSUPPORTED.format(
        platform=PLATFORM_LINUX, reason=ls.R_WAYLAND
    )
    assert ls.refusal_text(none) == ls.R_NO_DISPLAY
    refused = ls.SessionRefused(wayland)
    assert isinstance(refused, ComputerUseError)
    assert str(refused) == ls.refusal_text(wayland)
    assert (refused.code, refused.verdict) == (ls.CODE_UNSUPPORTED_SESSION, wayland)


# ---------------------------------------------------------------------------
# Xwayland on /proc
# ---------------------------------------------------------------------------


def test_an_xwayland_process_naming_the_display_is_found(tmp_path: Path) -> None:
    root = _proc(
        tmp_path,
        ("1", b"/sbin/init\0"),
        ("812", b"/usr/bin/Xwayland\0:0\0-rootless\0-listenfd\x0012\0"),
        ("self", b"/usr/bin/Xwayland\0:5\0"),
    )
    assert ls.xwayland_names_display(0, proc_root=root, uid=None)
    assert not ls.xwayland_names_display(1, proc_root=root, uid=None)
    # "self" is not a numeric entry, so its :5 is never read.
    assert not ls.xwayland_names_display(5, proc_root=root, uid=None)


@pytest.mark.parametrize(
    "cmdline",
    [
        b"/usr/bin/Xorg\0:0\0",
        b"/usr/bin/Xwayland-helper\0:0\0",
        b"/usr/bin/Xwayland\0:01\0",
        b":0\0",
        b"",
    ],
)
def test_other_processes_do_not_name_the_display(tmp_path: Path, cmdline: bytes) -> None:
    root = _proc(tmp_path, ("900", cmdline))
    assert not ls.xwayland_names_display(0, proc_root=root, uid=None)


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="needs POSIX user ids")
def test_only_the_users_own_processes_count(tmp_path: Path) -> None:
    root = _proc(tmp_path, ("812", b"Xwayland\0:0\0"))
    assert ls.xwayland_names_display(0, proc_root=root, uid=os.getuid())
    assert not ls.xwayland_names_display(0, proc_root=root, uid=os.getuid() + 1)


def test_the_scan_is_bounded_and_proves_nothing_at_its_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _proc(tmp_path, ("812", b"Xwayland\0:0\0"))
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 0)
    with pytest.raises(ls.ProcScanIncomplete):
        ls.xwayland_names_display(0, proc_root=root, uid=None)


def test_a_missing_proc_finds_nothing(tmp_path: Path) -> None:
    assert not ls.xwayland_names_display(0, proc_root=str(tmp_path / "absent"), uid=None)


# ---------------------------------------------------------------------------
# connect
# ---------------------------------------------------------------------------


def test_connect_proves_the_owner_channel(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay()) as server:
        opener = _Opener(server)
        sess = _connect(X11_ENV, opener, _empty_proc(tmp_path))
        with sess:
            assert sess.xres_opcode == DEFAULT_XRES_OPCODE
            assert sess.display == ":97"
            assert not sess.conn.closed
        assert sess.conn.closed


def test_an_environment_refusal_never_connects(tmp_path: Path) -> None:
    opener = _Opener(error=AssertionError("connected"))
    refused = _refusal({"WAYLAND_DISPLAY": "wayland-0"}, opener, _empty_proc(tmp_path))
    assert refused.code == ls.CODE_UNSUPPORTED_SESSION
    assert opener.calls == 0


def test_a_running_xwayland_is_route_wx_before_the_server_is_asked(tmp_path: Path) -> None:
    root = _proc(tmp_path, ("812", b"/usr/bin/Xwayland\0:97\0"))
    with FakeXServer(display=FakeDisplay()) as server:
        sess = _connect(X11_ENV, _Opener(server), root)
        with sess:
            assert sess.route == ls.ROUTE_WX
        asked = [r.name() for r in server.requests if r.opcode == xw.OP_QUERY_EXTENSION]
    assert xw.EXT_XWAYLAND not in asked


def test_the_xwayland_extension_is_route_wx(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay(xwayland=True)) as server:
        opener = _Opener(server)
        sess = _connect(X11_ENV, opener, _empty_proc(tmp_path))
        with sess:
            assert sess.route == ls.ROUTE_WX
        assert opener.conns[0].closed


def test_plain_x11_is_route_x(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay()) as server:
        with _connect(X11_ENV, _Opener(server), _empty_proc(tmp_path)) as sess:
            assert sess.route == ls.ROUTE_X


def test_an_unprovable_owner_on_xwayland_refuses_as_route_wx(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay(xwayland=True, xres=False)) as server:
        opener = _Opener(server)
        refused = _refusal(X11_ENV, opener, _empty_proc(tmp_path))
        assert (refused.code, refused.verdict.kind, refused.verdict.route) == (
            ls.CODE_UNSUPPORTED_SESSION,
            desktop_session.KIND_WAYLAND,
            ls.ROUTE_WX,
        )
        assert opener.conns[0].closed


def test_an_xwayland_started_by_the_connection_is_caught(tmp_path: Path) -> None:
    root = _empty_proc(tmp_path)

    with FakeXServer(display=FakeDisplay()) as server:
        inner = _Opener(server)

        def opener(env: Any, *, deadline: float, clock: Any) -> xw.X11Connection:
            conn = inner(env, deadline=deadline, clock=clock)
            # A compositor that starts Xwayland on the first client.
            started = Path(root) / "900"
            started.mkdir()
            (started / "cmdline").write_bytes(b"Xwayland\0:97\0")
            return conn

        with _connect(X11_ENV, opener, root) as sess:
            assert sess.route == ls.ROUTE_WX
        assert inner.conns[0].closed


@pytest.mark.parametrize(
    ("display", "detail"),
    [
        (FakeDisplay(xres=False), x11_windows.ERR_NO_XRES),
        (FakeDisplay(own_pid=1), x11_windows.ERR_OWN_PID),
        (FakeDisplay(xres_version=(1, 0)), x11_windows.ERR_OLD_XRES.format(major=1, minor=0)),
    ],
)
def test_an_unprovable_owner_refuses_and_closes(
    tmp_path: Path, display: FakeDisplay, detail: str
) -> None:
    with FakeXServer(display=display) as server:
        opener = _Opener(server)
        refused = _refusal(X11_ENV, opener, _empty_proc(tmp_path))
        assert refused.code == ls.CODE_UNSUPPORTED_SESSION
        assert refused.verdict.kind == desktop_session.KIND_X11
        # Neither Wayland signal held, so the route is plain X11, refused all the same.
        assert refused.verdict.route == ls.ROUTE_X
        assert refused.verdict.reason == ls.R_OWNER.format(display=":97", detail=detail)
        assert opener.conns[0].closed


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (xw.X11ConnectError("nothing is listening"), ls.R_UNREACHABLE.format(display=":97")),
        (xw.X11ConnectionLost("reset"), ls.R_UNREACHABLE.format(display=":97")),
        (xw.X11ForeignSocket("another user's"), ls.R_FOREIGN_SOCKET.format(display=":97")),
        (
            xw.X11RefusedSocket("not used", desktop_peer.REFUSED_SANDBOXED),
            ls.R_REFUSED_SOCKET.format(display=":97", why=desktop_peer.REFUSED_SANDBOXED),
        ),
        (
            xw.X11AuthError("No protocol specified"),
            ls.R_AUTH.format(display=":97", reason="No protocol specified"),
        ),
        (
            xw.X11Timeout("late"),
            ls.R_TIMEOUT.format(display=":97", secs=xw.REQUEST_TIMEOUT_SECS),
        ),
        (xw.X11DisplayError(xw.DISPLAY_SCREEN), ls.R_SCREEN.format(display=":97")),
    ],
)
def test_a_failed_connection_is_no_desktop_session(
    tmp_path: Path, error: BaseException, expected: str
) -> None:
    refused = _refusal(X11_ENV, _Opener(error=error), _empty_proc(tmp_path))
    assert refused.code == ls.CODE_NO_DESKTOP_SESSION
    assert refused.verdict.reason == expected
    assert str(refused) == expected


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (xw.X11Timeout("late"), ls.CODE_NO_DESKTOP_SESSION),
        (xw.X11ConnectionLost("reset"), ls.CODE_NO_DESKTOP_SESSION),
        (
            xw.X11RequestError(code=1, major=98, minor=0, resource=0, sequence=1),
            ls.CODE_UNSUPPORTED_SESSION,
        ),
    ],
)
def test_a_failure_after_connecting_refuses_and_closes(
    tmp_path: Path, error: BaseException, code: str
) -> None:
    stub = _StubConn(error)
    refused = _refusal(X11_ENV, lambda env, *, deadline, clock: stub, _empty_proc(tmp_path))
    assert refused.code == code
    # The XWAYLAND question itself failed, so the route was never proven plain X11.
    assert refused.verdict.route == ls.ROUTE_NONE
    assert stub.closed


def test_connect_reads_the_cookie_only_through_open_display(tmp_path: Path) -> None:
    seen: list[dict[str, str]] = []

    def opener(env: Any, *, deadline: float, clock: Any) -> xw.X11Connection:
        seen.append(dict(env))
        raise xw.X11ConnectError("nothing is listening")

    env = {"DISPLAY": ":97", "XAUTHORITY": "/tmp/.Xauthority"}
    _refusal(env, opener, _empty_proc(tmp_path))
    assert seen == [env]


# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------


class _Bus:
    def __init__(self, state: atspi_bus.BusState | BaseException) -> None:
        self.state = state
        self.calls = 0
        self.proc_roots: list[str] = []
        self.x_conns: list[Any] = []

    def __call__(
        self, env: Any, *, uid: Any, deadline: float, clock: Any, proc_root: str, x_conn: Any = None
    ) -> atspi_bus.BusState:
        self.calls += 1
        self.proc_roots.append(proc_root)
        self.x_conns.append(x_conn)
        if isinstance(self.state, BaseException):
            raise self.state
        return self.state


def _classify(env: dict[str, str], opener: Any, proc_root: str, bus: Any) -> ls.SessionVerdict:
    return ls.classify(
        env,
        deadline=1e9,  # flake-ok: a deadline on the frozen _clock, never a real wait
        clock=_clock,
        proc_root=proc_root,
        uid=None,
        open_display=opener,
        bus_state=bus,
    )


def test_classify_reports_a_supported_session(tmp_path: Path) -> None:
    bus = _Bus(REACHABLE)
    proc_root = _empty_proc(tmp_path)
    with FakeXServer(display=FakeDisplay()) as server:
        opener = _Opener(server)
        verdict = _classify(X11_ENV, opener, proc_root, bus)
        assert opener.conns[0].closed
    # The probe reads the root window through the status read's own connection,
    # and the /proc scan through its /proc.
    assert bus.x_conns == [opener.conns[0]]
    assert bus.proc_roots == [proc_root]
    assert verdict == ls.SessionVerdict(
        supported=True,
        code="",
        kind=desktop_session.KIND_X11,
        reason="",
        route=ls.ROUTE_X,
        display=":97",
        vendor="Fake X Server",
        atspi=desktop_session.ATSPI_REACHABLE,
        atspi_enabled=True,
        xtest=True,
    )
    assert bus.calls == 1


def test_classify_records_a_missing_xtest(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay(xtest=False)) as server:
        verdict = _classify(X11_ENV, _Opener(server), _empty_proc(tmp_path), _Bus(REACHABLE))
    assert verdict.supported
    assert not verdict.xtest


@pytest.mark.parametrize(
    "state",
    [
        atspi_bus.BusState(atspi_bus.BUS_NOT_RUNNING, None, "not running"),
        atspi_bus.BusState(atspi_bus.BUS_ACTIVATABLE, None, "starts on first use"),
        atspi_bus.BusState(atspi_bus.BUS_NO_SESSION, None, "no session bus"),
        RuntimeError("broken"),
    ],
)
def test_classify_refuses_without_the_accessibility_bus(
    tmp_path: Path, state: atspi_bus.BusState | BaseException
) -> None:
    with FakeXServer(display=FakeDisplay()) as server:
        verdict = _classify(X11_ENV, _Opener(server), _empty_proc(tmp_path), _Bus(state))
    assert (verdict.supported, verdict.code, verdict.reason, verdict.route) == (
        False,
        ls.CODE_UNSUPPORTED_SESSION,
        ls.R_ATSPI,
        ls.ROUTE_X,
    )
    assert verdict.atspi == desktop_session.ATSPI_MISSING
    assert verdict.vendor == "Fake X Server"


def test_classify_says_the_search_for_the_accessibility_bus_did_not_finish(
    tmp_path: Path,
) -> None:
    # The call's error says the search stopped, so setup names the same reason.
    cut = atspi_bus.BusState(atspi_bus.BUS_SEARCH_CUT, None, atspi_bus.SEARCH_CUT_DETAIL)
    with FakeXServer(display=FakeDisplay()) as server:
        verdict = _classify(X11_ENV, _Opener(server), _empty_proc(tmp_path), _Bus(cut))
    assert (verdict.supported, verdict.code, verdict.reason) == (
        False,
        ls.CODE_UNSUPPORTED_SESSION,
        ls.R_ATSPI_SEARCH_CUT,
    )
    assert ls.R_ATSPI_SEARCH_CUT == atspi_bus.ERR_ATSPI_SEARCH_CUT
    assert verdict.atspi == desktop_session.ATSPI_MISSING


def test_classify_names_an_accessibility_bus_that_was_refused(tmp_path: Path) -> None:
    refused = atspi_bus.BusState(atspi_bus.BUS_REFUSED, None, desktop_peer.REFUSED_UNKNOWN)
    with FakeXServer(display=FakeDisplay()) as server:
        verdict = _classify(X11_ENV, _Opener(server), _empty_proc(tmp_path), _Bus(refused))
    assert (verdict.supported, verdict.code, verdict.reason) == (
        False,
        ls.CODE_UNSUPPORTED_SESSION,
        ls.R_ATSPI_REFUSED.format(why=desktop_peer.REFUSED_UNKNOWN),
    )
    assert verdict.atspi == desktop_session.ATSPI_MISSING


def test_a_search_that_refused_every_display_says_so(tmp_path: Path) -> None:
    found = desktop_session.DiscoveredEnv({}, desktop_peer.REFUSED_SANDBOXED)
    verdict = _refusal(found, _never, NO_PROC).verdict
    assert verdict.code == ls.CODE_NO_DESKTOP_SESSION
    assert verdict.reason == ls.R_DISPLAY_REFUSED.format(why=desktop_peer.REFUSED_SANDBOXED)
    # A plain environment with no display says only that.
    assert _env_verdict({}).reason == ls.R_NO_DISPLAY


def test_classify_never_touches_x_when_the_environment_refuses(tmp_path: Path) -> None:
    opener = _Opener(error=AssertionError("connected"))
    bus = _Bus(AssertionError("asked the bus"))
    verdict = _classify({}, opener, _empty_proc(tmp_path), bus)
    assert verdict.code == ls.CODE_NO_DESKTOP_SESSION
    assert (opener.calls, bus.calls) == (0, 0)


def test_classify_returns_a_refused_connection_as_its_verdict(tmp_path: Path) -> None:
    bus = _Bus(REACHABLE)
    verdict = _classify(
        X11_ENV, _Opener(error=xw.X11ConnectError("no")), _empty_proc(tmp_path), bus
    )
    assert verdict.reason == ls.R_UNREACHABLE.format(display=":97")
    assert bus.calls == 0


def test_classify_never_raises(tmp_path: Path) -> None:
    verdict = _classify(
        X11_ENV, _Opener(error=RuntimeError("boom")), _empty_proc(tmp_path), _Bus(REACHABLE)
    )
    assert verdict.code == ls.CODE_NO_DESKTOP_SESSION
    assert verdict.reason == ls.R_CHECK_FAILED.format(display=":97", error="RuntimeError")
    assert "boom" not in verdict.reason


def test_classify_turns_a_late_xtest_answer_into_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Late(_StubConn):
        def query_extension(self, name: str) -> xw.ExtensionInfo:
            if name == xw.EXT_XTEST:
                raise xw.X11Timeout("late")
            return xw.ExtensionInfo(False, 0, 0, 0)

    late = _Late(xw.X11Timeout("late"))
    monkeypatch.setattr(ls, "prove_owner_channel", lambda conn, *, own_pid=None: 148)
    verdict = _classify(
        X11_ENV, lambda env, *, deadline, clock: late, _empty_proc(tmp_path), _Bus(REACHABLE)
    )
    assert verdict.reason == ls.R_TIMEOUT.format(display=":97", secs=xw.REQUEST_TIMEOUT_SECS)
    assert late.closed


# ---------------------------------------------------------------------------
# setup_session_info
# ---------------------------------------------------------------------------


def _info(env: dict[str, str], **inject: Any) -> desktop_session.SessionInfo:
    return ls.setup_session_info(env, clock=_clock, uid=None, **inject)


def test_a_supported_session_reports_its_capabilities(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay()) as server:
        info = _info(
            X11_ENV,
            proc_root=_empty_proc(tmp_path),
            open_display=_Opener(server),
            bus_state=_Bus(REACHABLE),
        )
    assert info.supported
    assert info.kind == desktop_session.KIND_X11
    assert info.detail == "X11 display :97 (Fake X Server)"
    assert info.atspi == desktop_session.ATSPI_REACHABLE
    assert dict(info.capabilities) == {
        "observe_tree": True,
        "screenshot": True,
        "background_input": True,
        "foreground_input": True,
        "window_capture": True,
    }
    # The foreground_input claim reaches the operator as what it does to their desktop.
    assert info.limitations == (ls.LIMIT_FOREGROUND_INPUT,)


def test_a_supported_session_names_what_it_lacks(tmp_path: Path) -> None:
    off = atspi_bus.BusState(atspi_bus.BUS_REACHABLE, False, "running")
    with FakeXServer(display=FakeDisplay(xtest=False)) as server:
        info = _info(
            X11_ENV,
            proc_root=_empty_proc(tmp_path),
            open_display=_Opener(server),
            bus_state=_Bus(off),
        )
    assert info.supported
    assert info.capabilities["foreground_input"] is False
    assert info.limitations == (ls.LIMIT_ATSPI_OFF, ls.LIMIT_NO_XTEST)


@pytest.mark.parametrize(
    ("env", "kind", "reason"),
    [
        ({}, desktop_session.KIND_NONE, ls.R_NO_DISPLAY),
        (
            {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": "remote:0"},
            desktop_session.KIND_WAYLAND,
            ls.R_TCP.format(display="remote:0"),
        ),
        (
            {"DISPLAY": "remote:0"},
            desktop_session.KIND_X11,
            ls.R_TCP.format(display="remote:0"),
        ),
    ],
)
def test_a_refused_session_reports_no_capabilities(
    tmp_path: Path, env: dict[str, str], kind: str, reason: str
) -> None:
    info = _info(
        env,
        proc_root=_empty_proc(tmp_path),
        open_display=_Opener(error=AssertionError("connected")),
        bus_state=_Bus(AssertionError("asked the bus")),
    )
    assert not info.supported
    assert info.kind == kind
    assert dict(info.capabilities) == dict(desktop_session.NO_CAPS)
    assert info.limitations == (reason,)


def test_xwayland_reports_a_wayland_kind(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay(xwayland=True)) as server:
        info = _info(
            X11_ENV,
            proc_root=_empty_proc(tmp_path),
            open_display=_Opener(server),
            bus_state=_Bus(REACHABLE),
        )
    assert (info.supported, info.kind) == (True, desktop_session.KIND_WAYLAND)
    assert dict(info.capabilities) == {**desktop_session.NO_CAPS, "observe_tree": True}
    # No compositor socket is named, so no desktop check is kept for it.
    assert info.limitations == (ls.R_XWAYLAND.format(display=":97"), ls.LIMIT_UNNAMED_DESKTOP)


@pytest.mark.parametrize("env", [{"WAYLAND_DISPLAY": "wayland-0"}, {"XDG_SESSION_TYPE": "wayland"}])
def test_wayland_with_a_display_is_supported_without_touching_the_x_server(
    tmp_path: Path, env: dict[str, str]
) -> None:
    # Route wx by W: the bus alone decides, the X server is never opened, and the
    # session claims the tree alone, with no capture and no input of either kind.
    env = {**env, "DISPLAY": ":0"}
    bus = _Bus(REACHABLE)
    opener = _Opener(error=AssertionError("connected"))
    info = _info(env, proc_root=_empty_proc(tmp_path), open_display=opener, bus_state=bus)
    assert (info.supported, info.kind) == (True, desktop_session.KIND_WAYLAND)
    assert dict(info.capabilities) == {**desktop_session.NO_CAPS, "observe_tree": True}
    assert info.capabilities["window_capture"] is False
    assert info.limitations == (
        ls.R_WAYLAND_DISPLAY.format(display=":0"),
        ls.LIMIT_UNNAMED_DESKTOP,
    )
    assert (opener.calls, bus.calls) == (0, 1)
    assert bus.x_conns == [None], "a status read under W never hands the probe an X connection"


@pytest.mark.parametrize("route", [ls.ROUTE_WX, ls.ROUTE_WA, ls.ROUTE_NONE])
def test_no_route_but_plain_x11_ever_claims_raw_input(route: ls.Route) -> None:
    # Even a supported verdict claims no input and no capture off plain X11: on W
    # or XW the driver sends no raw input at all, and only wa and wx read a tree.
    verdict = ls.SessionVerdict(
        supported=True,
        code="",
        kind=desktop_session.KIND_WAYLAND,
        reason="",
        route=route,
        atspi=desktop_session.ATSPI_REACHABLE,
        xtest=True,
    )
    caps = ls.capabilities(verdict)
    assert caps == {
        **desktop_session.NO_CAPS,
        "observe_tree": route in (ls.ROUTE_WA, ls.ROUTE_WX),
    }
    assert caps["foreground_input"] is False and caps["background_input"] is False


@pytest.mark.parametrize("env", [{"WAYLAND_DISPLAY": "wayland-0"}, {"XDG_SESSION_TYPE": "wayland"}])
def test_wayland_with_no_x_server_is_supported_once_the_bus_answers(
    tmp_path: Path, env: dict[str, str]
) -> None:
    # Route wa has no X server to ask, so the AT-SPI bus alone decides, and the
    # session claims the tree and nothing else.
    off = atspi_bus.BusState(atspi_bus.BUS_REACHABLE, False, "running")
    bus = _Bus(off)
    opener = _Opener(error=AssertionError("connected"))
    proc_root = _empty_proc(tmp_path)
    verdict = _classify(env, opener, proc_root, bus)
    assert (verdict.supported, verdict.code, verdict.kind, verdict.route) == (
        True,
        "",
        desktop_session.KIND_WAYLAND,
        ls.ROUTE_WA,
    )
    assert (verdict.atspi, verdict.atspi_enabled) == (desktop_session.ATSPI_REACHABLE, False)
    info = _info(env, proc_root=proc_root, open_display=opener, bus_state=bus)
    assert (info.supported, info.kind, info.detail) == (
        True,
        desktop_session.KIND_WAYLAND,
        "Wayland session",
    )
    assert dict(info.capabilities) == {**desktop_session.NO_CAPS, "observe_tree": True}
    assert info.limitations == (ls.R_WAYLAND, ls.LIMIT_ATSPI_OFF, ls.LIMIT_UNNAMED_DESKTOP)
    assert (opener.calls, bus.calls) == (0, 2)


@pytest.mark.parametrize(
    "state",
    [
        atspi_bus.BusState(atspi_bus.BUS_NOT_RUNNING, None, "not running"),
        RuntimeError("bus probe fault"),
    ],
)
def test_wayland_with_no_x_server_and_no_bus_is_unsupported(
    tmp_path: Path, state: atspi_bus.BusState | BaseException
) -> None:
    info = _info(
        {"WAYLAND_DISPLAY": "wayland-0"},
        proc_root=_empty_proc(tmp_path),
        open_display=_Opener(error=AssertionError("connected")),
        bus_state=_Bus(state),
    )
    assert (info.supported, info.kind, info.atspi) == (
        False,
        desktop_session.KIND_WAYLAND,
        desktop_session.ATSPI_MISSING,
    )
    assert dict(info.capabilities) == dict(desktop_session.NO_CAPS)
    assert info.limitations == (ls.R_ATSPI,)


def test_only_plain_x11_with_xtest_claims_foreground_input() -> None:
    def claimed(xtest: bool) -> dict[str, bool]:
        return ls.capabilities(
            ls.SessionVerdict(
                supported=True,
                code="",
                kind=desktop_session.KIND_X11,
                reason="",
                route=ls.ROUTE_X,
                xtest=xtest,
            )
        )

    assert claimed(True) == {
        "observe_tree": True,
        "screenshot": True,
        "background_input": True,
        "foreground_input": True,
        "window_capture": True,
    }
    assert claimed(False)["foreground_input"] is False


@pytest.mark.parametrize(
    "env",
    [
        {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
        {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"},
        {"WAYLAND_DISPLAY": "wayland-0"},
    ],
)
def test_a_status_read_on_wayland_never_reaches_the_x_socket(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    # The driver's own status read, with the real classifier and the real
    # opener: a connect could start an on-demand Xwayland. Only the bus probe is
    # a stub, so no test reaches a session bus of the host.
    def reached(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("a status read on Wayland reached the X server")

    def classify(env: Any, **kwargs: Any) -> ls.SessionVerdict:
        missing = atspi_bus.BusState(atspi_bus.BUS_NOT_RUNNING, None, "not running")
        return ls.classify(env, bus_state=_Bus(missing), **kwargs)

    monkeypatch.setattr(xw, "read_cookie", reached)
    monkeypatch.setattr(xw, "connect_socket", reached)
    status = LinuxBackend(env=env, clock=_clock, classify=classify).status()
    # The bus alone decides on wa and wx, and here it is not running.
    assert (status.supported, status.reason) == (False, ls.R_ATSPI)


def test_the_environment_is_only_read(tmp_path: Path) -> None:
    env = {"DISPLAY": "remote:0", "XAUTHORITY": "/tmp/.Xauthority"}
    before = dict(env)
    _info(env, proc_root=_empty_proc(tmp_path))
    assert env == before
