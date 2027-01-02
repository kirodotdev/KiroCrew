"""Whether a Linux desktop's screen is locked, for the owner's live stream.

The stream asks before it reads the window (``live_capture_linux``), as the macOS and
Windows sources do. :func:`lock_reason` asks everyone who may know, and any one of
them that says so makes it locked (``screen_locked``):

* xscreensaver, through the property it keeps on the root window of the display the
  stream reads (:func:`_xscreensaver_locked`), over the stream's own X connection. It
  has no lock question on the bus;
* every screen saver in :data:`SCREEN_SAVERS` that owns its name, on every session bus
  the environment names (``dbus_client.session_bus_addresses``), not on the first one
  alone: a gateway can hold the address of a bus the desktop does not use, and one address
  can list several (:func:`_endpoints`). For each name:

  1. ``NameHasOwner`` on the bus. A name with no owner says nothing;
  2. ``GetActive`` on the owner. A real ``true`` is locked and a real ``false`` is not;
  3. an owner with no lock question (:data:`SAVER_HAS_NO_QUESTION`) says nothing either,
     as long as another one on that bus does. A desktop can own
     ``org.freedesktop.ScreenSaver`` for idle inhibition alone, as GNOME and
     xscreensaver do, and answer the lock question elsewhere;

* the login manager (:func:`_login_locked`), whose sessions carry a ``LockedHint``. GNOME
  sets it, and so does xss-lock around the lockers it starts (i3lock, slock and others
  that publish nothing themselves). Only a true hint of a session that has not ended
  counts: a false one is also what a locker that never sets it leaves.

It fails closed. A source is passed over only where it is proven to be none for this
screen, and this is the whole list; every other outcome holds the frame as a lock does,
as ``lock_unreadable``:

* a bus where nothing listens (``dbus_client.DBusNoListener``);
* a session bus that is another user's (:func:`_is_anothers`);
* a screen saver's name, or the login manager's, that the bus says nobody owns;
* an owner that has no lock question, while another on its bus answers it;
* a login session of another user, one that is gone or has no hint
  (:data:`LOGIN_HAS_NO_HINT`), and one that ended (:data:`LOGIN_STATE_ENDED`);
* a display with no xscreensaver property on it.

So a bus that is there and cannot be opened, as from a confined process, holds it, and
so does an address this client cannot use (``tcp:``, ``autolaunch:``, a malformed one). At
least one session bus of this user's own must have answered. With nobody to say anything
the screen reads as not locked: a desktop with no screen saver, such as the private
desktop, and a desktop whose locker tells no one, such as i3lock or slock started by
hand. Such a locker's window over the app is caught by the capture's obscured check
instead (``live_capture_linux``). Every call carries ``NO_AUTO_START``, so asking never
starts a screen saver, and every connection is closed before this returns.

The private desktop's environment names its own bus, and only that bus is asked
(``own_bus_only``): the per-user bus at ``/run/user/<uid>/bus`` and the login manager
speak for the real desktop, whose lock says nothing about the private desktop's screen.

:class:`LiveLockReads` keeps one answer for one tick at the stream's highest rate,
whichever chat's tick it is. A frame about to leave is never judged on a kept one.
"""

from __future__ import annotations

import logging
import os
import posixpath
import struct
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing

from kiro_crew import dbus_client, platform_compat
from kiro_crew.computer_use.live_source import REASON_LOCK_UNREADABLE, REASON_SCREEN_LOCKED
from kiro_crew.computer_use.x11_wire import ATOM_INTEGER, X11Connection
from kiro_crew.config.sections_computer_use import COMPUTER_USE_LIVE_MAX_FPS_CHOICES
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    BUS_PATH,
    DBusConnectError,
    DBusConnection,
    DBusError,
    DBusForeignBus,
    DBusNoListener,
    DBusRemoteError,
)

logger = logging.getLogger(__name__)

Connect = Callable[..., DBusConnection]

