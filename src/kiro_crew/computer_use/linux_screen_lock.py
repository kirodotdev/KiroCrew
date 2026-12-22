"""Whether a Linux desktop's screen is locked, for the owner's live stream.

The stream asks before it reads the window (``live_capture_linux``), as the macOS and
Windows sources do. The question goes to the session bus through
:mod:`kiro_crew.dbus_client`, the client the AT-SPI bus is found with, and nothing
else is read: no process, no X property and no file.

:func:`screen_locked` connects to the first session bus the environment names
(``dbus_client.session_bus_addresses``) that answers, then asks each screen saver in
:data:`SCREEN_SAVERS` in turn:

1. ``NameHasOwner`` on the bus. A name with no owner gives way to the next one, and a
   reply that is not one bool reads as locked at once;
2. ``GetActive`` on the owner. A real ``true`` is locked and a real ``false`` is not;
3. an owner whose ``GetActive`` is not there (:data:`NO_ANSWER_ERRORS`: the method, its
   interface or its object is unknown, or the owner says it is not supported) gives way
   to the next name too. A desktop can own ``org.freedesktop.ScreenSaver`` for idle
   inhibition alone and answer the lock question on its own name.

It fails closed. A bus that does not connect, a call that errs any other way or runs
out of time, a reply that is not one bool, and an owner seen with no name answering
all read as locked. Only a bus on which none of the names has an owner reads as not
locked: a desktop with no screen saver on the bus, such as the private desktop, whose
session bus has no service directories, and a desktop whose locker owns none of the
names, such as xscreensaver, which has no name on the bus. That locker's window over
the app is caught by the capture's obscured check instead (``live_capture_linux``).
Every call carries ``NO_AUTO_START``, so asking never starts a screen saver, and the
connection is closed before this returns.

The private desktop's environment names its own bus, and only that bus is asked
(``own_bus_only``): the per-user bus at ``/run/user/<uid>/bus`` is the real desktop's,
whose lock says nothing about the private desktop's screen.

:class:`LiveLockReads` keeps one answer for one tick at the stream's highest rate, so
the stream asks at most once a tick, whichever chat's tick it is.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping

from kiro_crew import dbus_client
from kiro_crew.config.sections_computer_use import COMPUTER_USE_LIVE_MAX_FPS_CHOICES
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    BUS_PATH,
    DBusConnection,
    DBusError,
    DBusRemoteError,
)

logger = logging.getLogger(__name__)

Connect = Callable[..., DBusConnection]

#: The screen savers asked, in order: (bus name, object path, interface). Each answers
#: ``GetActive`` with one bool. The freedesktop name comes first, as most desktops own
#: it; GNOME, MATE, Cinnamon and Xfce answer on their own names. xfce4-screensaver 4.18
#: owns only ``org.xfce.ScreenSaver``.
SCREEN_SAVERS = (
    ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "org.freedesktop.ScreenSaver"),
    ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver"),
    ("org.mate.ScreenSaver", "/org/mate/ScreenSaver", "org.mate.ScreenSaver"),
    ("org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver", "org.cinnamon.ScreenSaver"),
    ("org.xfce.ScreenSaver", "/org/xfce/ScreenSaver", "org.xfce.ScreenSaver"),
)

#: The error replies that say an owner has no ``GetActive`` to answer, so the next
#: name is asked. Every other error reads as locked.
NO_ANSWER_ERRORS = frozenset(
    {
        "org.freedesktop.DBus.Error.UnknownMethod",
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.UnknownObject",
        "org.freedesktop.DBus.Error.NotSupported",
    }
)

#: The longest one probe takes, inside the tick's own deadline: a screen saver that
#: does not answer pauses the stream as locked and leaves the tick most of its time.
LIVE_LOCK_PROBE_SECS = 0.5
#: How long one answer serves: one tick at the stream's highest frame rate.
LIVE_LOCK_REUSE_SECS = 1.0 / max(COMPUTER_USE_LIVE_MAX_FPS_CHOICES)


def screen_locked(
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    connect: Connect = dbus_client.connect,
    own_bus_only: bool = False,
) -> bool:
    """Whether the screen of the desktop *env* names is locked. Never raises.

    True unless a session bus connected and either a screen saver on it answered
    ``GetActive`` with a real ``false``, or none of :data:`SCREEN_SAVERS` has an owner.
    *own_bus_only* asks only the buses *env* itself names, never the per-user
    ``/run/user/<uid>/bus``; with none that connects, the screen reads as locked.
    """
    bus: DBusConnection | None = None
    try:
        bus = _session_bus(
            env,
            uid=uid,
            deadline=deadline,
            clock=clock,
            connect=connect,
            fallback_uid=None if own_bus_only else uid,
        )
        return bus is None or _ask(bus, deadline=deadline)
    except Exception as exc:  # noqa: BLE001 - a lock that could not be read reads as locked
        logger.debug("the screen lock could not be read (%s)", type(exc).__name__)
        return True
    finally:
        if bus is not None:
            bus.close()


def _session_bus(
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float],
    connect: Connect,
    fallback_uid: int | None,
) -> DBusConnection | None:
    """The first session bus *env* names, or *fallback_uid*'s, that connects; else ``None``."""
    for address in dbus_client.session_bus_addresses(env, uid=fallback_uid):
        try:
            return connect(address, uid=uid, deadline=deadline, clock=clock)
        except DBusError as exc:
            logger.debug("a session bus candidate did not connect (%s)", exc.name)
    return None


def _ask(bus: DBusConnection, *, deadline: float) -> bool:
    """The first real answer of :data:`SCREEN_SAVERS` on *bus*; see :func:`screen_locked`."""
    owned = False
    for name, path, interface in SCREEN_SAVERS:
        reply = bus.call(
            BUS_NAME, BUS_PATH, BUS_INTERFACE, "NameHasOwner", "s", (name,), deadline=deadline
        )
        if len(reply) != 1 or not isinstance(reply[0], bool):
            # Not the one bool the bus daemon sends: read as locked, as any bad reply is.
            return True
        if not reply[0]:
            continue
        owned = True
        try:
            active = bus.call(name, path, interface, "GetActive", deadline=deadline)
        except DBusRemoteError as exc:
            if exc.name in NO_ANSWER_ERRORS:
                continue
            raise
        return not (len(active) == 1 and active[0] is False)
    return owned


class LiveLockReads:
    """The stream's lock answers: one probe at most each tick, kept for one tick.

    Built once per backend on the live hub's thread, which runs one tick at a time.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._read_at: float | None = None
        self._locked = True

    def locked(self, probe: Callable[[], bool]) -> bool:
        """The answer read under :data:`LIVE_LOCK_REUSE_SECS` ago, else *probe*'s now."""
        now = self._clock()
        if self._read_at is not None and now - self._read_at < LIVE_LOCK_REUSE_SECS:
            return self._locked
        self._locked = probe()
        self._read_at = now
        return self._locked


__all__ = [
    "LIVE_LOCK_PROBE_SECS",
    "LIVE_LOCK_REUSE_SECS",
    "NO_ANSWER_ERRORS",
    "SCREEN_SAVERS",
    "LiveLockReads",
    "screen_locked",
]
