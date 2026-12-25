"""Which desktop sessions Kiro Crew's built-in Linux driver works on, and why not.

The session's kind (its ``DISPLAY`` and whether it is Wayland) comes from
:func:`desktop_session.env_facts`, the one place that reads it from the
environment. This module adds what only /proc or the X server can show, and gives
every session a typed route. Each Wayland signal only ever turns a route off:

* **W**: ``WAYLAND_DISPLAY`` is set, or ``XDG_SESSION_TYPE=wayland``;
* **XW**: ``DISPLAY`` is served by Xwayland, shown by a running ``Xwayland`` of
  this user that names the display, or by the server's ``XWAYLAND`` extension.
  The extension is asked only when W is false, so a Wayland session never
  touches the X socket for it, since a connection can start an on-demand Xwayland.

The routes are ``x`` (plain X11: no W and no XW, the only route with raw X
input), ``wx`` (W or XW, with a local ``DISPLAY``), ``wa`` (W with no ``DISPLAY``)
and ``none``. ``x`` drives windows fully. ``wa`` has no X server, so the driver
reads each window as an AT-SPI frame and acts on its controls only. ``wx``
observes: X clients come from the X server with no raw input, and windows with no
X window come from AT-SPI frames. Both are supported once the AT-SPI bus answers
and claim the tree alone, and a status read under W never connects to the X
server. :func:`env_route` tells a driver what the environment alone proves, and
:func:`connect` gives each call's X connection the route it proved. No route but
``x`` ever claims raw input or capture.

Every other session gets a typed refusal with a sentence the user can act on:

* a missing, malformed or unreachable ``DISPLAY`` is ``no_desktop_session``,
  which a user fixes by starting Kiro Crew inside the graphical session;
* a display over the network or by a socket path, a server that cannot prove
  which process owns a window, and a session without the AT-SPI bus are
  ``unsupported_session``.

A ``DISPLAY`` that is not a local display gets the same refusal on a Wayland
session as on X11: Kiro Crew does not use that server on either, so the advice
for an X server nested in a Wayland session would only lead to the same refusal.

The checks run in a fixed order so the cheapest one that can refuse runs first,
and the environment checks alone never open a connection. The two codes equal
``setup.PROBLEM_UNSUPPORTED_SESSION`` and ``setup.PROBLEM_NO_DESKTOP_SESSION``.

A gateway the desktop login did not start, such as a service, has none of those
variables. ``x11_discovery`` finds that user's display and cookie, using this
module's /proc scan (:func:`server_argvs`), and its answer reaches these checks as
the environment, so a display it finds is classified like any other. The AT-SPI bus
is ``atspi_bus``'s to find: it is asked with this module's /proc root and, while
the X connection is open, that connection, whose root window can name the bus.

A compositor's socket path is built from the session's own names, and a program's
name is cut from its command line, with ``posixpath`` on every host: both name a
place on the Linux desktop, so a host whose separator differs computes the same
session and the same setup document. A file this module opens under a /proc root
the caller passes keeps ``os.path``, the spelling of the host that opens it.
"""

from __future__ import annotations

import contextlib
import functools
import math
import os
import posixpath
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal, TypeVar

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read
from kiro_crew.computer_use import atspi_bus, desktop_peer, desktop_session
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.types import PLATFORM_LINUX, REFUSAL_UNSUPPORTED, ComputerUseError
from kiro_crew.computer_use.x11_windows import OwnerUnprovable, prove_owner_channel

CODE_UNSUPPORTED_SESSION = "unsupported_session"
CODE_NO_DESKTOP_SESSION = "no_desktop_session"

#: Plain X11: no Wayland signal and not Xwayland. The tree, capture and raw X input.
ROUTE_X: Final = "x"
#: A Wayland signal or an Xwayland server, with ``DISPLAY`` set: observed, never raw input.
ROUTE_WX: Final = "wx"
#: A Wayland signal with no ``DISPLAY``: no X server, so windows are read as AT-SPI frames.
ROUTE_WA: Final = "wa"
#: No route: no display, a display Kiro Crew does not use, or a check that did not finish.
ROUTE_NONE: Final = "none"
Route = Literal["x", "wx", "wa", "none"]
_T = TypeVar("_T")

#: The whole classification for setup: the X handshake, three requests and the
#: session-bus questions.
CLASSIFY_DEADLINE_SECS = 3.0
#: This user's /proc entries read when looking for an X server process; another
#: user's cost one owner read each and do not count. A scan that passes this many
#: proves nothing: an Xwayland check refuses the display, and the search for a
#: service-started gateway's display (``x11_discovery``) finds none.
MAX_PROC_SCAN = 32768
#: Bytes of one /proc/<pid>/cmdline read.
MAX_CMDLINE_BYTES = 65536
#: Bytes of one /proc/<pid>/comm read: the kernel's 15-character name and a newline.
MAX_COMM_BYTES = desktop_peer.MAX_COMM_BYTES
#: Characters of an outside value (a DISPLAY, an exception's name) a reason or
#: limitation repeats, through :func:`_shown`.
_MAX_SHOWN_CHARS = 64
#: How :func:`_shown` ends a value it cut.
_CUT_MARK = "..."
#: The program name an Xwayland server runs under, as :func:`server_argvs` matches it.
_XWAYLAND = frozenset({b"Xwayland"})


