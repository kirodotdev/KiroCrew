"""An in-memory session bus for the live stream's lock probe, on the ``DBusConnection`` surface.

:class:`FakeSessionBus` answers the daemon's ``NameHasOwner`` and each screen saver's
``GetActive`` the way a session bus with those owners does. A saver's answer is a bool
(``GetActive``'s reply), an error name (an ERROR reply), :data:`HANG` (no reply: the
clock runs to the call's bound and the call times out) or a raw ``(signature, body)``
for a reply of another shape. A system bus has the login manager under :data:`LOGIN`,
whose answer is its sessions: ``(uid, LockedHint)`` or ``(uid, LockedHint, State)`` rows,
or an answer as above to ``ListSessions``. Every call's arguments and every reply go through
:mod:`kiro_crew.dbus_wire` with their real signatures, and every call is recorded.

:class:`FakeSessionBuses` is the ``connect`` seam: one fresh connection per connect,
from the answers set for that address, or the error set for it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kiro_crew import dbus_client, dbus_wire
from kiro_crew.computer_use import linux_screen_lock as lock
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    BUS_PATH,
    PROPERTIES_INTERFACE,
    DBusConnection,
    DBusConnectionLost,
    DBusRemoteError,
    DBusTimeout,
)
from kiro_crew.dbus_wire import Variant

UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"
UNKNOWN_OBJECT = "org.freedesktop.DBus.Error.UnknownObject"
SERVICE_UNKNOWN = "org.freedesktop.DBus.Error.ServiceUnknown"
ACCESS_DENIED = "org.freedesktop.DBus.Error.AccessDenied"
FAILED = "org.freedesktop.DBus.Error.Failed"

FREEDESKTOP = "org.freedesktop.ScreenSaver"
GNOME = "org.gnome.ScreenSaver"
MATE = "org.mate.ScreenSaver"
CINNAMON = "org.cinnamon.ScreenSaver"
#: xfce4-screensaver's one name: 4.18.3 owns no other.
XFCE = "org.xfce.ScreenSaver"

#: The other name xscreensaver's bus helper owns, which answers no lock question.
XSCREENSAVER = "org.jwz.XScreenSaver"
#: The login manager on the system bus.
LOGIN = "org.freedesktop.login1"
_LOGIN_PATH = "/org/freedesktop/login1"

#: What the login manager calls a session's ``State``.
STATES = ("active", "online", "closing")

#: An answer that is no reply at all.
HANG = object()

_WHERE = {name: (path, iface) for name, path, iface in lock.SCREEN_SAVERS}


class FakeSessionBus:
    """One connection to a session bus whose screen savers answer from *savers*."""

    unique_name = ":1.7"
    #: The uid behind the socket; the connecting user's own unless a test sets another.
    owner: Any = "the caller's"

    def __init__(self, savers: Mapping[str, Any], *, clock: Any = None) -> None:
        self.savers = dict(savers)
        self.clock = clock
        #: ``(destination, path, interface, member, args)`` of every call, in order.
        self.calls: list[tuple[str, str, str, str, tuple[Any, ...]]] = []
        #: The deadline of every call, in order.
        self.deadlines: list[float] = []
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    def call(
        self,
        destination: str,
        path: str,
        interface: str,
        member: str,
        signature: str = "",
        args: tuple[Any, ...] = (),
        *,
        deadline: float,
    ) -> tuple[Any, ...]:
        if self._closed:
            raise DBusConnectionLost("the D-Bus connection is closed")
        dbus_wire.marshal_body(signature, tuple(args))
        self.calls.append((destination, path, interface, member, tuple(args)))
        self.deadlines.append(deadline)
        answer = self._answer(destination, path, interface, member, tuple(args))
        if answer is HANG:
            if self.clock is not None and deadline > self.clock.monotonic():
                self.clock.advance(deadline - self.clock.monotonic())
            raise DBusTimeout("the D-Bus call was not answered in time")
        if isinstance(answer, str):
            raise DBusRemoteError(answer)
        reply_signature, body = answer
        data = dbus_wire.marshal_body(reply_signature, body)
        return dbus_wire.unmarshal_body(reply_signature, data, little=True)

    def _answer(
        self, destination: str, path: str, interface: str, member: str, args: tuple[Any, ...]
    ) -> Any:
        if destination == BUS_NAME:
            if (path, interface, member) == (BUS_PATH, BUS_INTERFACE, "NameHasOwner"):
                return self.savers.get("NameHasOwner", ("b", (args[0] in self.savers,)))
            return UNKNOWN_METHOD
        if destination not in self.savers:
            return SERVICE_UNKNOWN
        if destination == LOGIN:
            return self._login(path, interface, member, args)
        if (path, interface) != _WHERE.get(destination) or member != "GetActive":
            return UNKNOWN_METHOD
        answer = self.savers[destination]
        if isinstance(answer, bool):
            return ("b", (answer,))
        return answer

    def _login(self, path: str, interface: str, member: str, args: tuple[Any, ...]) -> Any:
        sessions = self.savers[LOGIN]
        if (path, interface, member) == (_LOGIN_PATH, f"{LOGIN}.Manager", "ListSessions"):
            if not isinstance(sessions, list):
                return sessions
            rows = [
                (str(n), uid, "user", "seat0", f"{_LOGIN_PATH}/session/_{n}")
                for n, (uid, *_rest) in enumerate(sessions)
            ]
            return ("a(susso)", (rows,))
        assert (interface, member) == (PROPERTIES_INTERFACE, "Get")
        interface, name = args
        assert interface == f"{LOGIN}.Session"
        _uid, hint, *state = sessions[int(path.rpartition("_")[2])]
        if name == "State":
            answer = state[0] if state else "active"
            return ("v", (Variant("s", answer),)) if answer in STATES else answer
        assert name == "LockedHint"
        return ("v", (Variant("b", hint),)) if isinstance(hint, bool) else hint

    get_property = DBusConnection.get_property

    def asked(self, member: str) -> list[str]:
        """The destination, or for ``NameHasOwner`` the name, of each *member* call."""
        return [c[4][0] if member == "NameHasOwner" else c[0] for c in self.calls if c[3] == member]


class FakeSessionBuses:
    """The ``connect`` seam: an address's answers, or the error its connect raises."""

    def __init__(self, buses: Mapping[str, Any] | None = None, *, clock: Any = None) -> None:
        #: Address to a mapping of saver answers, or to a :class:`DBusError` to raise. No entry: nothing listens.
        self.buses: dict[str, Any] = dict(buses or {})
        self.clock = clock
        #: ``(address, deadline)`` of every connect, in order.
        self.connects: list[tuple[str, float]] = []
        #: Every connection handed out, in order.
        self.opened: list[FakeSessionBus] = []

    def __call__(self, address: str, *, uid: Any, deadline: float, clock: Any) -> FakeSessionBus:
        self.connects.append((address, deadline))
        found: Any = None
        for entry in address.split(";"):
            # As the real one: the first entry where anything listens decides.
            if entry in self.buses:
                found = self.buses[entry]
                break
        if found is None:
            raise dbus_client.DBusNoListener("nothing listens")
        if isinstance(found, BaseException):
            raise found
        bus = FakeSessionBus(found, clock=self.clock)
        if bus.owner == "the caller's":
            bus.owner = uid
        self.opened.append(bus)
        return bus

    def all_closed(self) -> bool:
        return all(bus.closed for bus in self.opened)
