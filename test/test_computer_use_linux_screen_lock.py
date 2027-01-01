"""Whether a Linux desktop's screen is locked (``computer_use/linux_screen_lock.py``).

Every probe runs against :class:`FakeSessionBus`, which answers ``NameHasOwner``, each
screen saver's ``GetActive`` and the login manager through the real wire encoding, on one
manual clock. The rule under test fails closed: everyone who may know is asked, one of
them saying locked is enough, and an error or a bad reply holds the frame too.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from computer_use_dbus_fake import Reply, bus_pair
from computer_use_session_bus_fake import (
    ACCESS_DENIED,
    CINNAMON,
    FAILED,
    FREEDESKTOP,
    GNOME,
    HANG,
    LOGIN,
    MATE,
    SERVICE_UNKNOWN,
    UNKNOWN_METHOD,
    UNKNOWN_OBJECT,
    XFCE,
    XSCREENSAVER,
    FakeSessionBus,
    FakeSessionBuses,
)

from kiro_crew import dbus_client, dbus_wire, platform_compat
from kiro_crew.computer_use import linux_screen_lock as lock
from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    DBusAuthError,
    DBusConnectError,
    DBusError,
    DBusTimeout,
)
from kiro_crew.dbus_wire import Variant
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The manual clock starts at 0, so a bound's length is also its deadline.
START = 0.0
BUS = "unix:path=/tmp/kc-lock/bus"
SECOND_BUS = "unix:abstract=/tmp/kc-lock/second"
PER_USER_BUS = "unix:path=/run/user/1000/bus"
SYSTEM_BUS = "unix:path=/run/dbus/system_bus_socket"
ENV = {"DBUS_SESSION_BUS_ADDRESS": BUS}
ALL = [FREEDESKTOP, GNOME, MATE, CINNAMON, XFCE]
NOT_SUPPORTED = "org.freedesktop.DBus.Error.NotSupported"
UNKNOWN_PROPERTY = "org.freedesktop.DBus.Error.UnknownProperty"
#: What a user namespace shows for a uid it does not map.
UNMAPPED = 65534
#: A bus that is there, or may be, and could not be opened: ``EACCES`` and the like.
CLOSED = DBusConnectError("permission denied")


def _foreign(owner: int = 1001) -> DBusError:
    """A bus of *owner*'s, which did not let us in."""
    return dbus_client.DBusForeignBus("not ours", owner=owner)


