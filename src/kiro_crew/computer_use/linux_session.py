"""Which desktop sessions Kiro Crew's built-in Linux driver works on, and why not.

The driver works only on a plain X11 server it reaches through a local socket,
with the accessibility (AT-SPI) bus running. Everything else gets a typed refusal
with a sentence the user can act on:

* a Wayland session (``WAYLAND_DISPLAY`` set or ``XDG_SESSION_TYPE=wayland``) and
  an Xwayland server are ``unsupported_session``: the driver's window, input and
  capture model is X11's, and Xwayland shows only part of a Wayland desktop;
* a missing, malformed or unreachable ``DISPLAY`` is ``no_desktop_session``,
  which a user fixes by starting Kiro Crew inside the graphical session;
* a display over the network, a server that cannot prove which process owns a
  window, and a session without the AT-SPI bus are ``unsupported_session``.

The checks run in a fixed order so the cheapest one that can refuse runs first,
and the environment checks alone never open a connection. The two codes equal
``setup.PROBLEM_UNSUPPORTED_SESSION`` and ``setup.PROBLEM_NO_DESKTOP_SESSION``.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read
from kiro_crew.computer_use import atspi_tree, desktop_session
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.types import PLATFORM_LINUX, REFUSAL_UNSUPPORTED, ComputerUseError
from kiro_crew.computer_use.x11_windows import OwnerUnprovable, prove_owner_channel

CODE_UNSUPPORTED_SESSION = "unsupported_session"
CODE_NO_DESKTOP_SESSION = "no_desktop_session"

#: The whole classification for setup: the X handshake, three requests and the
#: session-bus questions.
CLASSIFY_DEADLINE_SECS = 3.0
#: Numeric /proc entries read when looking for an Xwayland process. A scan that
#: reaches this many proves nothing, so the display is refused.
MAX_PROC_SCAN = 32768
#: Bytes of one /proc/<pid>/cmdline read.
MAX_CMDLINE_BYTES = 65536
#: Bytes of one /proc/<pid>/comm read: the kernel's 15-character name and a newline.
MAX_COMM_BYTES = 64
#: Characters of DISPLAY a refusal repeats.
_MAX_DISPLAY_CHARS = 64
_XWAYLAND = b"Xwayland"


class ProcScanIncomplete(Exception):
    """The Xwayland scan of /proc stopped at its cap or its deadline: no verdict."""


# ---------------------------------------------------------------------------
# Reasons
# ---------------------------------------------------------------------------

R_WAYLAND = (
    "Kiro Crew's built-in Linux driver needs an X11 desktop session, and this is a Wayland "
    'session. Log in with an X11 session (for example "GNOME on Xorg" on the login '
    "screen), or set the computer-use driver to auto to use the open-source driver, which "
    "supports XWayland apps."
)
R_XWAYLAND = (
    "Kiro Crew's built-in Linux driver needs a plain X11 server, and DISPLAY {display} is "
    "Xwayland on a Wayland desktop. Log in with an X11 session, or set the computer-use "
    "driver to auto to use the open-source driver."
)
R_NO_DISPLAY = (
    "no X11 display was found: DISPLAY is not set. Start Kiro Crew from inside your "
    "graphical session, so it sees DISPLAY."
)
R_TCP = (
    "DISPLAY {display} names an X server over the network, which Kiro Crew does not use. "
    "Run Kiro Crew on the computer whose desktop it should control, with a local DISPLAY "
    "such as :0."
)
R_PATH = (
    "DISPLAY {display} names an X server by a socket path, which Kiro Crew does not use. "
    "Run Kiro Crew inside an X11 desktop session, with a local DISPLAY such as :0."
)
R_MALFORMED = (
    "DISPLAY {display} is not a display name Kiro Crew can read. Start Kiro Crew from "
    "inside your graphical session, so it sees a DISPLAY such as :0."
)
R_SCREEN = (
    "DISPLAY {display} names a screen the X server does not have. Use the screen number "
    "of your desktop, such as :0.0."
)
R_UNREACHABLE = (
    "could not reach the X server for DISPLAY {display}. Start Kiro Crew from inside your "
    "graphical session, or check that the X server is running."
)
R_FOREIGN_SOCKET = (
    "could not reach the X server for DISPLAY {display}: its abstract socket belongs to "
    "another user, so Kiro Crew sent nothing there, and nothing is listening at its "
    "path. Check that the X server of your session is running."
)
R_AUTH = (
    "the X server for DISPLAY {display} refused the connection ({reason}). Check that "
    "XAUTHORITY points at this session's authority file."
)
R_TIMEOUT = "the X server for DISPLAY {display} did not answer within {secs:.0f} seconds."
R_PROC_SCAN = (
    "Kiro Crew could not finish checking whether DISPLAY {display} is Xwayland: the list "
    "of running processes was too long or too slow to read, so it will not drive this "
    "display. Try again when the computer is less busy."
)
R_OWNER = (
    "the X server for DISPLAY {display} cannot prove which process owns a window "
    "({detail}), so Kiro Crew will not drive any window on it."
)
R_CHECK_FAILED = "the X server for DISPLAY {display} could not be checked ({error})."
R_ATSPI = atspi_tree.ERR_ATSPI_NOT_RUNNING

LIMIT_ATSPI_OFF = (
    "desktop accessibility is turned off in this session, so some apps (Chromium and "
    "Electron among them) publish no controls until it is turned on"
)
LIMIT_NO_XTEST = (
    "the X server has no XTEST extension, so key presses, typing into controls that "
    "cannot take text directly, and global clicks are not available"
)

_OWNER_DETAIL_REFUSED = "the X-Resource extension refused a request ({name})"

# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionVerdict:
    """What the session checks found. ``code`` is empty when the session is supported."""

    supported: bool
    code: str
    kind: str
    reason: str
    display: str = ""
    vendor: str = ""
    atspi: str = desktop_session.ATSPI_NOT_APPLICABLE
    atspi_enabled: bool | None = None
    xtest: bool = False


def refusal_text(verdict: SessionVerdict) -> str:
    """The sentence a refused tool call returns for *verdict*."""
    if verdict.code == CODE_UNSUPPORTED_SESSION:
        return REFUSAL_UNSUPPORTED.format(platform=PLATFORM_LINUX, reason=verdict.reason)
    return verdict.reason


class SessionRefused(ComputerUseError):
    """The session cannot run the driver. ``str`` is :func:`refusal_text` of the verdict."""

    def __init__(self, verdict: SessionVerdict) -> None:
        super().__init__(refusal_text(verdict))
        self.verdict = verdict
        self.code = verdict.code


@dataclass
class X11Session:
    """One proven X connection for one dispatch, with the X-Resource opcode it proved."""

    conn: xw.X11Connection
    xres_opcode: int
    display: str

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> X11Session:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _shown(raw: str) -> str:
    """DISPLAY as a refusal repeats it: printable ASCII only, and short."""
    return "".join(ch for ch in raw[:_MAX_DISPLAY_CHARS] if ch.isascii() and ch.isprintable())


def _no_desktop(reason: str, display: str = "") -> SessionVerdict:
    return SessionVerdict(
        supported=False,
        code=CODE_NO_DESKTOP_SESSION,
        kind=desktop_session.KIND_NONE,
        reason=reason,
        display=display,
    )


def _unsupported(reason: str, *, kind: str, display: str = "", **found: Any) -> SessionVerdict:
    return SessionVerdict(
        supported=False,
        code=CODE_UNSUPPORTED_SESSION,
        kind=kind,
        reason=reason,
        display=display,
        **found,
    )


def _xwayland_verdict(raw: str) -> SessionVerdict:
    return _unsupported(
        R_XWAYLAND.format(display=_shown(raw)), kind=desktop_session.KIND_WAYLAND, display=raw
    )


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------


def classify_env(env: Mapping[str, str]) -> SessionVerdict | None:
    """The refusal the environment alone gives, or ``None`` to go on and connect."""
    raw = env.get("DISPLAY", "")
    if env.get("WAYLAND_DISPLAY", "") or env.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return _unsupported(R_WAYLAND, kind=desktop_session.KIND_WAYLAND, display=raw)
    if not raw:
        return _no_desktop(R_NO_DISPLAY)
    try:
        xw.parse_display(raw)
    except xw.X11DisplayError as exc:
        shown = _shown(raw)
        if exc.kind == xw.DISPLAY_TCP:
            return _unsupported(
                R_TCP.format(display=shown), kind=desktop_session.KIND_X11, display=raw
            )
        if exc.kind == xw.DISPLAY_PATH:
            return _unsupported(
                R_PATH.format(display=shown), kind=desktop_session.KIND_X11, display=raw
            )
        return _no_desktop(R_MALFORMED.format(display=shown), raw)
    return None


def _cmdline(proc_dir: str) -> list[bytes]:
    try:
        with open(os.path.join(proc_dir, "cmdline"), "rb") as handle:
            data = bounded_read(handle, MAX_CMDLINE_BYTES)
    except OSError:
        return []
    return data.split(b"\0")


def _comm(proc_dir: str) -> bytes | None:
    """The process's kernel name, or None when it cannot be read."""
    try:
        with open(os.path.join(proc_dir, "comm"), "rb") as handle:
            return bounded_read(handle, MAX_COMM_BYTES).rstrip(b"\n")
    except OSError:
        return None