class ProcScanIncomplete(Exception):
    """A scan of /proc for X server processes stopped at its cap or its deadline: no verdict."""


# ---------------------------------------------------------------------------
# Reasons
# ---------------------------------------------------------------------------

# Each R_* and LIMIT_* text can reach a setup document, and the dashboard cuts a
# string past ``computer_use_setup.MAX_TEXT`` with no mark. Every one fits that cap
# with the longest value each placeholder takes: a DISPLAY or exception name cut by
# :func:`_shown`, and a server's text cut by ``x11_wire``. A test formats them all
# that way.

#: The one Wayland limitation, the same sentence for every Wayland compositor.
LIMIT_WAYLAND = (
    "On a Wayland desktop Kiro Crew's built-in Linux driver never sends keystrokes or "
    "clicks at a point and never captures a window."
)
#: The way back to the open-source driver. Every text that names it holds only while
#: ``driver: upstream`` selects that driver on Linux, which a pin checks.
_SET_UPSTREAM = 'set "driver": "upstream" in computer_use.json.'
_USE_UPSTREAM = "The open-source driver captures Xwayland apps: " + _SET_UPSTREAM
#: The one step that lifts :data:`LIMIT_WAYLAND`; the guide's Wayland entry names it too.
_USE_X11 = "Log in with an X11 session for keystrokes, clicks at a point and window capture."
#: W with no ``DISPLAY``: the limitation and the step that lifts it. There is no X
#: server, so :func:`connect` refuses with it, and a supported ``wa`` session lists
#: it first among its limitations, since that session reads windows but sends no
#: raw input.
R_WAYLAND = LIMIT_WAYLAND + " " + _USE_X11
#: Route ``wx`` by W, with a local ``DISPLAY``: a supported session's first
#: limitation. That server may be one of its own, nested in the Wayland session.
#: Started without the Wayland variables, Kiro Crew still finds Xwayland by XW, so
#: only a server that is not Xwayland gains input.
R_WAYLAND_DISPLAY = (
    LIMIT_WAYLAND
    + " If DISPLAY {display} is not Xwayland, start Kiro Crew without WAYLAND_DISPLAY and "
    "XDG_SESSION_TYPE=wayland for input. " + _USE_UPSTREAM
)
#: Route ``wx`` by XW: the X server itself is Xwayland, with no Wayland variable. A
#: supported session's first limitation.
R_XWAYLAND = (
    LIMIT_WAYLAND
    + " DISPLAY {display} is Xwayland, the X server of a Wayland desktop. "
    + _USE_UPSTREAM
)
R_NO_DISPLAY = (
    "no X11 display was found: DISPLAY is not set. Start Kiro Crew from inside your "
    "graphical session, so it sees DISPLAY."
)
#: A network or socket path ``DISPLAY``, which the open-source driver takes and this
#: driver does not. :data:`R_TCP` and :data:`R_PATH` add the way back to it;
#: :func:`env_refusal` gives the cause alone, as its reader is on that driver already.
_TCP_CAUSE = (
    "DISPLAY {display} names an X server over the network, which Kiro Crew does not use. "
    "Run Kiro Crew on the computer whose desktop it should control, with a local DISPLAY "
    "such as :0."
)
_PATH_CAUSE = (
    "DISPLAY {display} names an X server by a socket path, which Kiro Crew does not use. "
    "Run Kiro Crew inside an X11 desktop session, with a local DISPLAY such as :0."
)
_TRY_UPSTREAM = " To try the open-source driver, " + _SET_UPSTREAM
R_TCP = _TCP_CAUSE + _TRY_UPSTREAM
R_PATH = _PATH_CAUSE + _TRY_UPSTREAM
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
R_REFUSED_SOCKET = (
    "could not reach the X server for DISPLAY {display}: the server on its abstract "
    "socket was not used because {why}, so Kiro Crew sent nothing there, and nothing is "
    "listening at its path. Check that the X server of your session is running."
)
#: A gateway with no display of its own, where every display server a search found
#: was refused: an X server, a Wayland compositor the user manager named, or both.
R_DISPLAY_SEARCH_CUT = (
    "no X11 display was found: DISPLAY is not set, and the search of this user's "
    "processes for an X server did not finish, as the list was too long or too slow to "
    "read. Try again when the computer is less busy, or start Kiro Crew from inside your "
    "graphical session, so it sees DISPLAY."
)
R_DISPLAY_REFUSED = (
    "no desktop display was used: the display server found was not used because {why}. "
    "Kiro Crew drives only a display your desktop session started, outside the agent's "
    "sandbox. Start Kiro Crew from inside your graphical session, so it sees DISPLAY or "
    "WAYLAND_DISPLAY."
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
#: :data:`R_AUTH` for a display a search found when the search for its cookie file
#: stopped at a bound first, so the cookie may be in a file it never read.
R_AUTH_SEARCH_CUT = (
    "the X server for DISPLAY {display} refused the connection ({reason}). The search "
    "for its authority file did not finish: try again, or set XAUTHORITY."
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
R_ATSPI = atspi_bus.ERR_ATSPI_NOT_RUNNING
R_ATSPI_REFUSED = atspi_bus.ERR_ATSPI_REFUSED + "."
#: The bus search stopped at a bound, worded as the call's own error is.
R_ATSPI_SEARCH_CUT = atspi_bus.ERR_ATSPI_SEARCH_CUT

#: Route ``wa`` from a search that found a compositor, when its search for an X
#: server stopped at a bound: an Xwayland it never reached would list the X apps
#: that publish no controls.
LIMIT_X_SEARCH_CUT = (
    "the search of this user's processes for an X server did not finish, so X apps "
    "that publish no controls may be missing from the app list; check again when the "
    "computer is less busy"
)
LIMIT_ATSPI_OFF = (
    "desktop accessibility is turned off in this session, so some apps (Chromium and "
    "Electron among them) publish no controls until it is turned on"
)
#: Routes ``wa`` and ``wx`` when no compositor name was read for the session: its
#: ``check_identity`` is empty, so no recorded desktop check counts for it.
LIMIT_UNNAMED_DESKTOP = (
    "Kiro Crew could not read which compositor runs this Wayland desktop, so it cannot "
    "keep a desktop check for it and setup does not say Ready; computer use still works"
)
LIMIT_NO_XTEST = (
    "the X server has no XTEST extension, so key presses, typing into controls that "
    "cannot take text directly, and global clicks are not available"
)
#: Route ``x`` with XTEST, in place of :data:`LIMIT_NO_XTEST`: what its
#: ``foreground_input`` claim does to the operator's desktop. XTEST keys reach only
#: the focused window, and nothing gives the focus or the pointer back.
LIMIT_FOREGROUND_INPUT = (
    "key presses, and typing into controls that cannot take text directly, go to the "
    "focused window, so they move keyboard focus into the app first and leave it there; "
    "a click or drag with the global method, which the agent has to name, moves the "
    "real pointer"
)

_OWNER_DETAIL_REFUSED = "the X-Resource extension refused a request ({name})"

# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionVerdict:
    """What the session checks found. ``code`` is empty when the session is supported.

    ``route`` is the route the checks proved, or ``none`` when a refusal came
    before the route was known.
    """

    supported: bool
    code: str
    kind: str
    reason: str
    route: Route = ROUTE_NONE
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
    """One proven X connection for one dispatch, with the X-Resource opcode it proved.

    ``route`` is ``x`` or ``wx``, as :func:`connect` proved it. Only ``x`` may carry
    raw input, so it has no default: a session that does not say is never one.
    """

    conn: xw.X11Connection
    xres_opcode: int
    display: str
    route: Route

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> X11Session:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _shown(raw: str) -> str:
    """*raw* as a reason or limitation repeats it: printable ASCII, at most
    :data:`_MAX_SHOWN_CHARS` characters.

    Every other character, and a backslash, is written as its Python escape, so the
    text names the value that was judged: a refused ``:0\\r`` never reads as ``:0``.
    A value cut short ends with :data:`_CUT_MARK`, and the cut never splits an escape.
    """
    pieces = [_escaped(ch) for ch in raw[: _MAX_SHOWN_CHARS + 1]]
    text = "".join(pieces)
    if len(text) <= _MAX_SHOWN_CHARS:
        return text
    room = _MAX_SHOWN_CHARS - len(_CUT_MARK)
    kept: list[str] = []
    for piece in pieces:
        room -= len(piece)
        if room < 0:
            break
        kept.append(piece)
    return "".join(kept) + _CUT_MARK


def _escaped(ch: str) -> str:
    if ch != "\\" and ch.isascii() and ch.isprintable():
        return ch
    return ascii(ch)[1:-1]


def _no_desktop(reason: str, display: str = "") -> SessionVerdict:
    return SessionVerdict(
        supported=False,
        code=CODE_NO_DESKTOP_SESSION,
        kind=desktop_session.KIND_NONE,
        reason=reason,
        display=display,
    )


def _unsupported(
    reason: str, *, kind: str, route: Route = ROUTE_NONE, display: str = "", **found: Any
) -> SessionVerdict:
    return SessionVerdict(
        supported=False,
        code=CODE_UNSUPPORTED_SESSION,
        kind=kind,
        reason=reason,
        route=route,
        display=display,
        **found,
    )


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------


def _display_verdict(raw: str, *, kind: str, way_back: bool) -> SessionVerdict | None:
    """The refusal a ``DISPLAY`` that is not a local display gets, or ``None``.

    Only parses *raw*: a network, path or malformed form names no server this
    computer's local socket reaches, so nothing connects to find that out. With
    *way_back* false a network or path form gets its cause without the way back to
    the open-source driver.
    """
    try:
        xw.parse_display(raw)
    except xw.X11DisplayError as exc:
        shown = _shown(raw)
        if exc.kind == xw.DISPLAY_TCP:
            text = R_TCP if way_back else _TCP_CAUSE
            return _unsupported(text.format(display=shown), kind=kind, display=raw)
        if exc.kind == xw.DISPLAY_PATH:
            text = R_PATH if way_back else _PATH_CAUSE
            return _unsupported(text.format(display=shown), kind=kind, display=raw)
        return _no_desktop(R_MALFORMED.format(display=shown), raw)
    return None


def _env_verdict(
    facts: desktop_session.EnvFacts, *, way_back: bool = True
) -> SessionVerdict | None:
    """The refusal the environment alone gives, or ``None`` to go on.

    W with no ``DISPLAY`` is route ``wa``'s verdict: :func:`connect` refuses it,
    since there is no X server, and :func:`classify` asks the bus for it.
    *way_back* reaches :func:`_display_verdict`.
    """
    raw = facts.display
    if not raw:
        if facts.wayland:
            return _unsupported(R_WAYLAND, kind=desktop_session.KIND_WAYLAND, route=ROUTE_WA)
        if facts.display_refused:
            return _no_desktop(R_DISPLAY_REFUSED.format(why=facts.display_refused))
        if facts.display_search_cut:
            return _no_desktop(R_DISPLAY_SEARCH_CUT)
        return _no_desktop(R_NO_DISPLAY)
    kind = desktop_session.KIND_WAYLAND if facts.wayland else desktop_session.KIND_X11
    return _display_verdict(raw, kind=kind, way_back=way_back)


def env_route(env: Mapping[str, str]) -> Route | None:
    """The route *env* alone proves, or ``None`` when it proves none.

    ``wa`` is W with no ``DISPLAY``, and ``wx`` is W with a local ``DISPLAY``.
    ``None`` is every other session: only the X server or /proc can tell ``x``
    from ``wx`` there, or the environment refuses it. Reads only *env* and opens
    nothing, so a driver can ask it on every call to pick its lane.
    """
    facts = desktop_session.env_facts(env)
    refused = _env_verdict(facts)
    if refused is not None:
        return ROUTE_WA if refused.route == ROUTE_WA else None
    return ROUTE_WX if facts.wayland else None


def env_refusal(env: Mapping[str, str]) -> str:
    """Why this driver refuses the session *env* names, from *env* alone, or ``""``.

    Reads only *env* and opens nothing, like :func:`env_route`, so the open-source
    driver's status can say which of its sessions this driver will not take. A
    Wayland session with no ``DISPLAY`` is route ``wa``, which this driver reads.
    Its reader is on the open-source driver, so the reason leaves out the way back.
    """
    refused = _env_verdict(desktop_session.env_facts(env), way_back=False)
    if refused is None or refused.route == ROUTE_WA:
        return ""
    return refused.reason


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


def _process_uid(entry: os.DirEntry[str]) -> int | None:
    """The uid that owns the /proc entry *entry*, or None when it cannot be read."""
    try:
        return entry.stat(follow_symlinks=False).st_uid
    except OSError:
        return None


def candidate_deadline(deadline: float, clock: Callable[[], float]) -> float:
    """When a /proc walk that only lists candidates stops: half of the time left to *deadline*.

    The other half stays for trying what the walk, or a step before it, found.
    """
    now = clock()
    return now + (deadline - now) / 2


def server_argvs(
    names: frozenset[bytes],
    *,
    proc_root: str = "/proc",
    uid: int | None,
    deadline: float = math.inf,
    clock: Callable[[], float] = time.monotonic,
) -> Generator[list[bytes], None, None]:
    """The command line of each process of *uid* whose program is named in *names*.

    Only *uid*'s processes count: another user's process says nothing about this
    user's displays. With no *uid* (no POSIX ids here) every process counts. A
    process counts when its kernel name is in *names* (or cannot be read) and the
    first word of its command line names one of them too.

    The command line is read only where the kernel name allows it: reading another
    process's command line waits on its memory lock, which a busy process can hold,
    and its name never does. A scan that passes :data:`MAX_PROC_SCAN` processes that
    count, or that reaches *deadline* at any entry, raises :class:`ProcScanIncomplete`.
    """
    try:
        entries = os.scandir(proc_root)
    except OSError:
        return
    scanned = 0
    with entries:
        for entry in entries:
            if not (entry.name.isascii() and entry.name.isdecimal()):
                continue
            if clock() >= deadline:
                raise ProcScanIncomplete()
            if uid is not None and _process_uid(entry) != uid:
                continue
            scanned += 1
            if scanned > MAX_PROC_SCAN:
                raise ProcScanIncomplete()
            comm = _comm(entry.path)
            if comm is not None and comm not in names:
                continue
            argv = _cmdline(entry.path)
            if argv and posixpath.basename(argv[0]) in names:
                yield argv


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
    A Wayland compositor starts Xwayland as the user, so only *uid*'s processes
    count (:func:`server_argvs`); with no *uid* every process does, which can only
    refuse more. A scan that could not finish raises :class:`ProcScanIncomplete`.
    """
    wanted = f":{number}".encode("ascii")
    argvs = server_argvs(_XWAYLAND, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock)
    with contextlib.closing(argvs):
        return any(wanted in argv[1:] for argv in argvs)


def _xwayland_by_proc(
    number: int,
    raw: str,
    *,
    proc_root: str,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
) -> bool:
    """Whether /proc shows Xwayland on this display. A scan that could not finish
    raises :class:`SessionRefused`, since it proves neither route."""
    try:
        return xwayland_names_display(
            number, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock
        )
    except ProcScanIncomplete:
        reason = R_PROC_SCAN.format(display=_shown(raw))
        raise SessionRefused(
            _unsupported(reason, kind=desktop_session.KIND_X11, display=raw)
        ) from None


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
        cut = desktop_session.env_facts(env).cookie_search_cut
        text = (R_AUTH_SEARCH_CUT if cut else R_AUTH).format(display=shown, reason=exc.reason)
        raise SessionRefused(_no_desktop(text, raw)) from None
    except xw.X11Timeout:
        raise SessionRefused(
            _no_desktop(R_TIMEOUT.format(display=shown, secs=xw.REQUEST_TIMEOUT_SECS), raw)
        ) from None
    except xw.X11ForeignSocket:
        raise SessionRefused(_no_desktop(R_FOREIGN_SOCKET.format(display=shown), raw)) from None
    except xw.X11RefusedSocket as exc:
        reason = R_REFUSED_SOCKET.format(display=shown, why=exc.reason)
        raise SessionRefused(_no_desktop(reason, raw)) from None
    except (xw.X11ConnectError, xw.X11ConnectionLost):
        raise SessionRefused(_no_desktop(R_UNREACHABLE.format(display=shown), raw)) from None


def _kind_of(route: Route) -> str:
    return desktop_session.KIND_WAYLAND if route == ROUTE_WX else desktop_session.KIND_X11


def _asked(raw: str, route: Route, ask: Callable[[], _T]) -> _T:
    """*ask*'s answer from the open server, or the typed refusal its failure is.

    *route* is what is proven so far, which a refusal carries.
    """
    shown = _shown(raw)
    try:
        return ask()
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
            R_OWNER.format(display=shown, detail=detail),
            kind=_kind_of(route),
            route=route,
            display=raw,
        )
    )


def _server_route(
    conn: xw.X11Connection,
    raw: str,
    number: int,
    *,
    proc_root: str,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
) -> Route:
    """``wx`` when the open server answers ``XWAYLAND`` or /proc now shows Xwayland, else ``x``."""
    if conn.query_extension(xw.EXT_XWAYLAND).present:
        return ROUTE_WX
    # Again after connecting: a compositor can start Xwayland on the first client.
    if _xwayland_by_proc(number, raw, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock):
        return ROUTE_WX
    # Neither Wayland signal holds: plain X11, whatever the owner proof finds.
    return ROUTE_X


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
    """Open and prove one X connection with its route, or raise :class:`SessionRefused`.

    Order: the environment, a running Xwayland that names this display, the
    connection, the XWAYLAND extension, the Xwayland process again, and the
    X-Resource owner proof. W proves route ``wx`` at once, so neither Xwayland
    check runs under it. Any refusal closes the connection first. Only an ``x``
    session may carry raw input, which each caller that sends any checks.
    """
    facts = desktop_session.env_facts(env)
    refused = _env_verdict(facts)
    if refused is not None:
        raise SessionRefused(refused)
    return _connect(
        env,
        facts.display,
        wayland=facts.wayland,
        deadline=deadline,
        clock=clock,
        proc_root=proc_root,
        uid=uid,
        own_pid=own_pid,
        open_display=open_display,
    )


def _connect(
    env: Mapping[str, str],
    raw: str,
    *,
    wayland: bool,
    deadline: float,
    clock: Callable[[], float],
    proc_root: str,
    uid: int | None,
    own_pid: int | None,
    open_display: Callable[..., xw.X11Connection],
) -> X11Session:
    """:func:`connect` for a local *raw* ``DISPLAY`` the environment did not refuse."""
    number = xw.parse_display(raw).number
    if uid is None:
        uid = platform_compat.effective_uid()
    xwayland = wayland or _xwayland_by_proc(
        number, raw, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock
    )
    conn = _open(env, raw, deadline=deadline, clock=clock, open_display=open_display)
    try:
        route: Route = ROUTE_WX
        if not xwayland:
            route = _asked(
                raw,
                ROUTE_NONE,
                lambda: _server_route(
                    conn, raw, number, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock
                ),
            )
        xres = _asked(raw, route, lambda: prove_owner_channel(conn, own_pid=own_pid))
    except BaseException:
        conn.close()
        raise
    return X11Session(conn=conn, xres_opcode=xres, display=raw, route=route)


def classify(
    env: Mapping[str, str],
    *,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    proc_root: str = "/proc",
    uid: int | None = None,
    own_pid: int | None = None,
    open_display: Callable[..., xw.X11Connection] = xw.open_display,
    bus_state: Callable[..., atspi_bus.BusState] = atspi_bus.bus_state,
) -> SessionVerdict:
    """The whole verdict: the X server, then the AT-SPI bus. Never raises.

    Nothing touches X when the environment alone refuses or proves a route, so a
    status read under W never connects. The bus is asked once the route is known,
    and on ``wa`` and ``wx`` it alone decides. It is asked with *proc_root*, and
    while the X connection, when there is one, is still open, so the X root window
    can name it too.
    """
    facts = desktop_session.env_facts(env)
    refused = _env_verdict(facts)
    if uid is None:
        uid = platform_compat.effective_uid()
    raw = facts.display
    # W proves wa or wx from the environment alone; else the X server tells x from wx.
    route: Route = ROUTE_WX
    if refused is not None:
        if refused.route != ROUTE_WA:
            return refused
        route = ROUTE_WA
    elif not facts.wayland:
        try:
            with _connect(
                env,
                raw,
                wayland=False,
                deadline=deadline,
                clock=clock,
                proc_root=proc_root,
                uid=uid,
                own_pid=own_pid,
                open_display=open_display,
            ) as sess:
                xtest = sess.route == ROUTE_X and sess.conn.query_extension(xw.EXT_XTEST).present
                return _bus_verdict(
                    env,
                    sess.route,
                    raw,
                    vendor=sess.conn.setup.vendor,
                    xtest=xtest,
                    uid=uid,
                    deadline=deadline,
                    clock=clock,
                    probe=functools.partial(bus_state, proc_root=proc_root, x_conn=sess.conn),
                )
        except SessionRefused as exc:
            return exc.verdict
        except xw.X11Timeout:
            return _no_desktop(
                R_TIMEOUT.format(display=_shown(raw), secs=xw.REQUEST_TIMEOUT_SECS), raw
            )
        except Exception as exc:  # noqa: BLE001 - setup must always get a verdict
            return _no_desktop(
                R_CHECK_FAILED.format(display=_shown(raw), error=_shown(type(exc).__name__)),
                raw,
            )
    return _bus_verdict(
        env,
        route,
        raw,
        vendor="",
        xtest=False,
        uid=uid,
        deadline=deadline,
        clock=clock,
        probe=functools.partial(bus_state, proc_root=proc_root),
    )


def _bus(
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
    probe: Callable[..., atspi_bus.BusState],
) -> tuple[str, bool | None]:
    """The refusal when the AT-SPI bus does not answer (``""`` when it does), and whether
    accessibility is on. Never raises."""
    try:
        bus = probe(env, uid=uid, deadline=deadline, clock=clock)
    except Exception:  # noqa: BLE001 - an unreadable bus is a missing bus
        return R_ATSPI, None
    if bus.state == atspi_bus.BUS_REACHABLE:
        return "", bus.enabled
    if bus.state == atspi_bus.BUS_REFUSED:
        return R_ATSPI_REFUSED.format(why=bus.detail), None
    if bus.state == atspi_bus.BUS_SEARCH_CUT:
        return R_ATSPI_SEARCH_CUT, None
    return R_ATSPI, None


def _bus_verdict(
    env: Mapping[str, str],
    route: Route,
    display: str,
    *,
    vendor: str,
    xtest: bool,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
    probe: Callable[..., atspi_bus.BusState],
) -> SessionVerdict:
    """The verdict once *route* is proven, which the AT-SPI bus decides. Never raises."""
    if route != ROUTE_X:
        return _wayland_verdict(
            env, route, display, uid=uid, deadline=deadline, clock=clock, probe=probe
        )
    missing, enabled = _bus(env, uid=uid, deadline=deadline, clock=clock, probe=probe)
    if missing:
        return _unsupported(
            missing,
            kind=desktop_session.KIND_X11,
            route=ROUTE_X,
            display=display,
            vendor=vendor,
            atspi=desktop_session.ATSPI_MISSING,
            xtest=xtest,
        )
    return SessionVerdict(
        supported=True,
        code="",
        kind=desktop_session.KIND_X11,
        reason="",
        route=ROUTE_X,
        display=display,
        vendor=vendor,
        atspi=desktop_session.ATSPI_REACHABLE,
        atspi_enabled=enabled,
        xtest=xtest,
    )


def _wayland_verdict(
    env: Mapping[str, str],
    route: Route,
    display: str,
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
    probe: Callable[..., atspi_bus.BusState],
) -> SessionVerdict:
    """Routes ``wa`` and ``wx``: no raw input, so the AT-SPI bus alone decides."""
    missing, enabled = _bus(env, uid=uid, deadline=deadline, clock=clock, probe=probe)
    if missing:
        return _unsupported(
            missing,
            kind=desktop_session.KIND_WAYLAND,
            route=route,
            display=display,
            atspi=desktop_session.ATSPI_MISSING,
        )
    return SessionVerdict(
        supported=True,
        code="",
        kind=desktop_session.KIND_WAYLAND,
        reason="",
        route=route,
        display=display,
        atspi=desktop_session.ATSPI_REACHABLE,
        atspi_enabled=enabled,
    )


def capabilities(verdict: SessionVerdict) -> dict[str, bool]:
    """What *verdict* lets the built-in driver claim, with every capability named.

    A supported plain X11 session (route ``x``) claims the tree, capture and input;
    a supported ``wa`` or ``wx`` session claims the tree alone, since its windows
    are acted on by element only and no capture path runs for them. No route but
    ``x`` ever claims ``background_input`` or ``foreground_input``, since on W or XW
    the driver sends no raw input. ``foreground_input`` is the XTEST route, whose
    focus take the result discloses and :data:`LIMIT_FOREGROUND_INPUT` names in setup.
    """
    caps = dict(desktop_session.NO_CAPS)
    if verdict.supported and verdict.route in (ROUTE_WA, ROUTE_WX):
        caps.update(observe_tree=True)
    if verdict.supported and verdict.route == ROUTE_X:
        caps.update(
            observe_tree=True,
            screenshot=True,
            background_input=True,
            foreground_input=verdict.xtest,
            window_capture=True,
        )
    return caps


def _detail(verdict: SessionVerdict) -> str:
    shown = _shown(verdict.display)
    if verdict.kind == desktop_session.KIND_WAYLAND:
        return f"Wayland session (DISPLAY {shown})" if shown else "Wayland session"
    if not shown:
        return "no X11 display"
    detail = f"X11 display {shown}"
    return f"{detail} ({verdict.vendor})" if verdict.vendor else detail


def _check_identity(
    verdict: SessionVerdict,
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
) -> tuple[tuple[str, str], ...]:
    """Which desktop a desktop check on supported *verdict* holds for, or ``()``.

    The route, the X server's vendor, the display, the uid, ``WAYLAND_DISPLAY``, the
    program name of the compositor at that socket (``desktop_peer.wayland_compositor``)
    and ``XDG_CURRENT_DESKTOP``, each ``""`` where the session has none. Each names
    which desktop, never which run of it, so the same desktop after a new login keeps
    its check. Route ``x`` has no compositor. On ``wa`` and ``wx`` a compositor runs,
    so where its name is not read (no ``WAYLAND_DISPLAY`` socket, or a listener not
    read through it) the identity is ``()``, which no record matches.
    """
    compositor = ""
    if verdict.route in (ROUTE_WA, ROUTE_WX):
        compositor = _wayland_compositor(env, deadline=deadline, clock=clock)
        if not compositor:
            return ()
    return (
        ("route", verdict.route),
        ("vendor", verdict.vendor),
        ("display", verdict.display),
        ("uid", "" if uid is None else str(uid)),
        ("wayland", env.get("WAYLAND_DISPLAY", "")),
        ("compositor", compositor),
        ("desktop", env.get("XDG_CURRENT_DESKTOP", "")),
    )


def _wayland_compositor(
    env: Mapping[str, str], *, deadline: float, clock: Callable[[], float]
) -> str:
    """The program name of the compositor at *env*'s ``WAYLAND_DISPLAY``, or ``""``.

    The socket is the one a Wayland client reaches: ``WAYLAND_DISPLAY`` itself when it
    is a path, else that name under ``XDG_RUNTIME_DIR``. A name that resolves to no
    absolute path names no socket.
    """
    name = env.get("WAYLAND_DISPLAY", "")
    if not name:
        return ""
    path = posixpath.join(env.get("XDG_RUNTIME_DIR", ""), name)
    return desktop_peer.wayland_compositor(path, deadline=deadline, clock=clock)


def setup_session_info(
    env: Mapping[str, str] | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
    **inject: Any,
) -> desktop_session.SessionInfo:
    """The session as the setup document reports it for the built-in Linux driver.

    *env* defaults to ``os.environ``, which is only read. While the keystone asks for
    the private desktop, the session is that desktop's alone
    (``private_desktop.Owner.session_env``) and nothing is discovered. Otherwise, when
    ``os.environ`` names no display server, ``x11_discovery.session_env`` adds the
    display and cookie of the user's own desktop, as the driver does, within the same
    deadline. *inject* reaches :func:`classify` (``proc_root``, ``uid``,
    ``open_display``, ``bus_state``), and its ``proc_root`` and ``uid`` reach the
    discovery too.

    A supported session's ``check_identity`` names the desktop a passed desktop
    check holds for (:func:`_check_identity`), or is empty, with
    :data:`LIMIT_UNNAMED_DESKTOP`, where its compositor's name could not be read. The
    private desktop's names no display, since each start may get another number
    (``private_desktop.check_identity``).
    """
    deadline = clock() + CLASSIFY_DEADLINE_SECS
    uid = inject.pop("uid", None)
    if uid is None:
        uid = platform_compat.effective_uid()
    # Imported here, so importing this module loads no owner code.
    from kiro_crew.computer_use import private_desktop

    private = env is None and private_desktop.wanted()
    if private:
        environ: Mapping[str, str] = private_desktop.get_shared().session_env(os.environ)
    elif env is None:
        # Imported here: x11_discovery builds on this module's /proc scan.
        from kiro_crew.computer_use import x11_discovery

        environ = x11_discovery.session_env(
            os.environ,
            deadline=deadline,
            clock=clock,
            proc_root=inject.get("proc_root", "/proc"),
            uid=uid,
        )
    else:
        environ = env
    verdict = classify(environ, deadline=deadline, clock=clock, uid=uid, **inject)
    if verdict.supported:
        limits: list[str] = []
        if verdict.route == ROUTE_WA:
            limits.append(R_WAYLAND)
            if desktop_session.env_facts(environ).display_search_cut:
                limits.append(LIMIT_X_SEARCH_CUT)
        if verdict.route == ROUTE_WX:
            # W names the session Wayland; with no Wayland variable the server was Xwayland.
            wayland = desktop_session.env_facts(environ).wayland
            limits.append(
                (R_WAYLAND_DISPLAY if wayland else R_XWAYLAND).format(
                    display=_shown(verdict.display)
                )
            )
        if verdict.atspi_enabled is False:
            limits.append(LIMIT_ATSPI_OFF)
        if verdict.route == ROUTE_X:
            limits.append(LIMIT_FOREGROUND_INPUT if verdict.xtest else LIMIT_NO_XTEST)
        if private:
            identity = private_desktop.check_identity(uid)
        else:
            identity = _check_identity(verdict, environ, uid=uid, deadline=deadline, clock=clock)
        if not identity:
            limits.append(LIMIT_UNNAMED_DESKTOP)
        return desktop_session.SessionInfo(
            kind=verdict.kind,
            detail=_detail(verdict),
            supported=True,
            atspi=desktop_session.ATSPI_REACHABLE,
            capabilities=capabilities(verdict),
            limitations=tuple(limits),
            check_identity=identity,
        )
    kind = desktop_session.KIND_NONE if verdict.code == CODE_NO_DESKTOP_SESSION else verdict.kind
    return desktop_session.SessionInfo(
        kind=kind,
        detail=_detail(verdict),
        supported=False,
        atspi=verdict.atspi,
        capabilities=capabilities(verdict),
        limitations=(verdict.reason,),
    )


__all__ = [
    "CLASSIFY_DEADLINE_SECS",
    "CODE_NO_DESKTOP_SESSION",
    "CODE_UNSUPPORTED_SESSION",
    "LIMIT_ATSPI_OFF",
    "LIMIT_FOREGROUND_INPUT",
    "LIMIT_NO_XTEST",
    "LIMIT_UNNAMED_DESKTOP",
    "LIMIT_WAYLAND",
    "LIMIT_X_SEARCH_CUT",
    "MAX_CMDLINE_BYTES",
    "MAX_COMM_BYTES",
    "MAX_PROC_SCAN",
    "ProcScanIncomplete",
    "ROUTE_NONE",
    "ROUTE_WA",
    "ROUTE_WX",
    "ROUTE_X",
    "Route",
    "SessionRefused",
    "SessionVerdict",
    "X11Session",
    "capabilities",
    "classify",
    "connect",
    "env_refusal",
    "env_route",
    "refusal_text",
    "server_argvs",
    "setup_session_info",
    "xwayland_names_display",
]
