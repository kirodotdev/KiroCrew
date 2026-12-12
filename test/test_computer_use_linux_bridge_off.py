"""A window whose process was started with ``NO_AT_BRIDGE`` on the built-in Linux driver.

An app started with ``NO_AT_BRIDGE=1`` loads no accessibility bridge, so no
application on the bus has its pid and its window publishes no tree. The snapshot's
no-tree reason then names the switch, on route ``x`` and on route ``wx``, and says
what it does without claiming it is the cause. Only that one variable of that one
process of this user is read: another user's process, an absent or ``0`` value, a
window whose app is on the bus, a Flatpak window and a GTK 4 app, which reads no
such switch and publishes its tree, all keep what they had.

/proc is a tree under ``tmp_path`` and the bus is the in-memory fake, both reached
through the driver's own ``proc_root`` and clock, so nothing here reads a real
process table or a real bus. The driver's uid is the one that owns the entries the
tests write, which is also what makes these tests run on a host with no POSIX uid.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import GTK4, NAME_HAS_NO_OWNER, FakeAtspiBus
from test_computer_use_atspi_bus import ended, held, needs_fifo, on_a_thread, release
from test_computer_use_linux_driver import BUS, CALC_PID, NO_IMAGE, Desk, gtk4_objects
from test_computer_use_linux_xwayland import WAYLAND_ENV, XEYES_PID, Observed

from kiro_crew import platform_compat
from kiro_crew.computer_use import atspi_bus as ab
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use.types import DriverResult
from kiro_crew.dbus_client import DBusRemoteError
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout

LABEL = "gnome-calculator"
#: Environment content that must never reach a log or a result.
CANARY = "kc-environ-secret-value"


def environ(**variables: str) -> bytes:
    return b"".join(f"{k}={v}".encode("ascii") + b"\0" for k, v in variables.items())


def write_environ(proc_root: str, pid: int, data: bytes) -> None:
    (Path(proc_root) / str(pid) / "environ").write_bytes(data)


def bridge_off(**extra: str) -> bytes:
    return environ(HOME="/home/u", TOKEN=CANARY, NO_AT_BRIDGE="1", **extra)


@pytest.fixture(autouse=True)
def environ_reads(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Wait for each environment read under the lost-run bound, and leave none running."""
    _floor_monkeypatch.setattr(ab, "ENVIRON_READ_SECS", default_timeout())
    yield
    assert not ab._reads, "a test left an environment read running"


@pytest.fixture
def me(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """The uid that owns the entries the tests write, as the driver's own uid."""
    uid = os.stat(tmp_path).st_uid
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: uid)
    return uid


