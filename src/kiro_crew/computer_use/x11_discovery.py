"""The X display and cookie of the user's desktop, for a gateway started as a service.

A gateway the desktop login started inherits ``DISPLAY`` and ``XAUTHORITY``. One
started as a service (a systemd unit, the installed Linux service) inherits neither,
so the built-in Linux driver would refuse a desktop that is right there.
:func:`session_env` is asked only when the gateway's own environment names no display
server (no ``DISPLAY`` and no ``WAYLAND_DISPLAY``). It returns that environment with
a small overlay on top: ``DISPLAY`` and ``XAUTHORITY``, and ``WAYLAND_DISPLAY`` when
the user's login exported one. Beside an X display that variable makes the route
``wx``, which only turns raw input off; with no X display it is the Wayland desktop
itself, route ``wa``, which reads windows through accessibility alone. With the
login's own display or compositor comes the desktop's name it exported
(``XDG_CURRENT_DESKTOP``), unless the environment has one, so a desktop check is kept
per desktop for a service as for a gateway the login started, and with it the Plasma
version (``KDE_SESSION_VERSION``), which ``xdg-open`` in a launched app needs beside a
KDE name. The ``WAYLAND_DISPLAY`` name is a
socket in the runtime directory, ``XDG_RUNTIME_DIR`` or else ``/run/user/<uid>``
(``service.common.session_runtime_dir``), so when the environment names no
``XDG_RUNTIME_DIR`` the overlay carries the directory the compositor was found in,
and an app launched with it reaches that compositor. The caller
hands the result to ``linux_session.classify`` and ``connect`` as their environment,
and to the apps the driver launches. Nothing here writes ``os.environ``, and a cookie
is read only to see that a file holds one for the display: it is never kept, logged
or returned.

The display, in order:

1. the desktop session the user's systemd manager names
   (``platform_compat._user_manager_desktop_session``, which takes only well-formed
   values, and a display only while its socket exists);
2. otherwise an X server of this user: a process of this uid whose program is an X
   server (:data:`X_SERVER_NAMES`) and whose command line names ``:N``, with
   ``X<N>`` present in the X socket directory. A socket counts only through such a
   process, so another user's X server is never chosen. ``:1`` comes first, then
   ``:0``, then the rest by number, since a virtual desktop (DCV, VNC) usually takes
   ``:1`` beside a console session's ``:0``.

The cookie is the first of these files that holds an
MIT-MAGIC-COOKIE-1 for that display: ``XAUTHORITY`` from the gateway's environment,
then the user manager's, then a DCV session's cookie file
(``/run/user/<uid>/dcv/*.xauth``), then ``~/.Xauthority``, then the ``-auth`` file on
the command line of this user's X server for that display. When none holds one the
overlay has no ``XAUTHORITY``, and the connection goes ahead with no auth, as libxcb's
would, so a server that admits this user by uid still works.

Every local display found here, from either source, is used only when
``desktop_peer.x_display_refusal`` finds nothing against its X server: the socket is
reached as the session reaches it and closed before a byte is sent, and a server the
agent's sandbox started, one whose origin cannot be read, and one that accepts no
connection are skipped, so the next candidate is tried and the user manager's display
gives way to the /proc scan. ``WAYLAND_DISPLAY`` from the user manager is checked the
same way (``desktop_peer.wayland_display_refusal``) and left out when refused. Under a
Wayland variable that check connects to the X socket, which can start an on-demand
Xwayland. Why a candidate was skipped is logged at debug level, with no environment
content. When a display or compositor was found and refused for where its server was
started, and none was used, :func:`session_env` says why
(``desktop_session.DiscoveredEnv``), so the session's refusal names that instead of an
unset ``DISPLAY``. When the /proc scan stopped at a bound and no display was found,
it says that instead (``search_cut``), since the display may be one it never read;
beside a compositor it was used with, the same flag lets setup say that X apps may be
missing. When a display was found but no file holding its cookie, and the /proc scan
or the DCV directory listing stopped at a bound first, it says that
(``cookie_search_cut``), so a refused connection names the cut search.

A display found here is classified like any other: a network display gets the typed
network refusal, and an Xwayland display gets route ``wx``, observed with no raw
input. The /proc scan is ``linux_session.server_argvs``, bounded by its entry cap and
the caller's deadline, and a scan that stopped finds nothing but is reported. Every other read is a
bounded one: the user manager's answer has its own timeout, a cookie file is read up
to ``x11_wire.MAX_XAUTHORITY_BYTES``, and the DCV directory up to
:data:`MAX_DCV_ENTRIES` entries.

The compositor's socket path is joined from the runtime directory and the user
manager's ``WAYLAND_DISPLAY`` with ``posixpath`` on every host, as ``linux_session``
joins it, so both name one socket; a file opened under a directory the caller passes
keeps ``os.path``.
"""

