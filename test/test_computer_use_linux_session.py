"""Tests for the built-in Linux driver's session classification (``linux_session.py``).

The X server is the fake one over ``socket.socketpair()``, handshaken with a frozen
clock and a far deadline; a stub connection stands in where a test needs a request
to time out, so nothing waits on the real clock. /proc trees are written under
``tmp_path`` and handed in through ``proc_root``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import DEFAULT_XRES_OPCODE, FakeDisplay, FakeXServer, connect_fake

from kiro_crew.computer_use import atspi_tree, desktop_session
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import x11_windows
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.types import PLATFORM_LINUX, REFUSAL_UNSUPPORTED, ComputerUseError

X11_ENV = {"DISPLAY": ":97"}
REACHABLE = atspi_tree.BusState(atspi_tree.BUS_REACHABLE, True, "running")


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


# ---------------------------------------------------------------------------
# The environment alone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [
        {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
        {"WAYLAND_DISPLAY": "wayland-0"},
        {"XDG_SESSION_TYPE": "Wayland", "DISPLAY": ":0"},
    ],
)
def test_a_wayland_session_is_unsupported(env: dict[str, str]) -> None:
    verdict = ls.classify_env(env)
    assert verdict is not None
    assert (verdict.supported, verdict.code, verdict.kind) == (
        False,
        ls.CODE_UNSUPPORTED_SESSION,
        desktop_session.KIND_WAYLAND,
    )
    assert verdict.reason == ls.R_WAYLAND


def test_no_display_is_no_desktop_session() -> None:
    verdict = ls.classify_env({"XDG_SESSION_TYPE": "x11"})
    assert verdict is not None
    assert (verdict.code, verdict.kind, verdict.reason) == (
        ls.CODE_NO_DESKTOP_SESSION,
        desktop_session.KIND_NONE,
        ls.R_NO_DISPLAY,
    )


@pytest.mark.parametrize(
    ("display", "code", "template"),
    [
        ("localhost:0", ls.CODE_UNSUPPORTED_SESSION, ls.R_TCP),
        ("10.0.0.5:10.0", ls.CODE_UNSUPPORTED_SESSION, ls.R_TCP),
        ("/private/tmp/launch-abc/org.xquartz:0", ls.CODE_UNSUPPORTED_SESSION, ls.R_PATH),
        ("not-a-display", ls.CODE_NO_DESKTOP_SESSION, ls.R_MALFORMED),
        (":x", ls.CODE_NO_DESKTOP_SESSION, ls.R_MALFORMED),
    ],
)
def test_a_display_that_is_not_local_is_refused_by_kind(
    display: str, code: str, template: str
) -> None:
    verdict = ls.classify_env({"DISPLAY": display})
    assert verdict is not None
    assert verdict.code == code
    assert verdict.reason == template.format(display=display)


@pytest.mark.parametrize("display", [":0", ":97.0", "unix:1"])
def test_a_local_display_goes_on_to_connect(display: str) -> None:
    assert ls.classify_env({"DISPLAY": display, "XDG_SESSION_TYPE": "x11"}) is None


def test_a_display_a_refusal_repeats_is_cut_to_printable_ascii() -> None:
    raw = "host\x1b[31m:0" + "x" * 200
    verdict = ls.classify_env({"DISPLAY": raw})
    assert verdict is not None
    assert "\x1b" not in verdict.reason
    assert "x" * 100 not in verdict.reason


def test_refusal_text_formats_only_unsupported_sessions() -> None:
    wayland = ls.classify_env({"WAYLAND_DISPLAY": "wayland-0"})
    none = ls.classify_env({})
    assert wayland is not None and none is not None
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


def test_a_running_xwayland_refuses_before_connecting(tmp_path: Path) -> None:
    root = _proc(tmp_path, ("812", b"/usr/bin/Xwayland\0:97\0"))
    opener = _Opener(error=AssertionError("connected"))
    refused = _refusal(X11_ENV, opener, root)
    assert refused.verdict.kind == desktop_session.KIND_WAYLAND
    assert refused.verdict.reason == ls.R_XWAYLAND.format(display=":97")
    assert opener.calls == 0


def test_the_xwayland_extension_refuses_and_closes(tmp_path: Path) -> None:
    with FakeXServer(display=FakeDisplay(xwayland=True)) as server:
        opener = _Opener(server)
        refused = _refusal(X11_ENV, opener, _empty_proc(tmp_path))
        assert refused.code == ls.CODE_UNSUPPORTED_SESSION
        assert refused.verdict.reason == ls.R_XWAYLAND.format(display=":97")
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

        refused = _refusal(X11_ENV, opener, root)
        assert refused.verdict.kind == desktop_session.KIND_WAYLAND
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
        assert refused.verdict.reason == ls.R_OWNER.format(display=":97", detail=detail)
        assert opener.conns[0].closed


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (xw.X11ConnectError("nothing is listening"), ls.R_UNREACHABLE.format(display=":97")),
        (xw.X11ConnectionLost("reset"), ls.R_UNREACHABLE.format(display=":97")),
        (xw.X11ForeignSocket("another user's"), ls.R_FOREIGN_SOCKET.format(display=":97")),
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
    def __init__(self, state: atspi_tree.BusState | BaseException) -> None:
        self.state = state
        self.calls = 0

    def __call__(self, env: Any, *, uid: Any, deadline: float, clock: Any) -> atspi_tree.BusState:
        self.calls += 1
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
    with FakeXServer(display=FakeDisplay()) as server:
        opener = _Opener(server)
        verdict = _classify(X11_ENV, opener, _empty_proc(tmp_path), bus)
        assert opener.conns[0].closed
    assert verdict == ls.SessionVerdict(
        supported=True,
        code="",
        kind=desktop_session.KIND_X11,
        reason="",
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
        atspi_tree.BusState(atspi_tree.BUS_NOT_RUNNING, None, "not running"),
        atspi_tree.BusState(atspi_tree.BUS_ACTIVATABLE, None, "starts on first use"),
        atspi_tree.BusState(atspi_tree.BUS_NO_SESSION, None, "no session bus"),
        RuntimeError("broken"),
    ],
)
def test_classify_refuses_without_the_accessibility_bus(
    tmp_path: Path, state: atspi_tree.BusState | BaseException
) -> None:
    with FakeXServer(display=FakeDisplay()) as server:
        verdict = _classify(X11_ENV, _Opener(server), _empty_proc(tmp_path), _Bus(state))
    assert (verdict.supported, verdict.code, verdict.reason) == (
        False,
        ls.CODE_UNSUPPORTED_SESSION,
        ls.R_ATSPI,
    )
    assert verdict.atspi == desktop_session.ATSPI_MISSING
    assert verdict.vendor == "Fake X Server"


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
    assert info.limitations == ()


def test_a_supported_session_names_what_it_lacks(tmp_path: Path) -> None:
    off = atspi_tree.BusState(atspi_tree.BUS_REACHABLE, False, "running")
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
            {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
            desktop_session.KIND_WAYLAND,
            ls.R_WAYLAND,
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
    assert info.kind == desktop_session.KIND_WAYLAND
    assert info.limitations == (ls.R_XWAYLAND.format(display=":97"),)


def test_the_environment_is_only_read(tmp_path: Path) -> None:
    env = {"DISPLAY": "remote:0", "XAUTHORITY": "/tmp/.Xauthority"}
    before = dict(env)
    _info(env, proc_root=_empty_proc(tmp_path))
    assert env == before
