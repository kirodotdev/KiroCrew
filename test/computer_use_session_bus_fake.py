"""An in-memory session bus for the live stream's lock probe, on the ``DBusConnection`` surface.

:class:`FakeSessionBus` answers the daemon's ``NameHasOwner`` and each screen saver's
``GetActive`` the way a session bus with those owners does. A saver's answer is a bool
(``GetActive``'s reply), an error name (an ERROR reply), :data:`HANG` (no reply: the
clock runs to the call's bound and the call times out) or a raw ``(signature, body)``
for a reply of another shape. Every call's arguments and every reply go through
:mod:`kiro_crew.dbus_wire` with their real signatures, and every call is recorded.

:class:`FakeSessionBuses` is the ``connect`` seam: one fresh connection per connect,
from the answers set for that address, or the error set for it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kiro_crew import dbus_wire
from kiro_crew.computer_use import linux_screen_lock as lock
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    BUS_PATH,
    DBusConnectionLost,
    DBusError,
    DBusRemoteError,
    DBusTimeout,
)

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

#: An answer that is no reply at all.
HANG = object()

_WHERE = {name: (path, iface) for name, path, iface in lock.SCREEN_SAVERS}


class FakeSessionBus:
    """One connection to a session bus whose screen savers answer from *savers*."""

    unique_name = ":1.7"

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
        if (path, interface) != _WHERE.get(destination) or member != "GetActive":
            return UNKNOWN_METHOD
        answer = self.savers[destination]
        if isinstance(answer, bool):
            return ("b", (answer,))
        return answer

    def asked(self, member: str) -> list[str]:
        """The destination, or for ``NameHasOwner`` the name, of each *member* call."""
        return [c[4][0] if member == "NameHasOwner" else c[0] for c in self.calls if c[3] == member]


class FakeSessionBuses:
    """The ``connect`` seam: an address's answers, or the error its connect raises."""

    def __init__(self, buses: Mapping[str, Any] | None = None, *, clock: Any = None) -> None:
        #: Address to a mapping of saver answers, or to a :class:`DBusError` to raise.
        self.buses: dict[str, Any] = dict(buses or {})
        self.clock = clock
        #: ``(address, deadline)`` of every connect, in order.
        self.connects: list[tuple[str, float]] = []
        #: Every connection handed out, in order.
        self.opened: list[FakeSessionBus] = []

    def __call__(self, address: str, *, uid: Any, deadline: float, clock: Any) -> FakeSessionBus:
        self.connects.append((address, deadline))
        found = self.buses.get(address, DBusError("nothing listens", name="local.NoBus"))
        if isinstance(found, BaseException):
            raise found
        bus = FakeSessionBus(found, clock=self.clock)
        self.opened.append(bus)
        return bus

    def all_closed(self) -> bool:
        return all(bus.closed for bus in self.opened)
