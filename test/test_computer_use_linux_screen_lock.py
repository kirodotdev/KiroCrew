"""Whether a Linux desktop's screen is locked (``computer_use/linux_screen_lock.py``).

Every probe runs against :class:`FakeSessionBus`, which answers ``NameHasOwner`` and
each screen saver's ``GetActive`` through the real wire encoding, on one manual clock.
The rule under test fails closed: only a real ``false`` from a screen saver, or a bus
on which none has an owner, reads as not locked.
"""

from __future__ import annotations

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
    MATE,
    SERVICE_UNKNOWN,
    UNKNOWN_METHOD,
    UNKNOWN_OBJECT,
    XFCE,
    FakeSessionBuses,
)

from kiro_crew import dbus_wire
from kiro_crew.computer_use import linux_screen_lock as lock
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    DBusAuthError,
    DBusConnectError,
    DBusTimeout,
)
from kiro_crew.dbus_wire import Variant
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The manual clock starts at 0, so a bound's length is also its deadline.
START = 0.0
BUS = "unix:path=/tmp/kc-lock/bus"
ENV = {"DBUS_SESSION_BUS_ADDRESS": BUS}


def _probe(savers: Any, *, env: Any = None, clock: ManualClock | None = None) -> tuple[bool, Any]:
    clock = clock or ManualClock(monotonic_start=START)
    buses = FakeSessionBuses({BUS: savers}, clock=clock)
    locked = lock.screen_locked(
        ENV if env is None else env,
        uid=1000,
        deadline=FALLBACK_TIMEOUT_SECS,
        clock=clock.monotonic,
        connect=buses,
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
        assert _bus(buses).asked("NameHasOwner") == [FREEDESKTOP]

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

    @pytest.mark.parametrize("error", [ACCESS_DENIED, FAILED, SERVICE_UNKNOWN])
    def test_a_screen_saver_that_errs_reads_as_locked(self, error: str) -> None:
        locked, buses = _probe({FREEDESKTOP: error, GNOME: False})
        assert locked is True
        # The next name is not asked: an error is not an answer to step past.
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
        assert _bus(buses).asked("NameHasOwner") == [FREEDESKTOP, GNOME, MATE]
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

    def test_the_first_real_answer_decides(self) -> None:
        locked, buses = _probe({FREEDESKTOP: False, GNOME: True})
        assert locked is False
        assert _bus(buses).asked("GetActive") == [FREEDESKTOP]


class TestTheBus:
    def test_no_session_bus_reads_as_locked(self) -> None:
        clock = ManualClock(monotonic_start=START)
        buses = FakeSessionBuses({}, clock=clock)
        env = {"DBUS_SESSION_BUS_ADDRESS": BUS, "XDG_RUNTIME_DIR": "/run/kc"}
        locked = lock.screen_locked(
            env, uid=1000, deadline=FALLBACK_TIMEOUT_SECS, clock=clock.monotonic, connect=buses
        )
        assert locked is True
        assert [a for a, _d in buses.connects] == [
            BUS,
            "unix:path=/run/kc/bus",
            "unix:path=/run/user/1000/bus",
        ]

    def test_the_first_bus_that_connects_is_asked(self) -> None:
        clock = ManualClock(monotonic_start=START)
        buses = FakeSessionBuses(
            {BUS: DBusTimeout("busy"), "unix:path=/run/user/1000/bus": {FREEDESKTOP: False}},
            clock=clock,
        )
        locked = lock.screen_locked(
            ENV, uid=1000, deadline=FALLBACK_TIMEOUT_SECS, clock=clock.monotonic, connect=buses
        )
        assert locked is False
        assert len(buses.opened) == 1 and buses.all_closed()

    @pytest.mark.parametrize(
        "failure",
        [DBusConnectError("nothing"), DBusAuthError("another user"), OSError("socket")],
    )
    def test_a_connect_that_fails_any_way_never_raises(self, failure: Exception) -> None:
        def connect(*_args: Any, **_kwargs: Any) -> Any:
            raise failure

        assert (
            lock.screen_locked(ENV, uid=None, deadline=FALLBACK_TIMEOUT_SECS, connect=connect)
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
        locked = lock.screen_locked(
            env,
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
        locked = lock.screen_locked(
            ENV,
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            connect=buses,
            own_bus_only=True,
        )
        assert locked is False
        assert [a for a, _d in buses.connects] == [BUS]

    def test_own_bus_only_with_no_bus_named_reads_as_locked(self) -> None:
        buses = FakeSessionBuses({"unix:path=/run/user/1000/bus": {}})
        locked = lock.screen_locked(
            {}, uid=1000, deadline=FALLBACK_TIMEOUT_SECS, connect=buses, own_bus_only=True
        )
        assert locked is True
        assert buses.connects == []

    def test_no_address_at_all_reads_as_locked(self) -> None:
        buses = FakeSessionBuses({})
        assert (
            lock.screen_locked({}, uid=None, deadline=FALLBACK_TIMEOUT_SECS, connect=buses) is True
        )
        assert buses.connects == []


class TestOneAnswerATick:
    def test_an_answer_serves_one_tick_at_the_highest_rate(self) -> None:
        assert lock.LIVE_LOCK_REUSE_SECS == pytest.approx(1 / 5)
        clock = ManualClock(monotonic_start=START)
        reads = lock.LiveLockReads(clock.monotonic)
        answers = iter([False, True])
        probes: list[float] = []

        def probe() -> bool:
            probes.append(clock.monotonic())
            return next(answers)

        assert reads.locked(probe) is False
        clock.advance(lock.LIVE_LOCK_REUSE_SECS * 0.9)
        assert reads.locked(probe) is False
        assert probes == [START]
        clock.advance(lock.LIVE_LOCK_REUSE_SECS * 0.2)
        assert reads.locked(probe) is True
        assert len(probes) == 2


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
            locked = lock.screen_locked(
                ENV,
                uid=1000,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                connect=lambda *_a, **_k: conn,
            )
            assert conn.closed
        assert locked is False
        asked = peer.calls("NameHasOwner")
        assert [m.body for m in asked] == [(FREEDESKTOP,), (GNOME,)]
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
            locked = lock.screen_locked(
                ENV,
                uid=1000,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                connect=lambda *_a, **_k: conn,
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