@pytest.fixture(autouse=True)
def _hosts_uids(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(platform_compat, "_linux_overflow_uid", lambda: UNMAPPED)
    host = b"         0          0 4294967295\n"
    _floor_monkeypatch.setattr(platform_compat, "_read_uid_map", lambda _which: host)


def _locked(*args: Any, **kwargs: Any) -> bool:
    """Whether a probe holds the frame, for either reason."""
    return lock.lock_reason(*args, **kwargs) != ""


def _probe(
    savers: Any,
    *,
    env: Any = None,
    clock: ManualClock | None = None,
    buses: dict[str, Any] | None = None,
    **kwargs: Any,
) -> tuple[bool, Any]:
    """One probe of a desktop with *savers* on its bus, and *buses* at other addresses."""
    clock = clock or ManualClock(monotonic_start=START)
    buses = FakeSessionBuses({BUS: savers, **(buses or {})}, clock=clock)
    kwargs.setdefault("display", FakeDisplay(None))
    locked = _locked(
        ENV if env is None else env,
        uid=1000,
        deadline=FALLBACK_TIMEOUT_SECS,
        clock=clock.monotonic,
        connect=buses,
        **kwargs,
    )
    assert buses.all_closed(), "the probe left a session bus connection open"
    return locked, buses


def _bus(buses: Any) -> Any:
    (bus,) = buses.opened
    return bus


class TestTheAnswer:
    def test_a_locked_screen_saver_reads_as_locked(self) -> None:
        locked, buses = _probe({FREEDESKTOP: True})
        assert locked is True
        assert _bus(buses).asked("GetActive") == [FREEDESKTOP]

    def test_an_unlocked_screen_saver_reads_as_unlocked(self) -> None:
        locked, buses = _probe({FREEDESKTOP: False})
        assert locked is False
        assert _bus(buses).asked("NameHasOwner") == ALL

    def test_a_bus_where_no_screen_saver_has_an_owner_reads_as_unlocked(self) -> None:
        # The private desktop's own session bus has no service directories.
        locked, buses = _probe({})
        assert locked is False
        bus = _bus(buses)
        assert bus.asked("NameHasOwner") == [FREEDESKTOP, GNOME, MATE, CINNAMON, XFCE]
        assert bus.asked("GetActive") == []

    def test_a_screen_saver_that_does_not_answer_in_time_reads_as_locked(self) -> None:
        clock = ManualClock(monotonic_start=START)
        locked, buses = _probe({FREEDESKTOP: HANG}, clock=clock)
        assert locked is True
        # The wait ends at the deadline the probe was given, which every call carries.
        assert clock.monotonic() == pytest.approx(FALLBACK_TIMEOUT_SECS)
        assert _bus(buses).deadlines == [FALLBACK_TIMEOUT_SECS] * 2

    @pytest.mark.parametrize("error", [ACCESS_DENIED, FAILED, SERVICE_UNKNOWN, UNKNOWN_PROPERTY])
    def test_a_screen_saver_that_errs_reads_as_locked(self, error: str) -> None:
        locked, buses = _probe({FREEDESKTOP: error, GNOME: False})
        assert locked is True
        # An error is not an answer to step past.
        assert _bus(buses).asked("GetActive") == [FREEDESKTOP]

    @pytest.mark.parametrize("answer", [HANG, FAILED])
    def test_a_name_lookup_that_fails_reads_as_locked(self, answer: Any) -> None:
        locked, _buses = _probe({"NameHasOwner": answer})
        assert locked is True

    @pytest.mark.parametrize(
        "reply",
        [("u", (0,)), ("bb", (False, False)), ("s", ("false",)), ("v", (Variant("b", False),))],
        ids=["a-number", "two-bools", "a-string", "a-variant"],
    )
    def test_a_reply_that_is_not_one_bool_reads_as_locked(self, reply: Any) -> None:
        locked, _buses = _probe({FREEDESKTOP: reply})
        assert locked is True

    @pytest.mark.parametrize(
        "reply",
        [
            ("u", (0,)),
            ("u", (1,)),
            ("bb", (False, False)),
            ("s", ("false",)),
            ("v", (Variant("b", False),)),
            ("", ()),
        ],
        ids=["zero", "one", "two-bools", "a-string", "a-variant", "nothing"],
    )
    def test_a_name_lookup_reply_that_is_not_one_bool_reads_as_locked(self, reply: Any) -> None:
        # Every name answers so: no name reads as unowned, so the probe never reads
        # "not locked" from a bus it cannot understand.
        locked, buses = _probe({"NameHasOwner": reply})
        assert locked is True
        assert _bus(buses).asked("NameHasOwner") == [FREEDESKTOP]
        assert _bus(buses).asked("GetActive") == []


class TestTheNamesInTurn:
    def test_an_owner_without_get_active_gives_way_to_the_desktops_own_name(self) -> None:
        # GNOME owns the freedesktop name for idle inhibition alone.
        locked, buses = _probe({FREEDESKTOP: UNKNOWN_METHOD, GNOME: False})
        assert locked is False
        assert _bus(buses).asked("GetActive") == [FREEDESKTOP, GNOME]
        locked, _buses = _probe({FREEDESKTOP: UNKNOWN_METHOD, GNOME: True})
        assert locked is True

    def test_a_name_with_no_owner_gives_way_to_the_next(self) -> None:
        locked, buses = _probe({MATE: False})
        assert locked is False
        assert _bus(buses).asked("GetActive") == [MATE]
        locked, _buses = _probe({CINNAMON: True})
        assert locked is True

    @pytest.mark.parametrize("error", [UNKNOWN_METHOD, UNKNOWN_OBJECT])
    def test_an_owner_seen_with_no_name_answering_reads_as_locked(self, error: str) -> None:
        locked, buses = _probe({FREEDESKTOP: error})
        assert locked is True
        assert _bus(buses).asked("NameHasOwner") == [FREEDESKTOP, GNOME, MATE, CINNAMON, XFCE]

    @pytest.mark.parametrize("active", [True, False])
    def test_xfce4_screensaver_answers_on_its_own_name_alone(self, active: bool) -> None:
        # xfce4-screensaver 4.18.3 owns org.xfce.ScreenSaver and no other name.
        locked, buses = _probe({XFCE: active})
        assert locked is active
        bus = _bus(buses)
        assert bus.asked("NameHasOwner") == [FREEDESKTOP, GNOME, MATE, CINNAMON, XFCE]
        assert bus.asked("GetActive") == [XFCE]

    @pytest.mark.parametrize("locked_one", ALL)
    def test_every_owned_name_is_asked_and_any_lock_is_one(self, locked_one: str) -> None:
        locked, _buses = _probe({name: name == locked_one for name in ALL})
        assert locked is True
        locked, buses = _probe(dict.fromkeys(ALL, False))
        assert locked is False
        assert _bus(buses).asked("GetActive") == ALL

    @pytest.mark.parametrize("bad", [FAILED, HANG, ("u", (0,))])
    def test_a_bad_answer_after_a_good_one_reads_as_locked(self, bad: Any) -> None:
        locked, _buses = _probe({FREEDESKTOP: False, XFCE: bad})
        assert locked is True


class TestTheBus:
    @pytest.mark.parametrize("owner", [0, None])
    def test_a_bus_that_is_not_ours_does_not_stand_for_our_session_bus(
        self, owner: int | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Such as a session address that names the system bus, which lets everybody in.
        monkeypatch.setattr(FakeSessionBus, "owner", owner)
        assert _probe({GNOME: False})[0] is True

    @pytest.mark.parametrize("named", ["/run/dbus/system_bus_socket", "/var/run/dbus/bus"])
    def test_the_system_bus_named_as_a_session_bus_does_not_stand_for_one(
        self, named: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Also for root, whose own uid is behind both, and through a link.
        system = "/run/dbus/system_bus_socket"
        monkeypatch.setattr(
            lock.os.path, "realpath", lambda path: system if path == named else str(path)
        )
        address = f"unix:path={named}"
        env = {"DBUS_SESSION_BUS_ADDRESS": address}
        buses = {address: {}, SYSTEM_BUS: {LOGIN: [(1000, False)]}}
        assert _probe({}, env=env, buses=buses)[0] is True
        assert _probe({}, env=env, buses={**buses, PER_USER_BUS: {GNOME: False}})[0] is False

    def test_no_session_bus_reads_as_locked(self) -> None:
        clock = ManualClock(monotonic_start=START)
        buses = FakeSessionBuses({}, clock=clock)
        env = {"DBUS_SESSION_BUS_ADDRESS": BUS, "XDG_RUNTIME_DIR": "/run/kc"}
        locked = _locked(
            env,
            display=FakeDisplay(None),
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            connect=buses,
        )
        assert locked is True
        assert [a for a, _d in buses.connects] == [
            BUS,
            "unix:path=/run/kc/bus",
            "unix:path=/run/user/1000/bus",
        ]

    @pytest.mark.parametrize("savers", [{}, {FREEDESKTOP: False}])
    def test_every_bus_is_asked_and_any_lock_is_one(self, savers: Any) -> None:
        # The address the gateway holds is a bus the desktop's screen saver is not on.
        locked, buses = _probe(savers, buses={PER_USER_BUS: {GNOME: True}})
        assert locked is True
        assert len(buses.opened) == 2
        locked, buses = _probe(savers, buses={PER_USER_BUS: {GNOME: False}})
        assert locked is False

    def test_an_address_where_nothing_listens_is_passed_over(self) -> None:
        env = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/gone"}
        locked, buses = _probe({}, env=env, buses={PER_USER_BUS: {FREEDESKTOP: False}})
        assert locked is False
        assert len(buses.opened) == 1

    @pytest.mark.parametrize("first", [{}, {FREEDESKTOP: False}, "foreign", "gone"])
    def test_every_entry_of_one_address_is_asked(self, first: Any) -> None:
        # A ";" list should name one bus. One that names two still hides no lock, and
        # another user's or a dead first entry does not hide our own second one.
        entries: dict[str, Any] = {
            "foreign": {BUS: _foreign()},
            "gone": {},
        }
        env = {"DBUS_SESSION_BUS_ADDRESS": f"{BUS};{SECOND_BUS};"}
        for locked_here in (True, False):
            clock = ManualClock(monotonic_start=START)
            named = entries[first] if isinstance(first, str) else {BUS: first}
            buses = FakeSessionBuses({**named, SECOND_BUS: {GNOME: locked_here}}, clock=clock)
            for own_bus_only in (True, False):
                assert (
                    _locked(
                        env,
                        display=FakeDisplay(None),
                        uid=1000,
                        deadline=FALLBACK_TIMEOUT_SECS,
                        clock=clock.monotonic,
                        connect=buses,
                        own_bus_only=own_bus_only,
                    )
                    is locked_here
                )
            assert buses.all_closed()

    def test_an_entry_named_twice_is_asked_once(self) -> None:
        env = {"DBUS_SESSION_BUS_ADDRESS": f"{BUS};{PER_USER_BUS};{BUS},guid=0123"}
        locked, buses = _probe({}, env=env, buses={PER_USER_BUS: {GNOME: False}})
        assert locked is False
        assert [a for a, _d in buses.connects] == [BUS, PER_USER_BUS, SYSTEM_BUS]

    @pytest.mark.parametrize("failure", [DBusTimeout("busy"), CLOSED])
    def test_an_entry_of_ours_that_cannot_be_asked_reads_as_locked(
        self, failure: DBusError
    ) -> None:
        env = {"DBUS_SESSION_BUS_ADDRESS": f"{BUS};{SECOND_BUS}"}
        assert _probe({}, env=env, buses={SECOND_BUS: failure})[0] is True

    @pytest.mark.parametrize("variable", ["DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS"])
    @pytest.mark.parametrize(
        "entry",
        [
            "tcp:host=h,port=1",
            "unixexec:path=bus",
            "autolaunch:",
            "unix:runtime=yes",
            "unix:path=bus",
            "?",
        ],
    )
    def test_an_address_this_client_cannot_use_reads_as_locked(
        self, variable: str, entry: str
    ) -> None:
        # It names a bus, and nobody asked that bus.
        for address in (entry, f"{BUS};{entry}"):
            assert _probe({}, env={**ENV, variable: address})[0] is True

    def test_a_system_bus_address_with_no_entry_reads_as_locked(self) -> None:
        assert _probe({}, env={**ENV, "DBUS_SYSTEM_BUS_ADDRESS": ";"})[0] is True

    def test_a_refused_listener_reads_as_locked(self) -> None:
        refused = dbus_client.DBusPeerRefused("not used", reason="a sandbox")
        for address in (BUS, SYSTEM_BUS):
            buses = {address: refused, PER_USER_BUS: {GNOME: False}}
            assert _probe({}, buses=buses)[0] is True

    @pytest.mark.parametrize("failure", [DBusTimeout("busy"), DBusAuthError("refused")])
    def test_a_bus_that_is_there_and_cannot_be_asked_reads_as_locked(
        self, failure: Exception
    ) -> None:
        for buses in ({BUS: failure, PER_USER_BUS: {FREEDESKTOP: False}}, {PER_USER_BUS: failure}):
            locked, _buses = _probe({FREEDESKTOP: False}, buses=buses)
            assert locked is True

    @pytest.mark.parametrize("locked_here", [True, False])
    def test_another_users_bus_is_passed_over_once_one_of_ours_answers(
        self, locked_here: bool
    ) -> None:
        # Another user's session bus, or root's own one, which rejects who we are.
        for owner in (1001, 0):
            buses = {BUS: _foreign(owner), PER_USER_BUS: {GNOME: locked_here}}
            assert _probe({}, buses=buses)[0] is locked_here

    @pytest.mark.parametrize("taken", ["/run/user/1001/bus", "/run/user/0/bus"])
    def test_a_closed_bus_in_another_users_runtime_directory_is_theirs(self, taken: str) -> None:
        # What an address taken from their environment gives: the directory is private to
        # them, so the connect fails before the kernel can name an owner.
        env = {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={taken}"}
        buses = {f"unix:path={taken}": CLOSED, PER_USER_BUS: {GNOME: False}}
        assert _probe({}, env=env, buses=buses)[0] is False
        assert _probe({}, env=env, buses={**buses, PER_USER_BUS: {GNOME: True}})[0] is True

    @pytest.mark.parametrize("uid_map", [b"0 1000 1\n", b"0 1000 1\n1 524288 65536\n", None])
    def test_a_runtime_directory_names_nobody_where_uids_are_renumbered(
        self, uid_map: bytes | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # In a rootless container the host's own user can have any number.
        monkeypatch.setattr(platform_compat, "_read_uid_map", lambda _which: uid_map)
        taken = "unix:path=/run/user/1001/bus"
        buses = {taken: CLOSED, PER_USER_BUS: {GNOME: False}}
        assert _probe({}, env={"DBUS_SESSION_BUS_ADDRESS": taken}, buses=buses)[0] is True

    @pytest.mark.parametrize(
        "address",
        [
            BUS,
            "unix:path=/run/user/1001/../1000/bus",
            "unix:abstract=/run/user/1001/bus",
            "unix:path=/srv/run/user/1001/bus",
        ],
        ids=["elsewhere", "back-to-ours", "abstract", "deeper"],
    )
    def test_a_closed_session_bus_anywhere_else_reads_as_locked(self, address: str) -> None:
        env = {"DBUS_SESSION_BUS_ADDRESS": address}
        buses = {address: CLOSED, PER_USER_BUS: {GNOME: False}}
        named = dbus_client.escape_address_value(address.partition("=")[2])
        buses[f"{address.partition('=')[0]}={named}"] = CLOSED
        assert _probe({}, env=env, buses=buses)[0] is True

    @pytest.mark.parametrize("unmapped", [UNMAPPED, None])
    def test_an_owner_this_namespace_does_not_map_is_not_proven_another(
        self, unmapped: int | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "_linux_overflow_uid", lambda: unmapped)
        assert _probe({}, buses={BUS: _foreign(UNMAPPED), PER_USER_BUS: {GNOME: False}})[0] is True

    def test_with_only_another_users_bus_the_screen_reads_as_locked(self) -> None:
        # Nobody who knows this user's screen was asked. An open login manager is not an
        # answer: a locker that never sets its hint leaves it false.
        foreign = {BUS: _foreign()}
        assert _probe({}, buses=foreign)[0] is True
        assert _probe({}, buses={**foreign, SYSTEM_BUS: {LOGIN: [(1000, False)]}})[0] is True
        assert _probe({}, buses=foreign, display=_status(0))[0] is True

    def test_the_private_desktop_never_passes_over_its_own_bus(self) -> None:
        buses = {BUS: _foreign(), PER_USER_BUS: {GNOME: False}}
        assert _probe({}, buses=buses, own_bus_only=True)[0] is True

    def test_an_owner_with_no_answer_on_one_bus_is_not_answered_for_by_another(self) -> None:
        locked, _buses = _probe({FREEDESKTOP: UNKNOWN_METHOD}, buses={PER_USER_BUS: {GNOME: False}})
        assert locked is True

    @pytest.mark.parametrize(
        "failure",
        [DBusConnectError("nothing"), DBusAuthError("another user"), OSError("socket")],
    )
    def test_a_connect_that_fails_any_way_never_raises(self, failure: Exception) -> None:
        def connect(*_args: Any, **_kwargs: Any) -> Any:
            raise failure

        assert (
            _locked(
                ENV,
                display=FakeDisplay(None),
                uid=None,
                deadline=FALLBACK_TIMEOUT_SECS,
                connect=connect,
            )
            is True
        )

    def test_own_bus_only_never_asks_the_per_user_bus(self) -> None:
        # The private desktop's bus is gone; the per-user bus is the real desktop's.
        clock = ManualClock(monotonic_start=START)
        buses = FakeSessionBuses(
            {BUS: DBusTimeout("gone"), "unix:path=/run/user/1000/bus": {GNOME: False}},
            clock=clock,
        )
        env = {"DBUS_SESSION_BUS_ADDRESS": BUS, "XDG_RUNTIME_DIR": "/tmp/kc-lock"}
        locked = _locked(
            env,
            display=FakeDisplay(None),
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            connect=buses,
            own_bus_only=True,
        )
        assert locked is True
        assert [a for a, _d in buses.connects] == [BUS]
        assert buses.opened == []

    def test_own_bus_only_asks_the_bus_the_environment_names(self) -> None:
        clock = ManualClock(monotonic_start=START)
        buses = FakeSessionBuses({BUS: {}}, clock=clock)
        locked = _locked(
            ENV,
            display=FakeDisplay(None),
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            connect=buses,
            own_bus_only=True,
        )
        assert locked is False
        assert [a for a, _d in buses.connects] == [BUS]

    def test_own_bus_only_never_reads_the_hosts_system_bus_address(self) -> None:
        env = {**ENV, "DBUS_SYSTEM_BUS_ADDRESS": "tcp:host=h,port=1"}
        assert _probe({}, env=env, own_bus_only=True)[0] is False
        assert _probe({}, env=env)[0] is True

    def test_own_bus_only_with_no_bus_named_reads_as_locked(self) -> None:
        buses = FakeSessionBuses({"unix:path=/run/user/1000/bus": {}})
        locked = _locked(
            {},
            display=FakeDisplay(None),
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            connect=buses,
            own_bus_only=True,
        )
        assert locked is True
        assert buses.connects == []

    def test_no_address_at_all_reads_as_locked(self) -> None:
        buses = FakeSessionBuses({})
        assert (
            _locked(
                {},
                display=FakeDisplay(None),
                uid=None,
                deadline=FALLBACK_TIMEOUT_SECS,
                connect=buses,
            )
            is True
        )
        assert buses.connects == []


class FakeDisplay:
    """The root window's xscreensaver property, on the part of ``X11Connection`` read here."""

    #: Another screen's root: the one the stream reads, which never holds the property.
    root = 0x5CD
    setup = SimpleNamespace(screens=(SimpleNamespace(root=0x2AB), SimpleNamespace(root=root)))
    ATOM = 233

    def __init__(self, reply: xw.PropertyReply | Exception | None, *, known: bool = True) -> None:
        self.reply, self.known = reply, known
        #: The bound its requests were made under; ``None`` outside :meth:`until`.
        self.bound: float | None = None

    @contextmanager
    def until(self, deadline: float) -> Iterator[None]:
        self.bound = deadline
        yield
        self.bound = None

    def intern_atom(self, name: str) -> int:
        assert name == "_SCREENSAVER_STATUS"
        assert self.bound == FALLBACK_TIMEOUT_SECS, "asked outside the probe's own deadline"
        return self.ATOM if self.known else 0

    def get_property(self, window: int, prop: int, *, long_length: int) -> Any:
        assert (prop, long_length) == (self.ATOM, 1)
        assert self.bound == FALLBACK_TIMEOUT_SECS
        if window != self.setup.screens[0].root:
            return None
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _status(state: int) -> FakeDisplay:
    # xscreensaver 6.08 and 6.09 on a real X server: three INTEGER words, the state, the
    # time and one hack number. One word is read, so two are left behind it.
    reply = xw.PropertyReply(type=19, format=32, value=state.to_bytes(4, "little"), bytes_after=8)
    return FakeDisplay(reply)


#: What its bus helper owns on a real session bus; neither name answers ``GetActive``.
XSCREENSAVER_OWNS = {FREEDESKTOP: UNKNOWN_METHOD, XSCREENSAVER: UNKNOWN_METHOD}


class TestXscreensaver:
    @pytest.mark.parametrize("state", [245, 246], ids=["LOCK", "BLANK"])
    @pytest.mark.parametrize("savers", [{}, XSCREENSAVER_OWNS, {GNOME: False}])
    def test_its_property_says_locked_whatever_the_bus_says(self, state: int, savers: Any) -> None:
        locked, _buses = _probe(savers, display=_status(state))
        assert locked is True

    def test_its_property_answers_for_the_names_its_helper_owns(self) -> None:
        # Without the property, an owner nobody answers for reads as locked for ever.
        assert _probe(XSCREENSAVER_OWNS)[0] is True
        assert _probe(XSCREENSAVER_OWNS, display=_status(0))[0] is False

    def test_a_property_a_gone_xscreensaver_left_answers_for_nobody(self) -> None:
        locked, _buses = _probe({FREEDESKTOP: UNKNOWN_METHOD}, display=_status(0))
        assert locked is True

    def test_its_open_property_does_not_outweigh_another_lock(self) -> None:
        locked, _buses = _probe({**XSCREENSAVER_OWNS, MATE: True}, display=_status(0))
        assert locked is True

    def test_the_display_is_never_left_out(self) -> None:
        # A probe that cannot read the property cannot say that there is none.
        with pytest.raises(TypeError):
            _locked(ENV, uid=1000, deadline=0.0, connect=FakeSessionBuses({BUS: {}}))

    def test_a_display_without_it_says_nothing(self) -> None:
        assert _probe({}, display=FakeDisplay(None))[0] is False
        assert _probe({}, display=FakeDisplay(None, known=False))[0] is False
        assert _probe({GNOME: True}, display=FakeDisplay(None))[0] is True

    @pytest.mark.parametrize(
        "reply",
        [
            xw.PropertyReply(type=31, format=32, value=bytes(4), bytes_after=0),
            xw.PropertyReply(type=19, format=8, value=bytes(4), bytes_after=0),
            xw.PropertyReply(type=19, format=32, value=b"", bytes_after=0),
            RuntimeError("the X server went away"),
        ],
        ids=["another-type", "bytes", "empty", "error"],
    )
    def test_a_property_of_another_shape_reads_as_locked(self, reply: Any) -> None:
        assert _probe({}, display=FakeDisplay(reply))[0] is True


class TestTheLoginManager:
    """``LockedHint`` on the system bus: what xss-lock sets around i3lock or slock."""

    def _ask(self, login: Any, **kwargs: Any) -> tuple[bool, Any]:
        return _probe({}, buses={SYSTEM_BUS: {LOGIN: login}}, **kwargs)

    @pytest.mark.parametrize("hints", [[True], [False, True], [True, False]])
    def test_a_locked_session_of_this_user_reads_as_locked(self, hints: list[bool]) -> None:
        assert self._ask([(1000, hint) for hint in hints])[0] is True

    def test_a_session_with_no_lock_reads_as_unlocked(self) -> None:
        locked, buses = self._ask([(1000, False)])
        assert locked is False
        assert [a for a, _d in buses.connects] == [BUS, PER_USER_BUS, SYSTEM_BUS]

    def test_another_users_locked_session_says_nothing(self) -> None:
        assert self._ask([(1001, True), (1000, False)])[0] is False
        assert self._ask([])[0] is False

    def test_a_false_hint_does_not_outweigh_a_screen_saver(self) -> None:
        login = {SYSTEM_BUS: {LOGIN: [(1000, False)]}}
        assert _probe({FREEDESKTOP: True}, buses=login)[0] is True
        assert _probe({FREEDESKTOP: UNKNOWN_METHOD}, buses=login)[0] is True

    @pytest.mark.parametrize("error", [UNKNOWN_OBJECT, UNKNOWN_PROPERTY])
    def test_a_session_that_is_gone_or_has_no_hint_says_nothing(self, error: str) -> None:
        assert self._ask([(1000, error), (1000, False)])[0] is False
        assert self._ask([(1000, error), (1000, True)])[0] is True

    @pytest.mark.parametrize(
        "bad",
        [
            FAILED,
            HANG,
            UNKNOWN_METHOD,
            NOT_SUPPORTED,
            SERVICE_UNKNOWN,
            ("v", (Variant("s", "no"),)),
            ("b", (False,)),
        ],
    )
    def test_a_hint_that_cannot_be_read_reads_as_locked(self, bad: Any) -> None:
        assert self._ask([(1000, bad)])[0] is True

    def test_a_session_that_ended_while_locked_says_nothing(self) -> None:
        # systemd 255: a login that left a program running stays listed as "closing", and
        # keeps the hint it had.
        assert self._ask([(1000, True, "closing"), (1000, False, "active")])[0] is False
        assert self._ask([(1000, True, "closing"), (1000, True, "active")])[0] is True

    @pytest.mark.parametrize(
        "state", ["active", "online", FAILED, UNKNOWN_PROPERTY, HANG, ("v", (Variant("s", "?"),))]
    )
    def test_a_locked_session_in_any_other_state_reads_as_locked(self, state: Any) -> None:
        assert self._ask([(1000, True, state)])[0] is True

    @pytest.mark.parametrize(
        "bad",
        [
            FAILED,
            HANG,
            ("s", ("none",)),
            ("s", ("",)),
            ("", ()),
            ("a(sssso)", ([("1", "1000", "me", "", "/org/s1")],)),
        ],
    )
    def test_a_list_that_cannot_be_read_reads_as_locked(self, bad: Any) -> None:
        assert self._ask(bad)[0] is True

    def test_a_host_with_no_login_manager_says_nothing(self) -> None:
        assert _probe({}, buses={SYSTEM_BUS: {}})[0] is False

    @pytest.mark.parametrize("failure", [DBusTimeout("busy"), CLOSED])
    def test_a_system_bus_that_cannot_be_asked_reads_as_locked(self, failure: DBusError) -> None:
        assert _probe({FREEDESKTOP: False}, buses={SYSTEM_BUS: failure})[0] is True

    @pytest.mark.parametrize("owner", [0, 1001, UNMAPPED], ids=["root", "another", "unmapped"])
    def test_a_system_bus_that_does_not_let_us_in_reads_as_locked(self, owner: int) -> None:
        # The login manager speaks for every user, so whose the bus is proves nothing.
        assert _probe({FREEDESKTOP: False}, buses={SYSTEM_BUS: _foreign(owner)})[0] is True

    def test_a_host_with_no_system_bus_says_nothing(self) -> None:
        # The fake answers an address it does not know as one where nothing listens.
        locked, buses = _probe({FREEDESKTOP: False})
        assert locked is False
        assert [a for a, _d in buses.connects] == [BUS, PER_USER_BUS, SYSTEM_BUS]

    def test_every_entry_of_the_system_bus_address_is_asked(self) -> None:
        first, second = "unix:path=/tmp/kc-lock/one", "unix:path=/tmp/kc-lock/two"
        env = {**ENV, "DBUS_SYSTEM_BUS_ADDRESS": f"{first};{second}"}
        for one in ({}, {LOGIN: [(1000, False)]}):
            for hint in (True, False):
                buses = {first: one, second: {LOGIN: [(1000, hint)]}}
                assert _probe({}, env=env, buses=buses)[0] is hint

    def test_the_environment_can_name_the_system_bus(self) -> None:
        there = "unix:path=/tmp/kc-lock/system"
        env = {**ENV, "DBUS_SYSTEM_BUS_ADDRESS": there}
        assert _probe({}, env=env, buses={there: {LOGIN: [(1000, True)]}})[0] is True

    def test_own_bus_only_never_asks_it(self) -> None:
        locked, buses = self._ask([(1000, True)], own_bus_only=True)
        assert locked is False
        assert [a for a, _d in buses.connects] == [BUS]


class TestTheReason:
    """A lock somebody reports, and one that nobody could be asked about, both hold the
    frame; only the first may be called a lock."""

    def _reason(self, savers: Any, *, env: Any = ENV, **kwargs: Any) -> str:
        clock = ManualClock(monotonic_start=START)
        kwargs.setdefault("display", FakeDisplay(None))
        return lock.lock_reason(
            env,
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            connect=FakeSessionBuses({} if savers is None else {BUS: savers}, clock=clock),
            **kwargs,
        )

    def test_a_reported_lock_is_a_locked_screen(self) -> None:
        assert self._reason({GNOME: True}) == ls.REASON_SCREEN_LOCKED
        assert self._reason({}, display=_status(1)) == ls.REASON_SCREEN_LOCKED
        assert self._reason({GNOME: False}) == ""

    @pytest.mark.parametrize(
        "savers",
        [None, {GNOME: HANG}, {GNOME: ACCESS_DENIED}, {GNOME: UNKNOWN_METHOD}],
        ids=["no bus", "no answer", "refused", "no lock question"],
    )
    def test_a_lock_nobody_could_tell_is_unreadable(self, savers: Any) -> None:
        assert self._reason(savers) == ls.REASON_LOCK_UNREADABLE

    @pytest.mark.parametrize(
        ("hint", "reason"),
        [
            (True, ls.REASON_SCREEN_LOCKED),
            (("v", (Variant("s", "no"),)), ls.REASON_LOCK_UNREADABLE),
        ],
    )
    def test_a_login_hint_that_is_no_bool_is_unreadable(self, hint: Any, reason: str) -> None:
        clock = ManualClock(monotonic_start=START)
        buses = {BUS: {}, SYSTEM_BUS: {LOGIN: [(1000, hint)]}}
        said = lock.lock_reason(
            ENV,
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            connect=FakeSessionBuses(buses, clock=clock),
            display=FakeDisplay(None),
        )
        assert said == reason


class TestOneAnswerATick:
    def _reads(self, *answers: str) -> tuple[lock.LiveLockReads, ManualClock, Any, list[float]]:
        clock = ManualClock(monotonic_start=START)
        left, probes = iter(answers), []

        def probe() -> str:
            probes.append(clock.monotonic())
            return next(left)

        return lock.LiveLockReads(clock.monotonic), clock, probe, probes

    def test_an_answer_serves_one_tick_at_the_highest_rate(self) -> None:
        assert lock.LIVE_LOCK_REUSE_SECS == pytest.approx(1 / 5)
        reads, clock, probe, probes = self._reads("", ls.REASON_SCREEN_LOCKED)
        assert reads.reason(probe) == ""
        clock.advance(lock.LIVE_LOCK_REUSE_SECS * 0.9)
        assert reads.reason(probe) == ""
        assert probes == [START]
        clock.advance(lock.LIVE_LOCK_REUSE_SECS * 0.2)
        assert reads.reason(probe) == ls.REASON_SCREEN_LOCKED
        assert len(probes) == 2

    def test_a_fresh_read_never_serves_the_kept_answer_and_replaces_it(self) -> None:
        reads, _clock, probe, probes = self._reads("", ls.REASON_SCREEN_LOCKED)
        assert reads.reason(probe) == ""
        assert reads.reason(probe, fresh=True) == ls.REASON_SCREEN_LOCKED
        assert reads.reason(probe) == ls.REASON_SCREEN_LOCKED
        assert len(probes) == 2


def _only(conn: Any) -> Any:
    """A ``connect`` with *conn* at :data:`BUS` and nothing anywhere else."""

    def connect(address: str, **_kwargs: Any) -> Any:
        if address != BUS:
            raise dbus_client.DBusNoListener("nothing listens")
        conn.owner = 1000
        return conn

    return connect


class TestOnTheWire:
    """The probe through the real ``DBusConnection``, against a scripted bus socket."""

    def test_the_calls_are_the_ones_a_bus_and_a_screen_saver_answer(self) -> None:
        clock = ManualClock(monotonic_start=START)
        owned = {GNOME}

        def name_has_owner(msg: Any, _peer: Any) -> Reply:
            return Reply("b", (msg.body[0] in owned,))

        with bus_pair(clock=clock.monotonic, deadline=FALLBACK_TIMEOUT_SECS) as (peer, conn):
            peer.handle(BUS_INTERFACE, "NameHasOwner", name_has_owner)
            peer.answer("org.gnome.ScreenSaver", "GetActive", "b", False)
            locked = _locked(
                ENV,
                display=FakeDisplay(None),
                uid=1000,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                connect=_only(conn),
            )
            assert conn.closed
        assert locked is False
        asked = peer.calls("NameHasOwner")
        assert [m.body for m in asked] == [(name,) for name in ALL]
        assert all((m.destination, m.signature) == (BUS_NAME, "s") for m in asked)
        (active,) = peer.calls("GetActive")
        assert (active.destination, active.path, active.interface, active.signature) == (
            GNOME,
            "/org/gnome/ScreenSaver",
            "org.gnome.ScreenSaver",
            "",
        )
        # Asking never starts a screen saver.
        assert all(m.flags & dbus_wire.FLAG_NO_AUTO_START for m in peer.calls())

    @pytest.mark.parametrize("active", [True, False])
    def test_xfce4_screensaver_in_the_shape_it_answers_on_a_real_bus(self, active: bool) -> None:
        # The replies an xfce4-screensaver 4.18.3 session bus gave on a real X11 desktop:
        # (False,) to NameHasOwner for the four other names, (True,) for its own, and
        # one bool to GetActive on /org/xfce/ScreenSaver, interface org.xfce.ScreenSaver.
        clock = ManualClock(monotonic_start=START)

        def name_has_owner(msg: Any, _peer: Any) -> Reply:
            return Reply("b", (msg.body[0] == XFCE,))

        with bus_pair(clock=clock.monotonic, deadline=FALLBACK_TIMEOUT_SECS) as (peer, conn):
            peer.handle(BUS_INTERFACE, "NameHasOwner", name_has_owner)
            peer.answer(XFCE, "GetActive", "b", active)
            locked = _locked(
                ENV,
                display=FakeDisplay(None),
                uid=1000,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                connect=_only(conn),
            )
        assert locked is active
        asked = peer.calls("NameHasOwner")
        assert [m.body for m in asked] == [(FREEDESKTOP,), (GNOME,), (MATE,), (CINNAMON,), (XFCE,)]
        (get_active,) = peer.calls("GetActive")
        assert (get_active.destination, get_active.path, get_active.interface) == (
            XFCE,
            "/org/xfce/ScreenSaver",
            "org.xfce.ScreenSaver",
        )
        assert all(m.flags & dbus_wire.FLAG_NO_AUTO_START for m in peer.calls())