from __future__ import annotations

import functools
import logging
import os
import posixpath
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, Final

from kiro_crew import platform_compat
from kiro_crew.computer_use import desktop_peer, desktop_session, linux_session
from kiro_crew.computer_use import x11_wire as xw

logger = logging.getLogger(__name__)

#: The kernel names of the X servers a user runs a desktop on: X.Org (``X`` is its
#: usual link), Xwayland, the virtual framebuffer, the VNC and DCV servers, and the
#: nested Xephyr.
X_SERVER_NAMES: Final = frozenset(
    {b"X", b"Xorg", b"Xwayland", b"Xvfb", b"Xvnc", b"Xtigervnc", b"Xdcv", b"Xephyr"}
)
#: The display numbers tried before the rest, in order.
PREFERRED_DISPLAYS: Final = (1, 0)
#: Entries of the DCV cookie directory read; the rest are not looked at.
MAX_DCV_ENTRIES = 64
#: The ending of a DCV session's cookie file name.
DCV_COOKIE_SUFFIX = ".xauth"
#: The command-line option an X server is told its cookie file by.
_AUTH_OPTION = b"-auth"
#: The environment keys taken from the user manager's desktop session.
_DISPLAY = "DISPLAY"
_WAYLAND_DISPLAY = "WAYLAND_DISPLAY"
_XAUTHORITY = "XAUTHORITY"
#: The directory a compositor's clients resolve a ``WAYLAND_DISPLAY`` name under.
_XDG_RUNTIME_DIR = "XDG_RUNTIME_DIR"
#: The desktop's name, which a desktop check's identity and a launched app read.
_XDG_CURRENT_DESKTOP = "XDG_CURRENT_DESKTOP"
#: The Plasma version, which ``xdg-open`` in a launched app reads beside a KDE name.
_KDE_SESSION_VERSION = "KDE_SESSION_VERSION"


def names_display_server(env: Mapping[str, str]) -> bool:
    """Whether *env* names an X11 or Wayland display server; an empty value names neither."""
    return bool(env.get(_DISPLAY) or env.get(_WAYLAND_DISPLAY))


def session_env(env: Mapping[str, str], *, deadline: float, **inject: Any) -> Mapping[str, str]:
    """*env*, with the user's display and cookie on top when it names no display server.

    *env* itself comes back when it names a display server, or when nothing was
    found. Otherwise a new mapping does, *env* with :func:`discover`'s overlay on top,
    and *env* is left as it was. When nothing was used but a server found was refused
    for where it was started, a ``desktop_session.DiscoveredEnv`` copy of *env* comes
    back holding the first such reason, and saying whether the /proc scan stopped at
    a bound before any display was found. When the search stopped at a bound beside
    an overlay, the overlay comes back as a ``DiscoveredEnv`` saying so: its cookie
    search (``cookie_search_cut``) when it holds a display, its X server search
    (``search_cut``) when it holds only a compositor. Never raises: a search that
    failed finds nothing. *inject* reaches :func:`discover`.
    """
    if names_display_server(env):
        return env
    refusals: list[str] = []
    stopped: list[bool] = []
    try:
        overlay = discover(env, deadline=deadline, refusals=refusals, stopped=stopped, **inject)
    except Exception as exc:  # noqa: BLE001 - a search that failed found no display
        logger.debug("the search for the desktop's X display failed (%s)", type(exc).__name__)
        return env
    if overlay:
        merged = {**env, **overlay}
        if not stopped:
            return merged
        if _DISPLAY in overlay:
            return desktop_session.DiscoveredEnv(merged, "", cookie_search_cut=True)
        return desktop_session.DiscoveredEnv(merged, "", search_cut=True)
    if not refusals and not stopped:
        return env
    return desktop_session.DiscoveredEnv(
        env, refusals[0] if refusals else "", search_cut=bool(stopped)
    )


