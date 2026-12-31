"""What the private desktop's programs start with: arguments, cookie, bus config, environment.

Builders and readers only: nothing here starts a process. The owner
(:mod:`kiro_crew.computer_use.private_desktop`) starts each program under its own
process-group supervisor with what these build, in one start's directory under the
hidden leaf (:class:`Generation`, ``g<token>/`` holding ``run/``, ``home/``, ``tmp/``,
the session bus config and the apps' copy of the cookie).

* **Xvfb** (:func:`xvfb_argv`) picks a free display itself (``-displayfd``) and names
  none on its command line: another gateway's discovery adopts only a server whose
  command line names ``:N``. It never listens on TCP, keeps MIT-SHM off (shared-memory
  pixels would be readable from the agent's sandbox, which shares the host's IPC
  namespace), and reads its cookie from a sealed memfd (:func:`sealed_cookie_fd`)
  rather than a file: a server re-reads its authority file, and one with no entries
  lets every local client in.
* **The apps' copy of the cookie** (:func:`write_apps_cookie`) is one FamilyWild entry
  for the display, mode 0600, written once Xvfb has answered with its number.
* **The session bus** (:func:`session_conf`, :func:`dbus_argv`) is a ``session`` bus
  that listens only on ``unix:path=<gen>/run/bus``, with EXTERNAL auth and no service
  directories, so it activates nothing.
* **The accessibility bus** is the stock launcher (:func:`launcher_argv`), whose own
  address must be one ``unix:path=`` below ``<gen>/run/`` (:func:`a11y_address`).
* **Environments** are allowlists, never a copy of the gateway's own:
  :func:`helper_env`, :func:`launcher_env` and :func:`app_env`. ``HOME``, the XDG base
  directories and ``TMPDIR`` point into the start's directory, so neither a helper nor
  an app reads a file the agent's sandbox can write in the real home; ``PATH``,
  ``XDG_DATA_DIRS`` and ``XDG_CONFIG_DIRS`` hold only system folders on a root-owned
  chain.
* **Readers** (:func:`read_line` and its two users) wait with ``poll``, which has no
  descriptor ceiling (the gateway raises its own limit far past ``select``'s 1023).
* **The group census** (:func:`census`) lists the processes a supervisor stands for by
  process group, session and parent, because the accessibility registry re-parents to
  pid 1 but keeps the launcher's group and session.

The cookie never appears in an argument, an environment value, an error or a log: only
the paths that hold it do.
"""

from __future__ import annotations

import errno
import math
import os
import secrets
import struct
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use.launch_linux import secure_chain
from kiro_crew.computer_use.types import PLATFORM_LINUX
from kiro_crew.computer_use.x11_wire import COOKIE_LENGTH, COOKIE_NAME, FAMILY_WILD
from kiro_crew.dbus_client import DBusAddressError, escape_address_value, parse_address

Clock = Callable[[], float]

SCREEN_WIDTH = 3200
SCREEN_HEIGHT = 2000
SCREEN_DEPTH = 24
#: One start's directory is ``g<token>`` under the leaf.
GENERATION_PREFIX = "g"
TOKEN_BYTES = 4
#: The apps' copy of the cookie and the session bus config, in one start's directory.
APPS_XAUTHORITY = "Xauthority"
SESSION_CONF = "session.conf"
#: The XDG defaults; only those on a root-owned chain are kept.
SYSTEM_DATA_DIRS: tuple[str, ...] = ("/usr/local/share", "/usr/share")
SYSTEM_CONFIG_DIRS: tuple[str, ...] = ("/etc/xdg",)
#: ``-displayfd`` answers with the number and a newline.
MAX_DISPLAY_LINE_BYTES = 8
#: The highest display number an X server picks.
MAX_DISPLAY_NUMBER = 65535
#: ``--print-address`` answers with the address, its guid and a newline.
MAX_ADDRESS_LINE_BYTES = 1024
MEMFD_NAME = "kirocrew-xauth"