#: The screen savers asked on a session bus: (bus name, object path, interface). Each answers
#: ``GetActive`` with one bool. Most desktops own the freedesktop name;
#: GNOME, MATE, Cinnamon and Xfce answer on their own names. xfce4-screensaver 4.18
#: owns only ``org.xfce.ScreenSaver``.
SCREEN_SAVERS = (
    ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "org.freedesktop.ScreenSaver"),
    ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver"),
    ("org.mate.ScreenSaver", "/org/mate/ScreenSaver", "org.mate.ScreenSaver"),
    ("org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver", "org.cinnamon.ScreenSaver"),
    ("org.xfce.ScreenSaver", "/org/xfce/ScreenSaver", "org.xfce.ScreenSaver"),
)

#: The name xscreensaver's bus helper owns beside the freedesktop one. It answers no lock
#: question; it says that the property on the root window is a running xscreensaver's.
XSCREENSAVER_NAME = "org.jwz.XScreenSaver"
#: What xscreensaver keeps on the root window: INTEGER words, the first of them the atom
#: ``LOCK`` or ``BLANK`` while it is locked or blanked and 0 otherwise.
XSCREENSAVER_PROPERTY = "_SCREENSAVER_STATUS"

LOGIN_NAME = "org.freedesktop.login1"
LOGIN_PATH = "/org/freedesktop/login1"
LOGIN_MANAGER = "org.freedesktop.login1.Manager"
LOGIN_SESSION = "org.freedesktop.login1.Session"
#: The ``State`` of a session that ended and is still listed.
LOGIN_STATE_ENDED = "closing"
#: Where the system bus listens unless the environment names another place.
SYSTEM_BUS_ADDRESS = "unix:path=/run/dbus/system_bus_socket"

#: The error replies that prove the owner of a screen saver's name has no ``GetActive``.
#: GNOME's idle-inhibit owner of the freedesktop name answers ``NotSupported``. An owner
#: that went away since the name was looked up gives another error, which is a lock.
SAVER_HAS_NO_QUESTION = frozenset(
    {
        "org.freedesktop.DBus.Error.UnknownMethod",
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.UnknownObject",
        "org.freedesktop.DBus.Error.NotSupported",
    }
)
#: The error replies that prove a login session has no ``LockedHint``: it ended since the
#: list, or the login manager is older than the hint.
LOGIN_HAS_NO_HINT = frozenset(
    {
        "org.freedesktop.DBus.Error.UnknownObject",
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.UnknownProperty",
    }
)

#: The longest one probe takes, inside the tick's own deadline: a screen saver that
#: does not answer pauses the stream and leaves the tick most of its time.
LIVE_LOCK_PROBE_SECS = 0.5
#: How long one answer serves: one tick at the stream's highest frame rate.
LIVE_LOCK_REUSE_SECS = 1.0 / max(COMPUTER_USE_LIVE_MAX_FPS_CHOICES)


def lock_reason(
    env: Mapping[str, str],
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    connect: Connect = dbus_client.connect,
    display: X11Connection,
    own_bus_only: bool = False,
) -> str:
    """Why the screen of the desktop *env* names may not be shown, or ``""``. Never raises.

    ``screen_locked`` when somebody says it is locked, ``lock_unreadable`` when that cannot
    be told. ``""`` only when a session bus of this user's answered and nobody asked said
    locked or was passed over without proof; see the module's docstring for who is asked. *own_bus_only* asks only
    the buses *env* itself names, never the per-user ``/run/user/<uid>/bus`` nor the
    login manager. *display* is the stream's connection to the X server it captures.
    """

    def opened(address: str, *, session: bool) -> DBusConnection | None:
        """The bus at *address*, or ``None`` when it is proven to say nothing here."""
        try:
            return connect(address, uid=uid, deadline=deadline, clock=clock)
        except DBusNoListener:
            return None
        except DBusError as exc:
            if session and _is_anothers(address, exc, uid):
                return None
            raise

    try:
        xscreensaver = _xscreensaver_locked(display, deadline)
        if xscreensaver:
            return REASON_SCREEN_LOCKED
        asked = False
        fallback_uid = None if own_bus_only else uid
        # The private desktop is never asked about the host's system bus, nor compared with it.
        system = (
            []
            if own_bus_only
            else _endpoints([env.get("DBUS_SYSTEM_BUS_ADDRESS") or SYSTEM_BUS_ADDRESS])
        )
        for address in _endpoints(dbus_client.session_bus_addresses(env, uid=fallback_uid)):
            bus = opened(address, session=True)
            if bus is None:
                continue
            # The system bus lets everybody in: named as a session bus, it is still not one.
            asked = asked or (bus.owner == uid and not _is_one_of(address, system))
            with closing(bus):
                if _savers_locked(bus, deadline=deadline, x_answered=xscreensaver is False):
                    return REASON_SCREEN_LOCKED
        if not asked:
            return REASON_LOCK_UNREADABLE
        if own_bus_only:
            return ""
        for address in system:
            bus = opened(address, session=False)
            if bus is None:
                continue
            with closing(bus):
                if _login_locked(bus, uid=uid, deadline=deadline):
                    return REASON_SCREEN_LOCKED
        return ""
    except Exception as exc:  # noqa: BLE001 - a lock that could not be read holds the frame
        logger.debug("the screen lock could not be read (%s)", type(exc).__name__)
        return REASON_LOCK_UNREADABLE