def discover(
    env: Mapping[str, str],
    *,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    proc_root: str = "/proc",
    uid: int | None = None,
    home: str | None = None,
    hostname: str | None = None,
    socket_dir: str = xw.X11_UNIX_DIR,
    dcv_dir: str | None = None,
    user_manager: Callable[[], Mapping[str, str]] | None = None,
    x_refusal: Callable[[int], str] | None = None,
    wayland_refusal: Callable[[str], str] | None = None,
    refusals: list[str] | None = None,
    stopped: list[bool] | None = None,
) -> dict[str, str]:
    """The overlay for a gateway whose environment *env* names no display server.

    ``DISPLAY`` when a display was found, ``XAUTHORITY`` when a file holds its cookie,
    and ``WAYLAND_DISPLAY`` when the user manager names one, with ``XDG_RUNTIME_DIR``,
    the directory that name was found in, when *env* names none, and
    ``XDG_CURRENT_DESKTOP`` from the user manager when its own display or compositor
    is used and *env* names none, with the manager's ``KDE_SESSION_VERSION`` when
    *env* names none; empty when nothing was found. *uid* defaults to this
    process's, *dcv_dir* to ``/run/user/<uid>/dcv``, and
    *user_manager* to ``platform_compat._user_manager_desktop_session``. *x_refusal*
    says why a local display number must not be used (``""`` when it may), and
    *wayland_refusal* the same for a compositor socket path; they default to
    ``desktop_peer``'s checks. *refusals*, when given, collects each reason a server
    found was refused for where it was started, in the order found; one that accepted
    no connection is not collected. *stopped*, when given, gets ``True`` when a bound
    stopped the search before it found what it looked for: no display was found and
    the /proc scan had stopped, or a display was found, no file holds its cookie, and
    the /proc scan or the DCV directory listing had stopped. The rest are where each
    source is read, for tests.
    """
    if uid is None:
        uid = platform_compat.effective_uid()
    if dcv_dir is None:
        dcv_dir = "" if uid is None else f"/run/user/{uid}/dcv"
    if x_refusal is None:
        x_refusal = functools.partial(
            desktop_peer.x_display_refusal,
            uid=uid,
            deadline=deadline,
            clock=clock,
            socket_dir=socket_dir,
        )
    if wayland_refusal is None:
        wayland_refusal = functools.partial(
            desktop_peer.wayland_display_refusal, uid=uid, deadline=deadline, clock=clock
        )
    if refusals is None:
        refusals = []
    session = _user_manager_session(user_manager)
    overlay: dict[str, str] = {}
    wayland = session.get(_WAYLAND_DISPLAY, "")
    if wayland:
        runtime_dir = _runtime_dir(env)
        if _wayland_used(posixpath.join(runtime_dir, wayland), wayland_refusal, refusals):
            overlay[_WAYLAND_DISPLAY] = wayland
            if not env.get(_XDG_RUNTIME_DIR):
                # A client resolves the name under XDG_RUNTIME_DIR: without it a launched
                # app would not reach the compositor the check above reached.
                overlay[_XDG_RUNTIME_DIR] = runtime_dir
    scanned: dict[int, str] | None = None
    complete = True

    def servers() -> dict[int, str]:
        nonlocal scanned, complete
        if scanned is None:
            until = deadline
            if _WAYLAND_DISPLAY in overlay:
                # An X server is optional beside a compositor, which needs time to be tried.
                until = linux_session.candidate_deadline(deadline, clock)
            scanned, complete = _scan(proc_root=proc_root, uid=uid, deadline=until, clock=clock)
        return scanned

    refused = _Refused(refusals)
    display = session.get(_DISPLAY, "")
    if display and not _display_used(display, x_refusal, refused):
        display = ""
    desktop = session.get(_XDG_CURRENT_DESKTOP, "")
    if desktop and (display or overlay) and not env.get(_XDG_CURRENT_DESKTOP):
        # The desktop's name holds for the manager's own display or compositor alone.
        overlay[_XDG_CURRENT_DESKTOP] = desktop
        version = session.get(_KDE_SESSION_VERSION, "")
        if version and not env.get(_KDE_SESSION_VERSION):
            # xdg-open's KDE opener needs the version too: without it, it runs kfmclient.
            overlay[_KDE_SESSION_VERSION] = version
    if not display:
        found = _pick_display(servers(), socket_dir, x_refusal, refused)
        if found is None:
            if not complete and stopped is not None:
                stopped.append(True)
            return overlay
        display = f":{found}"
    overlay[_DISPLAY] = display
    try:
        number = xw.parse_display(display).number
    except xw.X11DisplayError:
        # Not a local display: the session checks refuse it in their own words.
        return overlay
    dcv_cut: list[bool] = []
    candidates = _cookie_files(
        env, session, number, dcv_dir=dcv_dir, home=home, servers=servers, dcv_cut=dcv_cut
    )
    cookie_file = _first_holding_cookie(candidates, number, hostname=hostname)
    if cookie_file:
        overlay[_XAUTHORITY] = cookie_file
    elif (dcv_cut or not complete) and stopped is not None:
        # The cookie may be in a file the search never reached.
        stopped.append(True)
    return overlay