#: Names a helper or an app keeps from the gateway's environment, when present.
_KEPT_NAMES = frozenset({"USER", "LOGNAME", "LANG", "LANGUAGE", "TZ"})
_KEPT_PREFIXES = ("LC_",)
#: What points a program at a desktop session; :func:`without_session` drops it.
SESSION_NAMES = frozenset(
    {
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XAUTHORITY",
        "DBUS_SESSION_BUS_ADDRESS",
        "AT_SPI_BUS_ADDRESS",
        "SWAYSOCK",
        "HYPRLAND_INSTANCE_SIGNATURE",
        "NIRI_SOCKET",
    }
)
SESSION_PREFIXES = ("XDG_",)

ERR_UNSAFE_SYSTEM_DIRS = "no system directory of {names} is on a root-owned chain"


class StartFailed(Exception):
    """A program of the private desktop did not answer as it must, so the start fails.

    ``str(exc)`` is a fixed phrase that names no secret.
    """


class A11yBusOutside(StartFailed):
    """The accessibility bus launcher answered a bus outside the start's folder.

    The installed launcher decides that, not one start: an older at-spi2-core launcher
    ignores ``XDG_RUNTIME_DIR`` and listens where its bus config says, so no retry helps.
    """


@dataclass(frozen=True)
class Generation:
    """One start's directory, ``<leaf>/g<token>``, and the paths in it."""

    leaf: str
    token: str

    @property
    def root(self) -> str:
        return os.path.join(self.leaf, GENERATION_PREFIX + self.token)

    @property
    def run(self) -> str:
        return os.path.join(self.root, "run")

    @property
    def home(self) -> str:
        return os.path.join(self.root, "home")

    @property
    def tmp(self) -> str:
        return os.path.join(self.root, "tmp")

    @property
    def bus(self) -> str:
        return os.path.join(self.run, "bus")

    @property
    def xauthority(self) -> str:
        return os.path.join(self.root, APPS_XAUTHORITY)

    @property
    def session_conf(self) -> str:
        return os.path.join(self.root, SESSION_CONF)


def new_token() -> str:
    """A fresh token for a start's directory: 8 hex digits."""
    return secrets.token_hex(TOKEN_BYTES)


# The X server and its cookie.


def xvfb_argv(xvfb: str, *, displayfd: int, auth_fd: int) -> list[str]:
    """Xvfb's whole command line: it writes its number to *displayfd* and reads memfd *auth_fd*.

    No ``:N`` token, never ``-ac``, ``-listen tcp`` or any host access.
    """
    return [
        xvfb,
        "-displayfd",
        str(displayfd),
        "-auth",
        f"/proc/self/fd/{auth_fd}",
        "-nolisten",
        "tcp",
        "-noreset",
        "-s",
        "0",
        "-dpms",
        "-extension",
        "MIT-SHM",
        "-screen",
        "0",
        f"{SCREEN_WIDTH}x{SCREEN_HEIGHT}x{SCREEN_DEPTH}",
    ]


def new_cookie() -> bytes:
    """A fresh MIT-MAGIC-COOKIE-1 value."""
    return secrets.token_bytes(COOKIE_LENGTH)


def authority_entry(cookie: bytes, *, display: "int | None" = None) -> bytes:
    """One FamilyWild authority entry for *cookie*, for *display* or for any display."""
    if len(cookie) != COOKIE_LENGTH:
        raise ValueError("a cookie is 16 bytes")

    def field(value: bytes) -> bytes:
        return struct.pack(">H", len(value)) + value

    number = b"" if display is None else str(display).encode("ascii")
    return (
        struct.pack(">H", FAMILY_WILD)
        + field(b"")
        + field(number)
        + field(COOKIE_NAME.encode("ascii"))
        + field(cookie)
    )