def xwayland_names_display(
    number: int,
    *,
    proc_root: str = "/proc",
    uid: int | None,
    deadline: float = math.inf,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Whether a process of *uid* runs ``Xwayland`` with ``:<number>`` as an argument.

    Xwayland identifies itself as an ordinary X.Org server, and on some versions
    answers no XWAYLAND extension query, so its command line is the other proof.
    Only *uid*'s processes count: a Wayland compositor starts Xwayland as the
    user, and another user's process says nothing about this display. With no
    *uid* (no POSIX ids here) every process counts, which can only refuse more.

    The command line is read only where the kernel name is ``Xwayland`` or cannot
    be read: reading another process's command line waits on its memory lock,
    which a busy process can hold, and its name never does. A scan that reaches
    :data:`MAX_PROC_SCAN` entries or *deadline* raises :class:`ProcScanIncomplete`.
    """
    wanted = f":{number}".encode("ascii")
    try:
        entries = os.scandir(proc_root)
    except OSError:
        return False
    scanned = 0
    with entries:
        for entry in entries:
            if not (entry.name.isascii() and entry.name.isdecimal()):
                continue
            scanned += 1
            if scanned > MAX_PROC_SCAN or clock() >= deadline:
                raise ProcScanIncomplete()
            try:
                if uid is not None and entry.stat(follow_symlinks=False).st_uid != uid:
                    continue
            except OSError:
                continue
            comm = _comm(entry.path)
            if comm is not None and comm != _XWAYLAND:
                continue
            argv = _cmdline(entry.path)
            if argv and os.path.basename(argv[0]) == _XWAYLAND and wanted in argv[1:]:
                return True
    return False


def _refuse_xwayland(
    number: int,
    raw: str,
    *,
    proc_root: str,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
) -> None:
    """Raise :class:`SessionRefused` when /proc shows Xwayland on this display, or
    when the scan could not finish."""
    try:
        found = xwayland_names_display(
            number, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock
        )
    except ProcScanIncomplete:
        reason = R_PROC_SCAN.format(display=_shown(raw))
        raise SessionRefused(
            _unsupported(reason, kind=desktop_session.KIND_X11, display=raw)
        ) from None
    if found:
        raise SessionRefused(_xwayland_verdict(raw))


def _open(
    env: Mapping[str, str],
    raw: str,
    *,
    deadline: float,
    clock: Callable[[], float],
    open_display: Callable[..., xw.X11Connection],
) -> xw.X11Connection:
    shown = _shown(raw)
    try:
        return open_display(env, deadline=deadline, clock=clock)
    except xw.X11DisplayError:
        raise SessionRefused(_no_desktop(R_SCREEN.format(display=shown), raw)) from None
    except xw.X11AuthError as exc:
        raise SessionRefused(
            _no_desktop(R_AUTH.format(display=shown, reason=exc.reason), raw)
        ) from None
    except xw.X11Timeout:
        raise SessionRefused(
            _no_desktop(R_TIMEOUT.format(display=shown, secs=xw.REQUEST_TIMEOUT_SECS), raw)
        ) from None
    except xw.X11ForeignSocket:
        raise SessionRefused(_no_desktop(R_FOREIGN_SOCKET.format(display=shown), raw)) from None
    except (xw.X11ConnectError, xw.X11ConnectionLost):
        raise SessionRefused(_no_desktop(R_UNREACHABLE.format(display=shown), raw)) from None


def _prove(
    conn: xw.X11Connection,
    raw: str,
    *,
    proc_root: str,
    uid: int | None,
    own_pid: int | None,
    number: int,
    deadline: float,
    clock: Callable[[], float],
) -> int:
    shown = _shown(raw)
    try:
        if conn.query_extension(xw.EXT_XWAYLAND).present:
            raise SessionRefused(_xwayland_verdict(raw))
        # Again after connecting: a compositor can start Xwayland on the first client.
        _refuse_xwayland(number, raw, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock)
        return prove_owner_channel(conn, own_pid=own_pid)
    except OwnerUnprovable as exc:
        detail = str(exc)
    except xw.X11RequestError as exc:
        detail = _OWNER_DETAIL_REFUSED.format(name=exc.name)
    except xw.X11Timeout:
        raise SessionRefused(
            _no_desktop(R_TIMEOUT.format(display=shown, secs=xw.REQUEST_TIMEOUT_SECS), raw)
        ) from None
    except xw.X11ConnectionLost:
        raise SessionRefused(_no_desktop(R_UNREACHABLE.format(display=shown), raw)) from None
    raise SessionRefused(
        _unsupported(
            R_OWNER.format(display=shown, detail=detail), kind=desktop_session.KIND_X11, display=raw
        )
    )


def connect(
    env: Mapping[str, str],
    *,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    proc_root: str = "/proc",
    uid: int | None = None,
    own_pid: int | None = None,
    open_display: Callable[..., xw.X11Connection] = xw.open_display,
) -> X11Session:
    """Open and prove one X connection, or raise :class:`SessionRefused`.

    Order: the environment, a running Xwayland that names this display, the
    connection, the XWAYLAND extension, the Xwayland process again, and the
    X-Resource owner proof. Any refusal closes the connection first.
    """
    refused = classify_env(env)
    if refused is not None:
        raise SessionRefused(refused)
    raw = env["DISPLAY"]
    number = xw.parse_display(raw).number
    if uid is None:
        uid = platform_compat.effective_uid()
    _refuse_xwayland(number, raw, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock)
    conn = _open(env, raw, deadline=deadline, clock=clock, open_display=open_display)
    try:
        xres = _prove(
            conn,
            raw,
            proc_root=proc_root,
            uid=uid,
            own_pid=own_pid,
            number=number,
            deadline=deadline,
            clock=clock,
        )
    except BaseException:
        conn.close()
        raise
    return X11Session(conn=conn, xres_opcode=xres, display=raw)


def classify(
    env: Mapping[str, str],
    *,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    proc_root: str = "/proc",
    uid: int | None = None,
    own_pid: int | None = None,
    open_display: Callable[..., xw.X11Connection] = xw.open_display,
    bus_state: Callable[..., atspi_tree.BusState] = atspi_tree.bus_state,
) -> SessionVerdict:
    """The whole verdict: the X server, then the AT-SPI bus. Never raises.

    Nothing touches X when the environment alone refuses.
    """
    refused = classify_env(env)
    if refused is not None:
        return refused
    raw = env.get("DISPLAY", "")
    if uid is None:
        uid = platform_compat.effective_uid()
    try:
        sess = connect(
            env,
            deadline=deadline,
            clock=clock,
            proc_root=proc_root,
            uid=uid,
            own_pid=own_pid,
            open_display=open_display,
        )
        try:
            vendor = sess.conn.setup.vendor
            xtest = sess.conn.query_extension(xw.EXT_XTEST).present
        finally:
            sess.close()
    except SessionRefused as exc:
        return exc.verdict
    except xw.X11Timeout:
        return _no_desktop(R_TIMEOUT.format(display=_shown(raw), secs=xw.REQUEST_TIMEOUT_SECS), raw)
    except Exception as exc:  # noqa: BLE001 - setup must always get a verdict
        return _no_desktop(
            R_CHECK_FAILED.format(display=_shown(raw), error=type(exc).__name__), raw
        )
    try:
        bus = bus_state(env, uid=uid, deadline=deadline, clock=clock)
        reachable = bus.state == atspi_tree.BUS_REACHABLE
        enabled = bus.enabled
    except Exception:  # noqa: BLE001 - an unreadable bus is a missing bus
        reachable, enabled = False, None
    if not reachable:
        return _unsupported(
            R_ATSPI,
            kind=desktop_session.KIND_X11,
            display=raw,
            vendor=vendor,
            atspi=desktop_session.ATSPI_MISSING,
            xtest=xtest,
        )
    return SessionVerdict(
        supported=True,
        code="",
        kind=desktop_session.KIND_X11,
        reason="",
        display=raw,
        vendor=vendor,
        atspi=desktop_session.ATSPI_REACHABLE,
        atspi_enabled=enabled,
        xtest=xtest,
    )


def _detail(verdict: SessionVerdict) -> str:
    shown = _shown(verdict.display)
    if verdict.kind == desktop_session.KIND_WAYLAND:
        return f"Wayland session (DISPLAY {shown})" if shown else "Wayland session"
    if not shown:
        return "no X11 display"
    detail = f"X11 display {shown}"
    return f"{detail} ({verdict.vendor})" if verdict.vendor else detail


def setup_session_info(
    env: Mapping[str, str] | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
    **inject: Any,
) -> desktop_session.SessionInfo:
    """The session as the setup document reports it for the built-in Linux driver.

    *env* defaults to ``os.environ``, which is only read. *inject* reaches
    :func:`classify` (``proc_root``, ``uid``, ``open_display``, ``bus_state``).
    """
    verdict = classify(
        os.environ if env is None else env,
        deadline=clock() + CLASSIFY_DEADLINE_SECS,
        clock=clock,
        **inject,
    )
    if verdict.supported:
        limits: list[str] = []
        if verdict.atspi_enabled is False:
            limits.append(LIMIT_ATSPI_OFF)
        if not verdict.xtest:
            limits.append(LIMIT_NO_XTEST)
        return desktop_session.SessionInfo(
            kind=desktop_session.KIND_X11,
            detail=_detail(verdict),
            supported=True,
            atspi=desktop_session.ATSPI_REACHABLE,
            capabilities={
                **desktop_session.NO_CAPS,
                "observe_tree": True,
                "screenshot": True,
                "background_input": True,
                "foreground_input": verdict.xtest,
                "window_capture": True,
            },
            limitations=tuple(limits),
        )
    kind = desktop_session.KIND_NONE if verdict.code == CODE_NO_DESKTOP_SESSION else verdict.kind
    return desktop_session.SessionInfo(
        kind=kind,
        detail=_detail(verdict),
        supported=False,
        atspi=verdict.atspi,
        capabilities=dict(desktop_session.NO_CAPS),
        limitations=(verdict.reason,),
    )


__all__ = [
    "CLASSIFY_DEADLINE_SECS",
    "CODE_NO_DESKTOP_SESSION",
    "CODE_UNSUPPORTED_SESSION",
    "LIMIT_ATSPI_OFF",
    "LIMIT_NO_XTEST",
    "MAX_CMDLINE_BYTES",
    "MAX_COMM_BYTES",
    "MAX_PROC_SCAN",
    "ProcScanIncomplete",
    "SessionRefused",
    "SessionVerdict",
    "X11Session",
    "classify",
    "classify_env",
    "connect",
    "refusal_text",
    "setup_session_info",
    "xwayland_names_display",
]