def _endpoints(addresses: Iterable[str]) -> list[str]:
    """Each socket *addresses* name, once, as an address of its own.

    ``connect`` takes the first of a ``;`` list that answers, since the list should name
    one bus. Nothing holds it to that, and a lock another entry reports is one too. An
    entry ``connect`` could not use raises ``DBusAddressError``: it names a bus that is
    then never asked.
    """
    found: dict[str, None] = {}
    for address in addresses:
        for entry in list(filter(None, address.split(";"))) or [address]:
            ((kind, value),) = dbus_client.parse_address(entry)
            found[f"unix:{kind}={dbus_client.escape_address_value(value)}"] = None
    return list(found)


def _is_one_of(address: str, others: Iterable[str]) -> bool:
    """Whether *address* leads to the same socket as one of *others*, through any link."""

    def where(one: str) -> tuple[str, str]:
        ((kind, value),) = dbus_client.parse_address(one)
        return kind, os.path.realpath(value) if kind == "path" else value

    return where(address) in {where(other) for other in others}


def _uids_are_the_hosts() -> bool:
    """Whether a uid means here what it means to the host's ``logind``: no user namespace
    renumbers it. ``False`` when the map cannot be read."""
    uid_map = platform_compat._read_uid_map("self")
    return uid_map is not None and platform_compat._maps_every_uid(uid_map)


def _is_anothers(address: str, exc: DBusError, uid: int | None) -> bool:
    """Whether *exc*, from the session bus *address*, proves that bus is another user's.

    It is when the kernel names another user behind the socket. An owner this user
    namespace does not map may be anyone, this user or root included. It is too when the
    socket cannot be reached and lies in another user's runtime directory, which
    ``logind`` makes private to them: an address taken from their environment. The
    directory's number says so only where uids are the host's.
    """
    if isinstance(exc, DBusForeignBus):
        unmapped = platform_compat._linux_overflow_uid()
        return unmapped is not None and exc.owner != unmapped
    ((kind, value),) = dbus_client.parse_address(address)
    if not isinstance(exc, DBusConnectError) or kind != "path":
        return False
    owner = posixpath.normpath(value).removeprefix("/run/user/").partition("/")[0]
    return owner.isdecimal() and int(owner) != uid and _uids_are_the_hosts()


def _xscreensaver_locked(display: X11Connection, deadline: float) -> bool | None:
    """What xscreensaver's property on *display* says; ``None`` with none.

    It keeps the property on the root of screen 0, whichever screen the stream reads.
    A blanked screen reads as locked too, as ``GetActive`` does for the others. Raises
    ``ValueError`` on a value of another shape. The property outlives an xscreensaver that was killed, so
    a lock it left behind stays one until the next xscreensaver writes it.
    """
    with display.until(deadline):
        prop = display.intern_atom(XSCREENSAVER_PROPERTY)
        root = display.setup.screens[0].root
        reply = display.get_property(root, prop, long_length=1) if prop else None
    if reply is None:
        return None
    if reply.type != ATOM_INTEGER or reply.format != 32 or len(reply.value) != 4:
        raise ValueError("xscreensaver's property is not one number")
    return struct.unpack("<I", reply.value) != (0,)