#: Linux's own values of the memfd flags and seals. A Python built against older headers
#: may name none of them; the kernel's values are fixed.
_LINUX_MEMFD_VALUES = {
    "MFD_CLOEXEC": 0x0001,
    "MFD_ALLOW_SEALING": 0x0002,
    "F_ADD_SEALS": 1033,
    "F_GET_SEALS": 1034,
    "F_SEAL_SEAL": 0x0001,
    "F_SEAL_SHRINK": 0x0002,
    "F_SEAL_GROW": 0x0004,
    "F_SEAL_WRITE": 0x0008,
}


def _libc() -> Any:
    import ctypes

    return ctypes.CDLL(None, use_errno=True)


def _memfd_create(name: str, flags: int) -> int:
    """``os.memfd_create``, or libc's own when this Python was built without it.

    A Python built against headers older than the C library it runs on (some
    python-build-standalone releases among them) has no ``os.memfd_create`` while the
    kernel and libc both provide it.
    """
    create = getattr(os, "memfd_create", None)
    if create is not None:
        return int(create(name, flags))
    import ctypes

    try:
        libc = _libc()
    except OSError:  # a statically linked interpreter has no libc to load
        libc = None
    libc_create = getattr(libc, "memfd_create", None)
    if libc_create is None:
        raise OSError(errno.ENOTSUP, "this system has no memfd_create")
    libc_create.argtypes = (ctypes.c_char_p, ctypes.c_uint)
    libc_create.restype = ctypes.c_int
    fd = int(libc_create(os.fsencode(name), flags))
    if fd < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return fd


def sealed_cookie_fd(cookie: bytes) -> int:
    """A memfd holding the server's authority entry, sealed against any change. Linux only.

    Sealed with SHRINK, GROW, WRITE and SEAL, so neither this process nor one that
    reaches the descriptor through ``/proc`` can empty or rewrite it. Close-on-exec: the
    one spawn that passes it keeps it open in the child. The caller closes it.
    """
    # A type guard, not a platform branch: mypy reads the Linux-only calls below by it.
    if not sys.platform.startswith("linux"):
        raise OSError(errno.ENOTSUP, "a sealed memfd needs Linux")
    import fcntl  # Linux only, checked above.

    def value(module: object, name: str) -> int:
        return int(getattr(module, name, _LINUX_MEMFD_VALUES[name]))

    seals = (
        value(fcntl, "F_SEAL_SHRINK")
        | value(fcntl, "F_SEAL_GROW")
        | value(fcntl, "F_SEAL_WRITE")
        | value(fcntl, "F_SEAL_SEAL")
    )
    data = authority_entry(cookie)
    fd = _memfd_create(MEMFD_NAME, value(os, "MFD_ALLOW_SEALING") | value(os, "MFD_CLOEXEC"))
    try:
        if os.write(fd, data) != len(data):
            raise OSError(errno.EIO, "the cookie memfd took a short write")
        fcntl.fcntl(fd, value(fcntl, "F_ADD_SEALS"), seals)
        if fcntl.fcntl(fd, value(fcntl, "F_GET_SEALS")) & seals != seals:
            raise OSError(errno.EPERM, "the cookie memfd could not be sealed")
    except BaseException:
        os.close(fd)
        raise
    return fd