def user_x_servers(
    *,
    proc_root: str = "/proc",
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
) -> dict[int, str]:
    """Display number -> ``-auth`` file (``""`` for none) of each X server *uid* runs.

    A server counts only when its command line names its display as ``:N``: one
    started with ``-displayfd`` alone (GDM's Xorg) names none, and is found through
    the user manager instead. The first process to name a display wins. A scan that
    could not finish raises ``linux_session.ProcScanIncomplete``.
    """
    found: dict[int, str] = {}
    argvs = linux_session.server_argvs(
        X_SERVER_NAMES, proc_root=proc_root, uid=uid, deadline=deadline, clock=clock
    )
    for argv in argvs:
        number, auth = _display_and_auth(argv[1:])
        if number is not None:
            found.setdefault(number, auth)
    return found


def _user_manager_session(reader: Callable[[], Mapping[str, str]] | None) -> dict[str, str]:
    """The user manager's desktop session, or ``{}`` when it names none or could not be asked."""
    ask = platform_compat._user_manager_desktop_session if reader is None else reader
    try:
        return dict(ask())
    except Exception as exc:  # noqa: BLE001 - a manager that cannot be asked names nothing
        logger.debug("the user manager's desktop session is unreadable (%s)", type(exc).__name__)
        return {}


def _scan(
    *, proc_root: str, uid: int | None, deadline: float, clock: Callable[[], float]
) -> tuple[dict[int, str], bool]:
    """:func:`user_x_servers`, and whether the scan finished; ``{}`` for one that stopped."""
    try:
        return user_x_servers(proc_root=proc_root, uid=uid, deadline=deadline, clock=clock), True
    except linux_session.ProcScanIncomplete:
        logger.debug("the /proc scan for an X server of this user did not finish")
        return {}, False


def _display_number(word: bytes) -> int | None:
    """The number of the local display *word* names (``:1``), or None."""
    if word[:1] != b":" or not word.isascii():
        return None
    try:
        return xw.parse_display(word.decode("ascii")).number
    except xw.X11DisplayError:
        return None


def _display_and_auth(args: list[bytes]) -> tuple[int | None, str]:
    """The display an X server's arguments *args* name, and its absolute ``-auth`` file."""
    number: int | None = None
    auth = ""
    words = iter(args)
    for word in words:
        if word == _AUTH_OPTION:
            path = os.fsdecode(next(words, b""))
            if not auth and os.path.isabs(path):
                auth = path
        elif number is None:
            number = _display_number(word)
    return number, auth


class _Refused:
    """The display numbers one search refused, each asked once, and the reasons kept."""

    def __init__(self, reasons: list[str]) -> None:
        self.numbers: set[int] = set()
        self.reasons = reasons

    def add(self, reason: str) -> None:
        if reason != desktop_peer.REFUSED_UNREACHABLE:
            self.reasons.append(reason)