@pytest.fixture
def desk(tmp_path: Path, me: int) -> Iterator[Desk]:
    """Route ``x``, where the bus knows no application with the calculator's pid."""
    world = Desk(tmp_path)
    world.bus = FakeAtspiBus([], clock=world.clock)
    yield world
    world.close()


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The pid of every environment the reader opened."""
    opened: list[str] = []
    entries = ab._environ_entries

    def recorded(proc_dir: str, uid: int, keys: object, **bounds: Any) -> dict[str, bytes]:
        opened.append(os.path.basename(proc_dir))
        return entries(proc_dir, uid, keys, **bounds)  # type: ignore[arg-type]

    monkeypatch.setattr(ab, "_environ_entries", recorded)
    return opened


def generic() -> str:
    return str(at.AtspiNoFrame(LABEL))


def named(reason: str, app: str = LABEL) -> str:
    return ld._ERR_BRIDGE_OFF.format(reason=reason, app=app)


# ---------------------------------------------------------------------------
# The named reason
# ---------------------------------------------------------------------------


def test_a_window_whose_process_switched_its_bridge_off_names_the_switch(
    desk: Desk, reads: list[str]
) -> None:
    write_environ(desk.proc_root, CALC_PID, bridge_off())
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result == DriverResult(ok=False, text=named(generic()))
    # It says what the switch does, offers the two ways round it, and claims no cause.
    assert "NO_AT_BRIDGE" in result.text and "computer_launch_app" in result.text
    assert "because" not in result.text
    assert CANARY not in result.text
    assert reads == [str(CALC_PID)]
    desk.assert_x_closed()


def test_before_any_app_started_the_registry_the_switch_is_still_named(
    desk: Desk, reads: list[str]
) -> None:
    # With every app's bridge off nothing has started the registry, and the bus says
    # its name has no owner: that is no application with the pid, not a failed read.
    desk.bus.registry_override = DBusRemoteError(NAME_HAS_NO_OWNER)
    write_environ(desk.proc_root, CALC_PID, bridge_off())
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result == DriverResult(ok=False, text=named(generic()))
    assert reads == [str(CALC_PID)]
    desk.assert_x_closed()


def test_on_route_wx_the_named_reason_keeps_the_observed_words(
    tmp_path: Path, me: int, reads: list[str]
) -> None:
    world = Observed(tmp_path, env=WAYLAND_ENV)
    try:
        write_environ(world.proc_root, XEYES_PID, bridge_off())
        app = world.app(XEYES_PID)
        label = ld._label(app)
        result = world.backend.snapshot(app, NO_IMAGE)
        observed = ld._ERR_NO_TREE_OBSERVED.format(app=label)
        assert result == DriverResult(ok=False, text=named(observed, label))
        assert reads == [str(XEYES_PID)]
        assert world.sent_raw_input() == []
    finally:
        world.close()


@pytest.mark.parametrize("value", ["1", "01", " 1", "+1", "1 "])
def test_every_value_the_bridge_reads_as_one_is_named(desk: Desk, value: str) -> None:
    write_environ(desk.proc_root, CALC_PID, environ(NO_AT_BRIDGE=value))
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result.text == named(generic())


# ---------------------------------------------------------------------------
# The generic reason
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        environ(HOME="/home/u"),
        environ(NO_AT_BRIDGE="0"),
        environ(NO_AT_BRIDGE=""),
        environ(NO_AT_BRIDGE="-1"),
        environ(NO_AT_BRIDGE="10"),
        environ(NO_AT_BRIDGE="yes"),
        environ(NO_AT_BRIDGE_X="1"),
        environ(NO_AT_BRIDGE="0") + environ(NO_AT_BRIDGE="1"),
    ],
    ids=["absent", "zero", "empty", "minus-one", "ten", "word", "longer-name", "first-decides"],
)
def test_a_value_the_bridge_reads_as_on_keeps_the_generic_reason(desk: Desk, data: bytes) -> None:
    write_environ(desk.proc_root, CALC_PID, data)
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result == DriverResult(ok=False, text=generic())


def test_an_unreadable_environment_keeps_the_generic_reason(desk: Desk) -> None:
    # The fake /proc entry has no environ file, as a process that is gone.
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result == DriverResult(ok=False, text=generic())


@needs_fifo
def test_an_environment_not_read_in_time_keeps_the_generic_reason(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = held(Path(desk.proc_root) / str(CALC_PID) / "environ")
    monkeypatch.setattr(ab, "ENVIRON_READ_SECS", 0)
    caller, outcome = on_a_thread(lambda: desk.backend.snapshot(desk.app, NO_IMAGE))
    try:
        assert ended(caller), "the snapshot waited on the environment read"
    finally:
        release(fifo, [caller])
    assert outcome.get("result") == DriverResult(ok=False, text=generic())


def test_another_users_process_is_never_read(
    desk: Desk, me: int, reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_environ(desk.proc_root, CALC_PID, bridge_off())
    monkeypatch.setattr(ab, "_owner", lambda path: me + 1)
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result == DriverResult(ok=False, text=generic())
    assert reads == []


def test_a_pid_another_user_took_over_during_the_read_is_dropped(
    desk: Desk, me: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_environ(desk.proc_root, CALC_PID, bridge_off())
    asked: list[str] = []

    def owner(path: str) -> int:
        # This user's entry when checked, another user's once its environment is read.
        asked.append(path)
        return me if len(asked) == 1 else me + 1

    monkeypatch.setattr(ab, "_owner", owner)
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result == DriverResult(ok=False, text=generic())
    assert len(asked) == 2


def test_an_app_on_the_bus_with_no_matching_frame_is_not_read(
    tmp_path: Path, me: int, reads: list[str]
) -> None:
    world = Desk(tmp_path)
    try:
        # The calculator's application is on the bus, but it lists no frame.
        world.bus.node(BUS, at.ROOT_PATH).children = []
        write_environ(world.proc_root, CALC_PID, bridge_off())
        result = world.backend.snapshot(world.app, NO_IMAGE)
        assert result == DriverResult(ok=False, text=generic())
        assert reads == []
    finally:
        world.close()


def test_a_flatpak_window_keeps_its_own_reason(desk: Desk, reads: list[str]) -> None:
    root = Path(desk.proc_root) / str(CALC_PID) / "root"
    root.mkdir()
    (root / ".flatpak-info").write_text(
        "[Application]\nname=org.gnome.Calculator\n", encoding="utf-8"
    )
    write_environ(desk.proc_root, CALC_PID, bridge_off())
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result == DriverResult(ok=False, text=ld._ERR_FLATPAK_NO_FRAME.format(app=LABEL))
    assert reads == []


def test_a_gtk4_app_started_with_the_switch_still_reads(
    tmp_path: Path, me: int, reads: list[str]
) -> None:
    # GTK 4 does not read the switch: its tree is on the bus and nothing is looked up.
    world = Desk(tmp_path, objects=gtk4_objects((400, 300)), toolkit=GTK4)
    try:
        write_environ(world.proc_root, CALC_PID, bridge_off())
        snap = world.snapshot()
        assert [rec.title for rec in snap.elements] == ["Calculator", "7"]
        assert reads == []
    finally:
        world.close()


def test_no_environment_content_reaches_a_log(
    desk: Desk, me: int, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG, logger="kiro_crew")
    write_environ(desk.proc_root, CALC_PID, bridge_off(PASSWORD=CANARY))
    assert not desk.backend.snapshot(desk.app, NO_IMAGE).ok
    monkeypatch.setattr(ab, "_owner", lambda path: me + 1)
    assert not desk.backend.snapshot(desk.app, NO_IMAGE).ok
    logged = caplog.text + "".join(str(r.args) for r in caplog.records)
    assert CANARY not in logged
    assert "/home/u" not in logged
    assert "NO_AT_BRIDGE=" not in logged


# ---------------------------------------------------------------------------
# The reader's bounds
# ---------------------------------------------------------------------------


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(monotonic_start=1000.0)


@pytest.fixture
def deadline(clock: ManualClock) -> float:
    return clock.monotonic() + at.WALK_DEADLINE_SECS


@pytest.fixture
def expired(clock: ManualClock) -> float:
    """A deadline already reached on the test's clock."""
    return clock.monotonic()