def write_apps_cookie(gen: Generation, cookie: bytes, *, display: int) -> None:
    """Write the apps' copy of *cookie* for *display*: a new file, 0600, never through a link."""
    data = authority_entry(cookie, display=display)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(gen.xauthority, flags | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        if os.write(fd, data) != len(data):
            raise OSError(errno.EIO, "the apps' cookie took a short write")
    finally:
        os.close(fd)


# The session bus and the accessibility bus.


def bus_address(gen: Generation) -> str:
    """The session bus's one address: ``unix:path=<gen>/run/bus``, escaped as D-Bus asks."""
    return "unix:path=" + escape_address_value(gen.bus)


def session_conf(gen: Generation) -> str:
    """The session bus's config: one unix path, EXTERNAL auth, no service directories.

    The path goes in as :func:`bus_address` writes it: D-Bus escaping leaves only
    letters, digits and ``-_/.\\*``, none of which XML reads as markup.
    """
    return (
        '<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"\n'
        ' "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">\n'
        "<busconfig>\n"
        "  <type>session</type>\n"
        f"  <listen>{bus_address(gen)}</listen>\n"
        "  <auth>EXTERNAL</auth>\n"
        '  <policy context="default">\n'
        '    <allow send_destination="*"/>\n'
        '    <allow receive_sender="*"/>\n'
        '    <allow own="*"/>\n'
        "  </policy>\n"
        "</busconfig>\n"
    )


def dbus_argv(dbus_daemon: str, gen: Generation, *, print_fd: int) -> list[str]:
    """dbus-daemon's command line: in the foreground, *gen*'s config, the address to *print_fd*."""
    return [
        dbus_daemon,
        "--nofork",
        "--nopidfile",
        f"--config-file={gen.session_conf}",
        f"--print-address={print_fd}",
    ]


def launcher_argv(launcher: str) -> list[str]:
    """The stock accessibility bus launcher, starting its bus at once."""
    return [launcher, "--launch-immediately"]


def a11y_address(address: str, gen: Generation) -> str:
    """*address* when it is one ``unix:path=`` below *gen*'s run folder.

    Raises :class:`A11yBusOutside` for anything else: another transport, an abstract
    name, a list of addresses, or a path that is not a plain one under ``run/``.
    """
    if ";" in address:
        raise A11yBusOutside("the accessibility bus answered more than one address")
    try:
        found = parse_address(address)
    except DBusAddressError:
        raise A11yBusOutside("the accessibility bus answered no unix path") from None
    if len(found) != 1 or found[0][0] != "path":
        raise A11yBusOutside("the accessibility bus answered no unix path")
    path = found[0][1]
    if os.path.normpath(path) != path or not path.startswith(gen.run + os.sep):
        raise A11yBusOutside("the accessibility bus listens outside the private desktop's folder")
    return address


# Environments.


def without_session(base: Mapping[str, str]) -> dict[str, str]:
    """*base* with every name that points a program at a desktop session dropped."""
    return {
        name: value
        for name, value in base.items()
        if name not in SESSION_NAMES and not name.startswith(SESSION_PREFIXES)
    }


def system_dirs(candidates: Iterable[str]) -> str:
    """The real paths of *candidates* that are on a root-owned chain, ``:``-joined.

    Raises :class:`StartFailed` when none is.
    """
    names = tuple(candidates)
    kept: list[str] = []
    for candidate in names:
        real = os.path.realpath(candidate)
        if real not in kept and secure_chain(Path(real)):
            kept.append(real)
    if not kept:
        raise StartFailed(ERR_UNSAFE_SYSTEM_DIRS.format(names=", ".join(names)))
    return ":".join(kept)


def pinned_paths(gen: Generation) -> dict[str, str]:
    """The path-valued names every helper and app gets: inside *gen*, or system folders.

    ``HOME``, the XDG base directories, ``TMPDIR`` and ``XDG_RUNTIME_DIR`` are inside
    *gen*; ``PATH``, ``XDG_DATA_DIRS`` and ``XDG_CONFIG_DIRS`` keep only the system
    folders on a root-owned chain.
    """
    home = gen.home
    return {
        "PATH": system_dirs(launch_linux.SYSTEM_PATH.split(os.pathsep)),
        "HOME": home,
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
        "XDG_CACHE_HOME": os.path.join(home, ".cache"),
        "XDG_STATE_HOME": os.path.join(home, ".local", "state"),
        "TMPDIR": gen.tmp,
        "XDG_RUNTIME_DIR": gen.run,
        "XDG_DATA_DIRS": system_dirs(SYSTEM_DATA_DIRS),
        "XDG_CONFIG_DIRS": system_dirs(SYSTEM_CONFIG_DIRS),
    }


def helper_env(gen: Generation, base: Mapping[str, str]) -> dict[str, str]:
    """The whole environment of Xvfb and the session bus.

    From *base* only the account and locale names, then :func:`pinned_paths`.
    """
    kept = {
        name: value
        for name, value in base.items()
        if name in _KEPT_NAMES or name.startswith(_KEPT_PREFIXES)
    }
    return {**kept, **pinned_paths(gen)}


def overlay(gen: Generation, *, display: int, a11y: str = "") -> dict[str, str]:
    """What tells a client where the private desktop is: display, cookie, buses, toolkit.

    *a11y* is the accessibility bus address, checked with :func:`a11y_address`; empty
    before the bus has one.
    """
    env = {
        "DISPLAY": f":{display}",
        "XAUTHORITY": gen.xauthority,
        "DBUS_SESSION_BUS_ADDRESS": bus_address(gen),
        "XDG_RUNTIME_DIR": gen.run,
        "XDG_SESSION_TYPE": "x11",
        "GSK_RENDERER": "cairo",
        "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1",
    }
    if a11y:
        env["AT_SPI_BUS_ADDRESS"] = a11y_address(a11y, gen)
    return env


def launcher_env(gen: Generation, base: Mapping[str, str], *, display: int) -> dict[str, str]:
    """The whole environment of the accessibility bus launcher."""
    return {
        **helper_env(gen, base),
        **overlay(gen, display=display),
        "GSETTINGS_BACKEND": "memory",
    }


def app_env(gen: Generation, base: Mapping[str, str], *, display: int, a11y: str) -> dict[str, str]:
    """The whole environment of an app on the private desktop.

    The launch allowlist (:func:`launch_linux.spawn_env`) over *base* with its own
    session dropped and the private desktop's overlay in its place, then
    :func:`pinned_paths`, and GSettings kept in memory.
    """
    merged = {**without_session(base), **overlay(gen, display=display, a11y=a11y)}
    return {
        **launch_linux.spawn_env(merged),
        **pinned_paths(gen),
        "GSETTINGS_BACKEND": "memory",
    }


# Readers.


def input_poller(fds: Iterable[int]) -> Any:
    """A ``select.poll`` waiting for input on each of *fds*, or ``None`` where there is none.

    Asked of ``select`` itself rather than of the platform: Windows has no ``poll``.
    """
    import select

    make = getattr(select, "poll", None)
    if make is None:
        return None
    poller = make()
    mask = getattr(select, "POLLIN", 1)
    for fd in fds:
        poller.register(fd, mask)
    return poller


def read_line(
    fd: int,
    *,
    limit: int,
    deadline: float,
    clock: Clock = time.monotonic,
    watch: Iterable[int] = (),
) -> bytes:
    """One line from pipe *fd*, without its newline, at most *limit* bytes with it.

    Waits with ``poll``, so *fd* and the *watch* descriptors may be any number. Raises
    :class:`StartFailed` when a *watch* descriptor turns readable first (a pidfd: its
    process ended), at end of file, past *limit* bytes, or once *deadline* passes.
    """
    watched = frozenset(watch)
    poller = input_poller((fd, *watched))
    if poller is None:
        raise OSError(errno.ENOTSUP, "the private desktop's readers need POSIX")
    data = bytearray()
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise StartFailed("a program of the private desktop did not answer in time")
        events = poller.poll(math.ceil(remaining * 1000))
        if any(ready in watched for ready, _mask in events):
            raise StartFailed("a program of the private desktop ended before it answered")
        if not events:
            continue
        try:
            chunk = os.read(fd, limit + 1 - len(data))
        except OSError:
            raise StartFailed("a program of the private desktop could not be read") from None
        if not chunk:
            raise StartFailed("a program of the private desktop closed before it answered")
        data += chunk
        line, newline, _rest = data.partition(b"\n")
        if newline and len(line) < limit:
            return bytes(line)
        if newline or len(data) > limit:
            raise StartFailed("a program of the private desktop answered too much")


def read_display_number(
    fd: int, *, deadline: float, clock: Clock = time.monotonic, watch: Iterable[int] = ()
) -> int:
    """The number Xvfb writes to its ``-displayfd`` pipe: digits and a newline."""
    line = read_line(fd, limit=MAX_DISPLAY_LINE_BYTES, deadline=deadline, clock=clock, watch=watch)
    text = line.decode("ascii", "replace")
    if not text or not (text.isascii() and text.isdecimal()) or int(text) > MAX_DISPLAY_NUMBER:
        raise StartFailed("the X server answered no display number")
    return int(text)


def read_bus_address(
    fd: int,
    gen: Generation,
    *,
    deadline: float,
    clock: Clock = time.monotonic,
    watch: Iterable[int] = (),
) -> str:
    """The session bus's address, once dbus-daemon has printed it for *gen*.

    The printed text before its first ``,`` must be :func:`bus_address`, or
    :class:`StartFailed` is raised.
    """
    line = read_line(fd, limit=MAX_ADDRESS_LINE_BYTES, deadline=deadline, clock=clock, watch=watch)
    expected = bus_address(gen)
    if line.decode("ascii", "replace").partition(",")[0] != expected:
        raise StartFailed(
            "the session bus listens somewhere other than the private desktop's folder"
        )
    return expected


# The group census.


@dataclass(frozen=True)
class Census:
    """The processes a supervisor stands for, and those that left its group or session.

    ``members`` are every process whose process group or session is the leader's, or
    whose parent chain reaches it. ``strays`` are the members whose group or session is
    not the leader's: a group kill would not reach them.
    """

    members: tuple[int, ...]
    strays: tuple[int, ...]


#: ``/proc/<pid>/stat`` states of a process that has ended: a zombie, or one being reaped.
_ENDED_STATES = frozenset({"Z", "X", "x"})


def census(leader: int, *, proc_root: "Path | None" = None, limit: int = 32768) -> "Census | None":
    """:class:`Census` of supervisor *leader* from one ``/proc`` pass, or ``None``.

    ``None`` when ``/proc`` cannot be listed, the pass stops at *limit* entries, or no
    ``/proc`` is here (off Linux with no *proc_root*). A process that ends during the
    pass is left out, and so is a zombie, as the supervisor leaves it out of its group:
    it runs nothing and holds no file, and a PID 1 that does not reap keeps it for good.
    """
    root = proc_root if proc_root is not None else Path("/proc")
    if proc_root is None and backend_mod.platform_id_for_current_os() != PLATFORM_LINUX:
        return None
    stats: "dict[int, platform_compat.ProcStat]" = {}
    try:
        entries = os.scandir(root)
    except OSError:
        return None
    with entries:
        for entry in entries:
            if not (entry.name.isascii() and entry.name.isdecimal()):
                continue
            if len(stats) >= limit:
                return None
            pid = int(entry.name)
            stat = platform_compat.read_proc_stat(pid, proc_root=root)
            if stat is not None and stat.state not in _ENDED_STATES:
                stats[pid] = stat
    children: dict[int, list[int]] = {}
    for pid, stat in stats.items():
        if stat.ppid is not None:
            children.setdefault(stat.ppid, []).append(pid)
    below: set[int] = set()
    pending = [leader]
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in below:
                below.add(child)
                pending.append(child)
    members = sorted(
        pid
        for pid, stat in stats.items()
        if pid in below or pid == leader or leader in (stat.pgrp, stat.session)
    )
    strays = tuple(
        pid for pid in members if (stats[pid].pgrp, stats[pid].session) != (leader, leader)
    )
    return Census(members=tuple(members), strays=strays)


__all__ = [
    "Census",
    "Generation",
    "A11yBusOutside",
    "StartFailed",
    "a11y_address",
    "app_env",
    "authority_entry",
    "bus_address",
    "census",
    "dbus_argv",
    "helper_env",
    "launcher_argv",
    "launcher_env",
    "new_cookie",
    "new_token",
    "overlay",
    "pinned_paths",
    "read_bus_address",
    "read_display_number",
    "read_line",
    "sealed_cookie_fd",
    "session_conf",
    "system_dirs",
    "without_session",
    "write_apps_cookie",
    "xvfb_argv",
]
