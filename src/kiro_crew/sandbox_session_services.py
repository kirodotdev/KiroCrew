"""Find the user service manager and the session buses a namespace spawn hides.

A same-uid process that reaches one of them can start programs outside its sandbox.
``sandbox_argv`` reads the endpoints here for the plan. One of the owners
``kiro_crew.sandbox`` is carved into: every name here stays readable and patchable as
``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import contextlib
import contextvars
import errno
import os
import socket
import stat
from typing import TYPE_CHECKING

from kiro_crew import sandbox_plan

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


def _runtime_dir_is_durable(runtime_dir: str) -> bool:
    """Whether *runtime_dir* (the plan's ``/run/user/$UID``) survives session churn.

    The launcher stages the bind sources that mask ``.env`` and the other crew-home
    leaves on ``/run/user/$UID`` first when this holds (see
    ``sandbox_plan.namespace_payload``). That runtime directory belongs to the login
    session; a PER-USER systemd manager keeps it coherent while the user is logged in,
    and logind removes and remakes it on a host WITHOUT one as sessions come and go. A
    bind source pinned inside it when that happens leaves the host leaf a bind of a
    now-empty inode -- a 0-byte ``.env``.

    The caller passes the SAME root the plan stages on
    (``sandbox_plan.user_runtime_root``), never ``XDG_RUNTIME_DIR``: a manager found
    under a different runtime dir says nothing about the one the bind sources use.

    "A live manager" is the one LISTENING on its own private control socket,
    ``<runtime_dir>/systemd/private`` (which ``systemctl --user`` dials). Only the
    manager creates that socket. The session ``bus`` is not evidence: a plain
    ``dbus-daemon --session`` listens there with no manager behind it, which is
    exactly the host this order exists for. The test is a NON-BLOCKING ``connect()``,
    not a stat of the socket FILE: a manager that died leaves the file behind, and only
    a connect tells that apart from a live listener. ``connect_ex`` returning 0
    (connected) or ``EAGAIN`` (listener with a full backlog) proves someone is
    listening; anything else -- refused, no file, non-POSIX -- reads as not durable and
    takes the ``/dev/shm`` order, the safe default (being wrong there only trades
    ``/run/user/$UID``'s login-scoped auto-reclaim for ``/dev/shm``, which the janitor
    reclaims too). The socket is closed at once, before any handshake, which the
    manager treats as an ordinary client hang-up.
    """
    path = os.path.join(runtime_dir, "systemd", "private")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.setblocking(False)
            err = probe.connect_ex(path)
    except (OSError, AttributeError) as exc:
        # AttributeError: no AF_UNIX on this platform.
        err = getattr(exc, "errno", None) or errno.EIO
    return err in (0, errno.EAGAIN, errno.EINPROGRESS)


#: The directories under a runtime dir that hold an endpoint which starts programs for a
#: same-uid caller: the user service manager's own sockets, and the accessibility bus,
#: a second bus daemon with service activation of its own, and the session bus's
#: runtime service folder (``dbus-1/services``), which it loads activatable services from.
_SESSION_SERVICE_DIR_LEAVES = ("systemd", "at-spi", "dbus-1")
#: The bus address variables whose ``unix:path=`` sockets are masked too.
_BUS_ADDRESS_ENV_KEYS = ("DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS")


#: Set by :func:`session_services_kept` for a spawn whose call site passed
#: ``keep_session_services=True``: a pod CLI call that starts, stops or reads pods as
#: user units. Every other spawn masks the manager and the buses.
_SESSION_SERVICES_KEPT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "kirocrew_sandbox_session_services_kept", default=False
)


@contextlib.contextmanager
def session_services_kept(kept: bool) -> Iterator[None]:
    """Plan the spawns wrapped inside this block with the session services left as is."""
    token = _SESSION_SERVICES_KEPT.set(kept)
    try:
        yield
    finally:
        _SESSION_SERVICES_KEPT.reset(token)


def _precreate_service_dir(runtime: str, path: str, uid: int) -> None:
    """Create *path* (mode 0700) in a runtime dir this uid owns, so it is always masked.

    The accessibility bus daemon starts on demand and the user manager can start at a
    later login, each creating its directory then. A directory that exists when the
    sandbox starts is masked whole, so one made now keeps a later socket inside it
    hidden from a sandbox started before. Both daemons accept an existing directory.
    Nothing is created in a runtime dir another uid owns, or reached through a link.
    """
    try:
        st = os.lstat(runtime)
        if uid < 0 or st.st_uid != uid or not stat.S_ISDIR(st.st_mode):
            return
        os.mkdir(path, 0o700)
    except OSError:
        return


def _session_service_endpoints(
    uid: int, environ: Mapping[str, str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(dirs, sockets)``: the session service endpoints the namespace sandbox hides.

    Read for ``/run/user/<uid>`` and for ``XDG_RUNTIME_DIR`` when that names another
    directory, because clients derive both paths themselves, and for every
    ``unix:path=`` socket the gateway's bus address variables name. Only entries that
    exist now are listed, each under its resolved spelling as well as its written one,
    so a runtime dir reached through a link is masked at the name the kernel reaches.
    A socket inside a listed directory is left to the directory's mask. An abstract or
    network address has no name to mask and is skipped (the launcher sets every bus
    address to ``disabled:`` instead).
    """
    from kiro_crew.dbus_client import DBusAddressError, parse_address

    runtimes = [sandbox_plan.user_runtime_root(uid)]
    xdg = environ.get("XDG_RUNTIME_DIR", "")
    if os.path.isabs(xdg):
        runtimes.append(os.path.normpath(xdg))

    def spellings(path: str) -> list[str]:
        return list(dict.fromkeys((os.path.normpath(path), os.path.realpath(path))))

    dirs: list[str] = []
    for runtime in dict.fromkeys(runtimes):
        for leaf in _SESSION_SERVICE_DIR_LEAVES:
            path = os.path.join(runtime, leaf)
            _precreate_service_dir(runtime, path, uid)
            if os.path.isdir(path):
                dirs.extend(spellings(path))
    candidates = [os.path.join(runtime, "bus") for runtime in dict.fromkeys(runtimes)]
    for key in _BUS_ADDRESS_ENV_KEYS:
        address = environ.get(key, "")
        if not address:
            continue
        try:
            entries = parse_address(address)
        except DBusAddressError:
            continue
        candidates.extend(value for kind, value in entries if kind == "path")
    sockets: list[str] = []
    for candidate in candidates:
        try:
            if not stat.S_ISSOCK(os.stat(candidate).st_mode):
                continue
        except OSError:
            continue
        for spelling in spellings(candidate):
            if not any(sandbox_plan.path_within(spelling, d) for d in dirs):
                sockets.append(spelling)
    return tuple(dict.fromkeys(dirs)), tuple(dict.fromkeys(sockets))