def _refused(number: int, refusal: Callable[[int], str], refused: _Refused) -> bool:
    """Whether display ``:number`` must not be used, each number asked once."""
    if number in refused.numbers:
        return True
    reason = refusal(number)
    if reason:
        refused.numbers.add(number)
        refused.add(reason)
        logger.debug("X display :%d was not used: %s", number, reason)
    return bool(reason)


def _display_used(display: str, refusal: Callable[[int], str], refused: _Refused) -> bool:
    """Whether the user manager's *display* may be used: a network display is left to
    the session checks, which refuse it in their own words."""
    try:
        number = xw.parse_display(display).number
    except xw.X11DisplayError:
        return True
    return not _refused(number, refusal, refused)


def _runtime_dir(env: Mapping[str, str]) -> str:
    """The directory a compositor socket name is resolved under: ``XDG_RUNTIME_DIR``
    from *env*, else the session runtime directory ``systemctl --user`` uses."""
    explicit = env.get(_XDG_RUNTIME_DIR, "")
    if explicit:
        return explicit
    # Imported here: only a Wayland name from the user manager needs it.
    from kiro_crew.service.common import session_runtime_dir

    return session_runtime_dir()


def _wayland_used(path: str, refusal: Callable[[str], str], reasons: list[str]) -> bool:
    """Whether the compositor listening at socket *path* may be used."""
    reason = refusal(path)
    if reason:
        if reason != desktop_peer.REFUSED_UNREACHABLE:
            reasons.append(reason)
        logger.debug("the user manager's Wayland display was not used: %s", reason)
    return not reason


def _pick_display(
    numbers: Iterable[int], socket_dir: str, refusal: Callable[[int], str], refused: _Refused
) -> int | None:
    """The display to use among *numbers*: the first whose socket exists and that
    *refusal* lets through, ``:1`` and ``:0`` first, then the rest by number."""
    live = sorted(n for n in numbers if os.path.exists(os.path.join(socket_dir, f"X{n}")))
    ordered = [n for n in PREFERRED_DISPLAYS if n in live]
    ordered += [n for n in live if n not in PREFERRED_DISPLAYS]
    for number in ordered:
        if not _refused(number, refusal, refused):
            return number
    return None


def _dcv_cookie_files(directory: str) -> tuple[list[str], bool]:
    """The DCV session cookie files in *directory*, by name, and whether every entry was
    read; ``([], True)`` when there is no directory."""
    paths: list[str] = []
    try:
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries):
                if count >= MAX_DCV_ENTRIES:
                    return sorted(paths), False
                if entry.name.endswith(DCV_COOKIE_SUFFIX):
                    paths.append(entry.path)
    except OSError:
        return [], True
    return sorted(paths), True


def _cookie_files(
    env: Mapping[str, str],
    session: Mapping[str, str],
    number: int,
    *,
    dcv_dir: str,
    home: str | None,
    servers: Callable[[], dict[int, str]],
    dcv_cut: list[bool],
) -> Iterator[str]:
    """The cookie files to try for display *number*, in order. Each is read lazily, and
    *dcv_cut* gets ``True`` when the DCV directory had more entries than were read."""
    yield env.get(_XAUTHORITY, "")
    yield session.get(_XAUTHORITY, "")
    if dcv_dir:
        paths, complete = _dcv_cookie_files(dcv_dir)
        if not complete:
            dcv_cut.append(True)
        yield from paths
    yield xw.xauthority_path({"HOME": env.get("HOME", "")}, home=home) or ""
    yield servers().get(number, "")


def _first_holding_cookie(paths: Iterable[str], number: int, *, hostname: str | None) -> str:
    """The first of *paths* whose file holds a cookie for display *number*, or ``""``."""
    for path in paths:
        if not path:
            continue
        if xw.read_cookie({_XAUTHORITY: path}, display=number, hostname=hostname) is not None:
            return path
    return ""


__all__ = [
    "DCV_COOKIE_SUFFIX",
    "MAX_DCV_ENTRIES",
    "PREFERRED_DISPLAYS",
    "X_SERVER_NAMES",
    "discover",
    "names_display_server",
    "session_env",
    "user_x_servers",
]
