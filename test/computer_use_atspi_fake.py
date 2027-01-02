"""An in-memory AT-SPI bus for tests, on the ``DBusConnection`` surface.

:class:`FakeAtspiBus` answers ``call``, ``call_many`` and ``get_property`` from
:class:`FakeApp` trees of :class:`FakeAccessible` objects, the way an a11y bus with
a registry and toolkit bridges does. It also answers the session-bus calls
(``NameHasOwner``, ``ListActivatableNames``, ``org.a11y.Bus.GetAddress`` and the
``org.a11y.Status.IsEnabled`` read), so one class can play either bus.

Fidelity: every call's arguments are marshalled with the call's signature, and every
reply is marshalled and unmarshalled with its real signature through
:mod:`kiro_crew.dbus_wire`, so the shapes the code sees are the shapes a real reply
has. ``get_property`` refuses a reply that is not one variant, as the real one does.
``Selection.SelectChild`` answers True also when the app keeps what it had open
(``lets_go``), as a GTK notebook does.
Text marks follow GTK's bridge: ``SetCaretOffset`` drops the selection,
``SetSelection`` only changes one that exists, and an entry with ``select_on_focus``
selects all its text on every ``GrabFocus``. :meth:`FakeAccessible.key` is what a
focused GTK entry does with a typed key, for tests that hand it the XTest keys.
``Collection.GetMatches`` is answered for every object of a toolkit that uses the ATK
bridge, and by none of the :data:`OWN_BRIDGES`.

Faults: a hung bus, object or member answers nothing. A hung call inside
``call_many`` makes the whole batch wait for its bound, so the injected clock is
advanced to that bound, as a real wait would. A slow bus (``slow_buses``) answers,
but each ``call_many`` that names it advances the clock by its delay first, and a
batch whose delay runs past its bound gets only timeouts. ``drop_after`` closes the
connection once that many calls were sent. Every call is recorded in :attr:`FakeAtspiBus.calls`,
so a test can prove what was sent and that nothing was sent twice.

Banned calls fail the test at once and are recorded in
:attr:`FakeAtspiBus.violations`: ``Properties.GetAll`` (it crashes Qt5's bridge),
``Action.GetActions`` (at-spi2-atk 2.22 aborts the application building its reply),
a ``GetMatches`` that compares roles with ALL (bridges up to 2.38 compare another number),
any ``Properties.Set`` of ``org.a11y.Status``, a call that names no interface (the
real client refuses one unsent), and a ``call_many`` with more calls in flight than
``atspi_tree.PIPELINE_CHUNK``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from kiro_crew import dbus_wire, platform_compat
from kiro_crew.computer_use import atspi_bus as ab
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    PROPERTIES_INTERFACE,
    Call,
    DBusConnectionLost,
    DBusError,
    DBusRemoteError,
    DBusTimeout,
)

UNKNOWN_OBJECT = "org.freedesktop.DBus.Error.UnknownObject"
UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"
SERVICE_UNKNOWN = "org.freedesktop.DBus.Error.ServiceUnknown"
NAME_HAS_NO_OWNER = "org.freedesktop.DBus.Error.NameHasNoOwner"
FAILED = "org.freedesktop.DBus.Error.Failed"

ACC = at.IFACE_ACCESSIBLE
COMP = at.IFACE_COMPONENT
SELECTION = "org.a11y.atspi.Selection"
ACTION = at.IFACE_ACTION
TEXT = at.IFACE_TEXT
EDIT = at.IFACE_EDITABLE_TEXT
VALUE = at.IFACE_VALUE
COLLECTION = "org.a11y.atspi.Collection"

#: The states a plain, visible, enabled widget reports.
SHOWN: frozenset[int] = frozenset(
    {at.STATE_ENABLED, at.STATE_SENSITIVE, at.STATE_SHOWING, at.STATE_VISIBLE}
)

#: An override value that makes one member of one object answer nothing.
HANG = object()

GTK3 = ("GTK", "3.24.43")
GTK4 = ("GTK", "4.16.3")
QT5 = ("Qt", "5.15.13")
#: Toolkits with a bridge of their own, which has no ``Collection``.
OWN_BRIDGES = (GTK4, QT5)
#: ``AtspiCollectionMatchType``: any one of what is asked for will do.
MATCH_ANY = 2


@dataclass
class FakeAccessible:
    """One accessible object. ``children`` are paths in the same app, or ``(bus, path)``."""

    role: int = at.ROLE_PANEL
    name: str = ""
    states: set[int] = field(default_factory=lambda: set(SHOWN))
    interfaces: list[str] = field(default_factory=lambda: [ACC, COMP])
    children: list[Any] = field(default_factory=list)
    #: Overrides ``len(children)`` for ``ChildCount``, as a lazily built table does.
    child_count: int | None = None
    extents: tuple[int, int, int, int] = (0, 0, 10, 10)
    #: ``(name, description, keybinding)`` per action, in DoAction order.
    actions: list[tuple[str, str, str]] = field(default_factory=list)
    #: ``GetName(i)`` answers, where they differ from the action's own name.
    action_names: dict[int, str] = field(default_factory=dict)
    action_result: bool = True
    role_name: str = ""
    text: str = ""
    caret: int = -1
    selection: tuple[int, int] | None = None
    edit_result: bool = True
    #: What reaches the text on InsertText and SetTextContents, when it is not the whole string.
    insert_takes: Callable[[str], str] | None = None
    #: An editable box of a page, as Firefox has it: its text ends in a line break of its own
    #: once it is empty and behind a last one, which is no part of what was typed.
    page_box: bool = False
    #: A field of a page that selects all its text after each edit, so that what is typed next
    #: takes the place of it.
    select_on_edit: bool = False
    #: Seconds until the tree shows each write to the text, its marks or the value, in the order
    #: of the writes, as in the page of a browser. A write without an entry shows at once.
    shows_after: list[float] = field(default_factory=list)
    #: ``(until, as it was)``: what the tree shows in place of each of those writes.
    unshown: list[tuple[float, FakeAccessible]] = field(default_factory=list)
    value: float = 0.0
    minimum: float = 0.0
    maximum: float = 100.0
    #: Whether a CurrentValue write sticks.
    value_writable: bool = True
    #: The child a tab list has open, by number, and whether the app lets that change.
    chosen: int | None = None
    lets_go: bool = True
    grab_result: bool = True
    #: Whether GrabFocus sets the FOCUSED state.
    takes_focus: bool = True
    #: GTK's ``gtk-entry-select-on-focus`` (on by default in GTK), and what some pages do:
    #: GrabFocus on an editable field selects all its text and puts the caret at the end,
    #: in GTK even when the entry already has focus or never shows FOCUSED.
    select_on_focus: bool = False
    #: Answers for one member (or ``Get:<property>``), overriding the tree: an error
    #: name, a :class:`DBusError` the call raises, :data:`HANG`, or a
    #: ``(signature, body)`` reply.
    overrides: dict[str, Any] = field(default_factory=dict)

    def key(self, glyph: str) -> None:
        """What a focused GTK entry does with one typed glyph, ``"\\b"`` being BackSpace.

        A selection is replaced (BackSpace deletes it); without one the glyph goes in
        at the caret, or BackSpace deletes the character before it.
        """
        caret = len(self.text) if self.caret < 0 else self.caret
        start, end = self.selection or (caret, caret)
        if start == end and glyph == "\b":
            start = max(0, start - 1)
        typed = "" if glyph == "\b" else glyph
        self.text = self.text[:start] + typed + self.text[end:]
        self.caret = start + len(typed)
        self.selection = None


@dataclass
class FakeApp:
    """One application connection on the a11y bus. ``objects`` must hold its root."""

    bus: str
    pid: int
    objects: dict[str, FakeAccessible]
    toolkit: tuple[str, str] | None = GTK3


def make_app(
    bus: str,
    pid: int,
    frames: Sequence[str],
    objects: dict[str, FakeAccessible],
    *,
    toolkit: tuple[str, str] | None = GTK3,
) -> FakeApp:
    """An app whose root lists ``frames``, in order, as its children."""
    everything = dict(objects)
    everything.setdefault(
        at.ROOT_PATH,
        FakeAccessible(role=at.ROLE_APPLICATION, name="app", children=list(frames)),
    )
    return FakeApp(bus=bus, pid=pid, objects=everything, toolkit=toolkit)


def state_words(states: set[int]) -> list[int]:
    """``AtspiStateSet`` as the two ``u`` words of a ``GetState`` reply."""
    words = [0, 0]
    for bit in states:
        words[bit // 32] |= 1 << (bit % 32)
    return words


#: The interface each answered method belongs to.
_MEMBERS: dict[str, str] = {
    **dict.fromkeys(
        ("GetRole", "GetRoleName", "GetState", "GetInterfaces", "GetChildren", "GetChildAtIndex"),
        ACC,
    ),
    "GetIndexInParent": ACC,
    **dict.fromkeys(("SelectChild", "IsChildSelected"), SELECTION),
    **dict.fromkeys(("GetExtents", "GrabFocus"), COMP),
    **dict.fromkeys(("GetName", "DoAction"), ACTION),
    **dict.fromkeys(
        ("GetText", "GetNSelections", "GetSelection", "SetSelection", "SetCaretOffset"), TEXT
    ),
    **dict.fromkeys(("SetTextContents", "InsertText", "DeleteText"), EDIT),
}


class BannedCall(AssertionError):
    """A call the client must never send."""


class FakeAtspiBus:
    """Answers AT-SPI calls from :class:`FakeApp` trees. Single-threaded, like the client."""

    unique_name = ":1.99"

    def __init__(
        self,
        apps: Sequence[FakeApp] = (),
        *,
        clock: Any = None,
        a11y_owned: bool = True,
        a11y_activatable: bool = False,
        a11y_address: str | None = "unix:path=/run/user/1000/at-spi/bus,guid=0123",
        is_enabled: bool | None = True,
        registry_extra: Sequence[tuple[str, str]] = (),
        peer: tuple[int, int] | None | Literal["self"] = "self",
    ) -> None:
        self.apps = {app.bus: app for app in apps}
        #: The bus listener's credentials as ``SO_PEERCRED`` gives them
        #: (:meth:`listener_credentials`): ``"self"`` is this process's pid and uid.
        self.peer = peer
        self.clock = clock
        self.a11y_owned = a11y_owned
        self.a11y_activatable = a11y_activatable
        self.a11y_address = a11y_address
        self.is_enabled = is_enabled
        self.registry_extra = list(registry_extra)
        self.registry_override: Any = None
        self.hang_buses: set[str] = set()
        self.hang_paths: set[tuple[str, str]] = set()
        self.hang_members: set[str] = set()
        #: Seconds one ``call_many`` naming the bus takes to be answered.
        self.slow_buses: dict[str, float] = {}
        self.drop_after: int | None = None
        #: Runs with each call before it is answered: what the window does meanwhile.
        self.on_call: Callable[[Call], None] = lambda _call: None
        #: ``(destination, path, interface, member, args)`` of every call, in order.
        self.calls: list[tuple[str, str, str, str, tuple[Any, ...]]] = []
        #: The size of every ``call_many``.
        self.batches: list[int] = []
        #: Every banned call that was attempted.
        self.violations: list[str] = []
        self._closed = False

    def listener_credentials(self) -> tuple[int, int] | None:
        """``(pid, uid)`` of the process that listens on this bus, or none."""
        if self.peer == "self":
            return os.getpid(), platform_compat.effective_uid() or 0
        return self.peer

    # -- the DBusConnection surface ------------------------------------------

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
        args: Sequence[Any] = (),
        *,
        deadline: float,
    ) -> tuple[Any, ...]:
        result = self._one(Call(destination, path, interface, member, signature, tuple(args)))
        if result is HANG:
            self._wait_until(deadline)
            raise DBusTimeout("the D-Bus call was not answered in time")
        if isinstance(result, DBusError):
            raise result
        return result

    def call_many(self, calls: Sequence[Call], *, deadline: float) -> list[Any]:
        if len(calls) > at.PIPELINE_CHUNK:
            self._ban(f"{len(calls)} calls in flight, over {at.PIPELINE_CHUNK}")
        self.batches.append(len(calls))
        results = [self._one(call) for call in calls]
        if any(result is HANG for result in results):
            self._wait_until(deadline)
        delay = max((self.slow_buses.get(call.destination, 0.0) for call in calls), default=0.0)
        if delay and self.clock is not None:
            if self.clock.monotonic() + delay > deadline:
                self._wait_until(deadline)
                results = [HANG for _ in results]
            else:
                self.clock.advance(delay)
        return [
            DBusTimeout("the D-Bus call was not answered in time") if r is HANG else r
            for r in results
        ]

    def get_property(
        self, destination: str, path: str, interface: str, name: str, *, deadline: float
    ) -> Any:
        body = self.call(
            destination,
            path,
            PROPERTIES_INTERFACE,
            "Get",
            "ss",
            (interface, name),
            deadline=deadline,
        )
        if len(body) != 1 or not isinstance(body[0], dbus_wire.Variant):
            raise DBusError("not one variant", name="local.UnexpectedReply")
        return body[0].value

    # -- what tests read -------------------------------------------------------

    def members(self, member: str | None = None) -> list[tuple[str, str, str, str, tuple]]:
        return [c for c in self.calls if member is None or c[3] == member]

    def calls_to(self, path: str, bus: str | None = None) -> list[str]:
        """The members called on one object, in order; a ``Get`` is ``Get:<property>``."""
        out = []
        for dest, p, _iface, member, args in self.calls:
            if p == path and (bus is None or dest == bus):
                out.append(f"Get:{args[1]}" if member == "Get" else member)
        return out

    def sent_twice(self) -> list[tuple[str, str, str, str, tuple]]:
        """Calls sent more than once with the same destination, member and arguments."""
        seen: set[tuple[str, str, str, str, tuple]] = set()
        twice = []
        for entry in self.calls:
            if entry in seen:
                twice.append(entry)
            seen.add(entry)
        return twice

    def node(self, bus: str, path: str) -> FakeAccessible:
        return self.apps[bus].objects[path]

    # -- internals -------------------------------------------------------------

    def _ban(self, what: str) -> None:
        self.violations.append(what)
        raise BannedCall(what)

    def _wait_until(self, deadline: float) -> None:
        if self.clock is not None:
            now = self.clock.monotonic()
            if deadline > now:
                self.clock.advance(deadline - now)

    def _one(self, call: Call) -> Any:
        if self._closed:
            raise DBusConnectionLost("the D-Bus connection is closed")
        dbus_wire.marshal_body(call.signature, call.args)
        if not call.interface:
            self._ban("a call without an interface was sent")
        if call.interface == PROPERTIES_INTERFACE and call.member == "GetAll":
            self._ban("Properties.GetAll was sent")
        if call.interface == ACTION and call.member == "GetActions":
            self._ban("Action.GetActions was sent")
        if (
            call.interface == PROPERTIES_INTERFACE
            and call.member == "Set"
            and call.args
            and call.args[0] == ab.ATSPI_STATUS_IFACE
        ):
            self._ban("org.a11y.Status was written")
        self.calls.append(
            (call.destination, call.path, call.interface, call.member, tuple(call.args))
        )
        self.on_call(call)
        if self.drop_after is not None and len(self.calls) > self.drop_after:
            self._closed = True
            raise DBusConnectionLost("the bus closed the D-Bus connection")
        if (
            call.destination in self.hang_buses
            or (call.destination, call.path) in self.hang_paths
            or call.member in self.hang_members
        ):
            return HANG
        answer = self._answer(call)
        if answer is HANG or isinstance(answer, DBusError):
            return answer
        signature, body = answer
        data = dbus_wire.marshal_body(signature, body)
        return dbus_wire.unmarshal_body(signature, data, little=True)

    def _answer(self, call: Call) -> Any:
        if call.destination == BUS_NAME:
            return self._daemon(call)
        if call.destination == ab.ATSPI_BUS_NAME:
            return self._a11y_bus(call)
        if call.destination == at.REGISTRY_NAME:
            if call.path == at.ROOT_PATH and call.member == "GetChildren":
                if self.registry_override is not None:
                    return self.registry_override
                roots = [(bus, at.ROOT_PATH) for bus in self.apps] + self.registry_extra
                return ("a(so)", (roots,))
            return DBusRemoteError(UNKNOWN_METHOD)
        app = self.apps.get(call.destination)
        if app is None:
            return DBusRemoteError(SERVICE_UNKNOWN)
        obj = app.objects.get(call.path)
        if obj is None:
            return DBusRemoteError(UNKNOWN_OBJECT)
        key = f"Get:{call.args[1]}" if call.member == "Get" else call.member
        if key in obj.overrides:
            override = obj.overrides[key]
            return DBusRemoteError(override) if isinstance(override, str) else override
        if call.interface == PROPERTIES_INTERFACE:
            return self._property(app, call.path, obj, call)
        if (call.interface, call.member) == (COLLECTION, "GetMatches"):
            return self._matches(app, obj, call.args)
        return self._method(app, obj, call)

    def _daemon(self, call: Call) -> Any:
        if call.interface != BUS_INTERFACE:
            return DBusRemoteError(UNKNOWN_METHOD)
        if call.member == "GetConnectionUnixProcessID":
            app = self.apps.get(call.args[0])
            if app is None:
                return DBusRemoteError(NAME_HAS_NO_OWNER)
            return ("u", (app.pid,))
        if call.member == "NameHasOwner":
            return ("b", (call.args[0] == ab.ATSPI_BUS_NAME and self.a11y_owned,))
        if call.member == "ListActivatableNames":
            names = [BUS_NAME] + ([ab.ATSPI_BUS_NAME] if self.a11y_activatable else [])
            return ("as", (names,))
        return DBusRemoteError(UNKNOWN_METHOD)

    def _a11y_bus(self, call: Call) -> Any:
        if not self.a11y_owned:
            return DBusRemoteError(SERVICE_UNKNOWN)
        if call.member == "GetAddress":
            if self.a11y_address is None:
                return DBusRemoteError(FAILED)
            return ("s", (self.a11y_address,))
        if call.interface == PROPERTIES_INTERFACE and call.member == "Get":
            if tuple(call.args) == (ab.ATSPI_STATUS_IFACE, "IsEnabled"):
                if self.is_enabled is None:
                    return DBusRemoteError(FAILED)
                return ("v", (dbus_wire.Variant("b", self.is_enabled),))
        return DBusRemoteError(UNKNOWN_METHOD)

    @staticmethod
    def _variant(signature: str, value: Any) -> tuple[str, tuple[Any, ...]]:
        return ("v", (dbus_wire.Variant(signature, value),))

    def _write(self, obj: FakeAccessible) -> None:
        """Keep what *obj* shows until its next write does, where that takes time."""
        if obj.shows_after:
            until = self.clock.monotonic() + obj.shows_after.pop(0)
            obj.unshown.append((until, replace(obj)))

    def _shown(self, obj: FakeAccessible) -> FakeAccessible:
        """*obj* as the tree has it by now."""
        now = self.clock.monotonic()
        return next((before for until, before in obj.unshown if now < until), obj)

    def _property(self, app: FakeApp, path: str, obj: FakeAccessible, call: Call) -> Any:
        if call.member == "Set":
            interface, name, variant = call.args
            if (interface, name) == (VALUE, "CurrentValue") and VALUE in obj.interfaces:
                if obj.value_writable:
                    self._write(obj)
                    obj.value = min(obj.maximum, max(obj.minimum, float(variant.value)))
                return ("", ())
            return DBusRemoteError(FAILED)
        if call.member != "Get":
            return DBusRemoteError(UNKNOWN_METHOD)
        interface, name = call.args
        if interface == at.IFACE_APPLICATION:
            if path != at.ROOT_PATH or app.toolkit is None:
                return DBusRemoteError(UNKNOWN_METHOD)
            return self._variant("s", app.toolkit[0] if name == "ToolkitName" else app.toolkit[1])
        if interface not in obj.interfaces:
            return DBusRemoteError(UNKNOWN_METHOD)
        if (interface, name) == (ACC, "Name"):
            return self._variant("s", obj.name)
        if (interface, name) == (ACC, "ChildCount"):
            count = obj.child_count if obj.child_count is not None else len(obj.children)
            return self._variant("i", count)
        if (interface, name) == (ACC, "Parent"):
            above = [at_path for at_path, other in app.objects.items() if path in other.children]
            return self._variant("(so)", (app.bus, above[0] if above else at.NULL_PATH))
        if (interface, name) == (ACTION, "NActions"):
            return self._variant("i", len(obj.actions))
        if (interface, name) == (TEXT, "CharacterCount"):
            return self._variant("i", len(self._shown(obj).text))
        if (interface, name) == (TEXT, "CaretOffset"):
            return self._variant("i", self._shown(obj).caret)
        values = {
            "CurrentValue": self._shown(obj).value,
            "MinimumValue": obj.minimum,
            "MaximumValue": obj.maximum,
        }
        if interface == VALUE and name in values:
            return self._variant("d", float(values[name]))
        return DBusRemoteError(UNKNOWN_METHOD)

    @staticmethod
    def _child_ref(app: FakeApp, child: Any) -> tuple[str, str]:
        if isinstance(child, tuple):
            return (child[0], child[1])
        return (app.bus, child)

    def _method(self, app: FakeApp, obj: FakeAccessible, call: Call) -> Any:
        if call.interface not in obj.interfaces or _MEMBERS.get(call.member) != call.interface:
            return DBusRemoteError(UNKNOWN_METHOD)
        return getattr(self, "_m_" + call.member)(app, obj, call.args)

    def _matches(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        """The objects below *obj* in all the states and any of the roles asked for.

        As in the bridge, a question that names no role is for every one of them.
        """
        if app.toolkit in OWN_BRIDGES:
            return DBusRemoteError(UNKNOWN_METHOD)
        (states, _, _, _, roles, roles_by, *_rest), _sort, most, deeper = args
        if roles_by != MATCH_ANY:
            self._ban("GetMatches compared roles with ALL")
        wanted = sum((word & 0xFFFFFFFF) << 32 * place for place, word in enumerate(roles))
        found, waiting = [], list(reversed(obj.children))
        while waiting:
            path = waiting.pop()
            below = app.objects.get(path)
            if below is None:
                continue
            own = state_words(below.states)
            in_state = all(word & own[place] == word for place, word in enumerate(states))
            if in_state and (not wanted or wanted >> below.role & 1):
                found.append((app.bus, path))
            waiting.extend(reversed(below.children) if deeper else ())
        return ("a(so)", (found[: most or None],))

    # Accessible
    def _m_GetRole(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("u", (obj.role,))

    def _m_GetRoleName(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("s", (obj.role_name or at.ROLE_NAMES.get(obj.role, "unknown"),))

    def _m_GetState(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("au", (state_words(obj.states),))

    def _m_GetInterfaces(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("as", (list(obj.interfaces),))

    def _m_GetChildren(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("a(so)", ([self._child_ref(app, c) for c in obj.children],))

    def _m_GetChildAtIndex(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        (position,) = args
        if 0 <= position < len(obj.children):
            return ("(so)", (self._child_ref(app, obj.children[position]),))
        return ("(so)", ((app.bus, at.NULL_PATH),))

    def _m_GetIndexInParent(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        own = next(path for path, other in app.objects.items() if other is obj)
        lists = [other.children for other in app.objects.values() if own in other.children]
        return ("i", (lists[0].index(own) if lists else -1,))

    # Selection
    def _m_SelectChild(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        if obj.lets_go:
            (obj.chosen,) = args
        return ("b", (True,))

    def _m_IsChildSelected(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("b", (args == (obj.chosen,),))

    # Component
    def _m_GetExtents(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("(iiii)", (obj.extents,))

    def _m_GrabFocus(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        if obj.grab_result and obj.takes_focus:
            for other in app.objects.values():
                other.states.discard(at.STATE_FOCUSED)
            obj.states.add(at.STATE_FOCUSED)
        if obj.grab_result and obj.select_on_focus and at.STATE_EDITABLE in obj.states:
            # gtk_editable_select_region(0, -1), the caret at the end. GTK selects in
            # gtk_widget_grab_focus, whether or not the window holds focus, so it does
            # here when FOCUSED never shows too.
            obj.caret = len(obj.text)
            obj.selection = (0, len(obj.text)) if obj.text else None
        return ("b", (obj.grab_result,))

    # Action
    def _m_GetName(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        (position,) = args
        own = obj.actions[position][0] if 0 <= position < len(obj.actions) else ""
        return ("s", (obj.action_names.get(position, own),))

    def _m_DoAction(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("b", (obj.action_result,))

    # Text
    def _m_GetText(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        start, end = args
        text = self._shown(obj).text
        return ("s", (text[start : len(text) if end < 0 else end],))

    def _m_GetNSelections(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("i", (0 if self._shown(obj).selection is None else 1,))

    def _m_GetSelection(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        return ("ii", self._shown(obj).selection or (0, 0))

    def _m_SetSelection(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        # GTK's bridge: only an existing selection is set, and the caret goes to the
        # second offset, as gtk_editable_select_region puts it.
        number, start, end = args
        if number != 0 or obj.selection is None:
            return ("b", (False,))
        self._write(obj)
        obj.caret = end
        obj.selection = (min(start, end), max(start, end)) if start != end else None
        return ("b", (True,))

    def _m_SetCaretOffset(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        # gtk_editable_set_position: the caret moves and the selection is dropped.
        (offset,) = args
        self._write(obj)
        obj.caret = min(max(offset, 0), len(obj.text))
        obj.selection = None
        return ("b", (True,))

    # EditableText
    def _edit(self, obj: FakeAccessible, start: int, end: int, text: str) -> None:
        """Put *text* in the place of ``[start, end)``."""
        self._write(obj)
        held = obj.text.removesuffix("\n") if obj.page_box else obj.text
        obj.text = held[:start] + text + held[end:]
        if obj.page_box and (not obj.text or obj.text.endswith("\n")):
            obj.text += "\n"
        if obj.select_on_edit:
            obj.caret, obj.selection = len(obj.text), (0, len(obj.text)) if obj.text else None

    def _m_SetTextContents(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        if obj.edit_result:
            taken = obj.insert_takes(args[0]) if obj.insert_takes else args[0]
            self._edit(obj, 0, len(obj.text), taken)
        return ("b", (obj.edit_result,))

    def _m_DeleteText(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        start, end = args
        if obj.edit_result:
            self._edit(obj, start, end, "")
            if not obj.select_on_edit:
                obj.selection = None
        return ("b", (obj.edit_result,))

    def _m_InsertText(self, app: FakeApp, obj: FakeAccessible, args: tuple) -> Any:
        position, text, _length = args
        if obj.edit_result:
            taken = obj.insert_takes(text) if obj.insert_takes else text
            self._edit(obj, position, position, taken)
        return ("b", (obj.edit_result,))