def _has_owner(bus: DBusConnection, name: str, *, deadline: float) -> bool:
    """``NameHasOwner``; raises ``ValueError`` on a reply that is not one bool."""
    reply = bus.call(
        BUS_NAME, BUS_PATH, BUS_INTERFACE, "NameHasOwner", "s", (name,), deadline=deadline
    )
    if len(reply) != 1 or not isinstance(reply[0], bool):
        raise ValueError("the bus answered NameHasOwner with something other than one bool")
    return reply[0]


def _savers_locked(bus: DBusConnection, *, deadline: float, x_answered: bool) -> bool:
    """Whether any of :data:`SCREEN_SAVERS` on *bus* is locked.

    Raises ``ValueError`` when none of those with an owner can say, and on a reply that is
    not one bool.

    *x_answered*: xscreensaver's property says not locked. It speaks for the names on
    this bus that have no answer only where xscreensaver's own name has an owner, so a
    property a gone xscreensaver left behind speaks for nobody.
    """
    owned = answered = False
    for name, path, interface in SCREEN_SAVERS:
        if not _has_owner(bus, name, deadline=deadline):
            continue
        owned = True
        try:
            active = bus.call(name, path, interface, "GetActive", deadline=deadline)
        except DBusRemoteError as exc:
            if exc.name in SAVER_HAS_NO_QUESTION:
                continue
            raise
        if len(active) != 1 or not isinstance(active[0], bool):
            raise ValueError("a screen saver answered GetActive with something other than one bool")
        if active[0]:
            return True
        answered = True
    if not owned or answered:
        return False
    if x_answered and _has_owner(bus, XSCREENSAVER_NAME, deadline=deadline):
        return False
    raise ValueError("no screen saver on the bus answers the lock question")


def _login_locked(bus: DBusConnection, *, uid: int | None, deadline: float) -> bool:
    """Whether the login manager on the system *bus* marks a session of *uid* locked."""
    if not _has_owner(bus, LOGIN_NAME, deadline=deadline):
        return False
    (sessions,) = bus.call(LOGIN_NAME, LOGIN_PATH, LOGIN_MANAGER, "ListSessions", deadline=deadline)
    if not isinstance(sessions, list):
        raise ValueError("the login manager answered ListSessions with something else")
    for _session_id, owner, _user, _seat, path in sessions:
        if type(owner) is not int:
            raise ValueError("the login manager listed a session whose owner is not a number")
        if owner != uid:
            continue
        try:
            hint = bus.get_property(
                LOGIN_NAME, path, LOGIN_SESSION, "LockedHint", deadline=deadline
            )
        except DBusRemoteError as exc:
            if exc.name in LOGIN_HAS_NO_HINT:
                continue
            raise
        if not isinstance(hint, bool):
            raise ValueError("the login manager answered LockedHint with something else")
        if not hint:
            continue
        # A session that ended stays listed, with the hint it had, while a program it left
        # behind runs. Only that state is passed over; one that cannot be read is a lock.
        state = bus.get_property(LOGIN_NAME, path, LOGIN_SESSION, "State", deadline=deadline)
        if state != LOGIN_STATE_ENDED:
            return True
    return False


class LiveLockReads:
    """The stream's lock answers, each kept for one tick.

    Built once per backend on the live hub's thread, which runs one tick at a time.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._read_at: float | None = None
        self._reason = REASON_LOCK_UNREADABLE

    def reason(self, probe: Callable[[], str], *, fresh: bool = False) -> str:
        """The answer read under :data:`LIVE_LOCK_REUSE_SECS` ago, else *probe*'s now.

        *fresh* always asks *probe*, and keeps what it says.
        """
        now = self._clock()
        recent = self._read_at is not None and now - self._read_at < LIVE_LOCK_REUSE_SECS
        if fresh or not recent:
            self._reason = probe()
            self._read_at = now
        return self._reason


__all__ = [
    "LIVE_LOCK_PROBE_SECS",
    "LIVE_LOCK_REUSE_SECS",
    "LOGIN_HAS_NO_HINT",
    "SAVER_HAS_NO_QUESTION",
    "SCREEN_SAVERS",
    "LiveLockReads",
    "lock_reason",
]