def _entry(tmp_path: Path, pid: int, data: bytes) -> str:
    root = tmp_path / "proc"
    (root / str(pid)).mkdir(parents=True)
    (root / str(pid) / "environ").write_bytes(data)
    return str(root)


def test_with_no_posix_uid_nothing_is_read(
    tmp_path: Path, clock: ManualClock, deadline: float, reads: list[str]
) -> None:
    proc_root = _entry(tmp_path, 700, bridge_off())
    assert not ab.bridge_switched_off(
        700, uid=None, deadline=deadline, clock=clock.monotonic, proc_root=proc_root
    )
    assert reads == []


def test_past_its_deadline_nothing_is_read(
    tmp_path: Path, clock: ManualClock, deadline: float, expired: float, reads: list[str]
) -> None:
    proc_root = _entry(tmp_path, 700, bridge_off())
    uid = os.stat(tmp_path).st_uid
    assert not ab.bridge_switched_off(
        700, uid=uid, deadline=expired, clock=clock.monotonic, proc_root=proc_root
    )
    assert reads == []
    assert ab.bridge_switched_off(
        700, uid=uid, deadline=deadline, clock=clock.monotonic, proc_root=proc_root
    )


@pytest.mark.parametrize(
    ("variable", "past", "fits"),
    [(b"NO_AT_BRIDGE=1", -4, True), (b"NO_AT_BRIDGE=10", 1, False)],
    ids=["inside-the-cap", "cut-by-the-cap"],
)
def test_the_switch_is_read_only_inside_the_cap(
    tmp_path: Path, clock: ManualClock, deadline: float, variable: bytes, past: int, fits: bool
) -> None:
    # The padding ends the variable 4 bytes inside the cap, or lets the cap cut ``10``
    # right after its ``1``: a cut variable is dropped whole, never read as that 1.
    end = ab.MAX_ENVIRON_BYTES + past
    pad = b"PAD=" + b"x" * (end - len(variable) - len(b"PAD=") - 1) + b"\0"
    data = pad + variable + b"\0" + b"TAIL=" + b"y" * 4096 + b"\0"
    assert len(pad + variable) == end
    proc_root = _entry(tmp_path, 700, data)
    uid = os.stat(tmp_path).st_uid
    found = ab.bridge_switched_off(
        700, uid=uid, deadline=deadline, clock=clock.monotonic, proc_root=proc_root
    )
    assert found is fits


@pytest.mark.parametrize(
    ("raw", "off"),
    [
        (b"1", True),
        (b"0001", True),
        (b"\t\n 1", True),
        (b"+1", True),
        (b"1.5", True),
        (b"0", False),
        (b"", False),
        (b"-1", False),
        (b"+-1", False),
        (b"11", False),
        (b"1" * 5000, False),
        (b"x1", False),
    ],
)
def test_the_value_is_read_as_atoi_reads_it(raw: bytes, off: bool) -> None:
    assert ab._reads_as_one(raw) is off
