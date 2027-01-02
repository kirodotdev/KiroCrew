"""What tells macOS that somebody waits for a thread (``work_interval_macos``), and where.

The functions of macOS are stand-ins with its real rules. A thread that starts an interval it has
not joined, joins twice, or ends while it is joined ends the whole process, so here each of these
fails the test. What the functions answer was measured on a Mac.
"""

from __future__ import annotations

import asyncio
import ctypes
import importlib.util
import itertools
import queue
import subprocess
import sys
import threading
import weakref
from dataclasses import replace
from types import ModuleType, SimpleNamespace
from typing import Any, Callable, Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import home_fixture, keystone_fixture  # noqa: F401
from test_computer_use_ffi import _FakeFn, _Fakes
from test_computer_use_light_step_macos import (  # noqa: F401 -- the fixture is requested by name
    ACTS,
    _Desk,
    _Heard,
    _places,
    _rooms,
    desk_fixture,
)
from test_computer_use_menu_chords_macos import _find, _stage_textedit

from kiro_crew import computer_use, platform_compat
from kiro_crew.computer_use import (
    apps_macos,
    ax_trust_probe,
    capture_macos,
    chromium_page_macos,
    dispatch_pool,
    live_capture_macos,
    macos_ffi,
    other_space_macos,
    render,
    snapshot_macos,
    structured,
    urgency,
    window_state_macos,
    work_interval_macos,
)
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.types import Snapshot
from kiro_crew.computer_use.work_interval_macos import _Group, beat, pause, warm, working
from kiro_crew.dashboard import desktop_run
from kiro_crew.decisions import gate
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, default_timeout, wait_until

# This file installs the fake frameworks, which replace ctypes.CDLL and find_library,
# so the shared macOS handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

#: What ``os_workgroup_*`` answers to a call that it does not take (``EINVAL``).
REFUSED = 22
_later = itertools.count(10**9)


def _asks_later() -> None:
    """Ask an app something when the interval before is long over."""
    beat(float(next(_later)))


class _Mac:
    """The functions of macOS for work intervals, with its rules."""

    def __init__(self) -> None:
        self.calls: "list[tuple[int, str]]" = []
        self.refuses: "set[str]" = set()
        self.times: "list[tuple[int, int]]" = []  # of each that began
        self.given_back: "list[int]" = []
        self.in_use = False  # one that was given back
        self._groups = itertools.count(1)
        self._joined: "dict[int, tuple[_Group, Any]]" = {}
        self._runs: "set[int | None]" = set()

    def _said(self, name: str) -> bool:
        self.calls.append((threading.get_ident(), name))
        return name in self.refuses

    def make(self, name: bytes, clock: int, attributes: None) -> _Group:
        assert (name, clock, attributes) == (b"computer use", 32, None)
        return _Group(None if self._said("make") else next(self._groups))

    def os_release(self, group: int) -> None:
        """Nobody hears what is raised here, so the fixture looks."""
        self.given_back.append(group)
        self.in_use |= group in self._runs or any(
            group == joined.value for joined, _token in self._joined.values()
        )

    def os_workgroup_join(self, group: _Group, token: Any) -> int:
        assert group and threading.get_ident() not in self._joined
        assert ctypes.sizeof(token) >= 40  # os_workgroup_join_token_s
        if self._said("join"):
            return REFUSED
        self._joined[threading.get_ident()] = (group, token)
        return 0

    def os_workgroup_leave(self, group: _Group, token: Any) -> None:
        self._said("leave")
        assert self._joined.pop(threading.get_ident()) == (group, token)
        assert group.value not in self._runs

    def os_workgroup_interval_start(self, group: _Group, start: int, ends: int, data: None) -> int:
        assert self._joined[threading.get_ident()][0] is group and start < ends
        if self._said("start") or group.value in self._runs:
            return REFUSED
        self._runs.add(group.value)
        self.times.append((start, ends))
        return 0

    def os_workgroup_interval_finish(self, group: _Group, data: None) -> int:
        assert self._joined[threading.get_ident()][0] is group
        if self._said("finish") or group.value not in self._runs:
            return REFUSED
        self._runs.remove(group.value)
        return 0

    def runs(self) -> bool:
        """Whether the thread that asks is in an interval now."""
        group, _token = self._joined.get(threading.get_ident(), (_Group(), None))
        return group.value in self._runs

    def joined(self) -> bool:
        return threading.get_ident() in self._joined

    def count(self, name: str) -> int:
        """How often this thread called *name*."""
        return self.calls.count((threading.get_ident(), name))

    def left(self) -> bool:
        return not self._joined and not self._runs


@pytest.fixture(name="clock")
def clock_fixture(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, work_interval_macos)
    return clock


@pytest.fixture(name="mac")
def mac_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Mac]:
    """A Mac with all that an interval needs, loaded. Every thread has left by the end."""
    mac = _Mac()
    monkeypatch.setattr(work_interval_macos, "_lib", mac)
    monkeypatch.setattr(work_interval_macos, "_mine", work_interval_macos._Mine())
    monkeypatch.setattr(work_interval_macos, "_over", False)
    monkeypatch.setattr(work_interval_macos, "TICK", 1 / 24_000_000)  # an Apple chip's
    yield mac
    assert mac.left() and not work_interval_macos._joined and not mac.in_use


def _threads(*calls: "Callable[[], None]") -> None:
    """Run each of *calls* on a thread of its own, and pass on what one of them raised."""
    raised: "list[BaseException]" = []

    def run(call: "Callable[[], None]") -> None:
        try:
            call()
        except BaseException as exc:  # noqa: BLE001 -- handed to the test
            raised.append(exc)

    threads = [threading.Thread(target=run, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(default_timeout())
    assert not raised and not any(thread.is_alive() for thread in threads), raised


# ── one block ──


def test_a_block_is_an_interval_and_the_thread_leaves_after_it(mac: _Mac) -> None:
    for _ in range(2):
        with working():
            assert mac.runs()
        assert mac.left()

    assert mac.count("make") == 1  # each thread has one, and keeps it
    assert mac.count("join") == mac.count("leave") == mac.count("start") == 2


def test_a_block_in_another_adds_nothing(mac: _Mac) -> None:
    with working():
        before = list(mac.calls)
        with working():
            assert mac.runs()
        assert mac.calls == before and mac.runs()


def test_an_exception_goes_on_and_the_thread_has_left(mac: _Mac) -> None:
    with pytest.raises(ValueError, match="gone"):
        with working(), working():
            raise ValueError("gone")

    assert mac.left()
    with working():
        assert mac.runs()


@pytest.mark.parametrize("raised", [ValueError, SystemExit])
def test_a_thread_that_an_exception_ends_has_left(
    mac: _Mac, monkeypatch: pytest.MonkeyPatch, raised: type[BaseException]
) -> None:
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)

    def work() -> None:
        with working(), working():
            assert mac.runs()
            raise raised

    thread = threading.Thread(target=work)
    thread.start()
    thread.join(default_timeout())
    assert "start" in {name for _thread, name in mac.calls} and mac.left()


def test_two_threads_at_once_have_one_each(mac: _Mac) -> None:
    both = threading.Barrier(2, timeout=default_timeout())

    def work() -> None:
        for _ in range(20):
            with working():
                both.wait()
                _asks_later()
                assert mac.runs()
                both.wait()

    _threads(work, work)
    assert mac.left()


def test_macos_hears_when_it_began_and_by_when_it_is_wanted(mac: _Mac, clock: ManualClock) -> None:
    with working():
        pass

    [(start, ends)] = mac.times
    assert (start, ends - start) == (24_000_000_000, pytest.approx(12_000, abs=1))  # 0.5 ms


# ── the questions in it ──


def test_a_question_begins_the_next_one_once_its_time_is_over(
    mac: _Mac, clock: ManualClock
) -> None:
    began = clock.monotonic()
    with working():
        beat(began + 0.9 * work_interval_macos.INTERVAL_SECS)
        assert len(mac.times) == 1
        beat(began + 1.1 * work_interval_macos.INTERVAL_SECS)
        assert len(mac.times) == 2 and mac.runs()
        beat(began + 1.2 * work_interval_macos.INTERVAL_SECS)

    assert len(mac.times) == mac.count("start") == 2
    assert mac.count("join") == 1  # it does not leave in between


def test_a_question_outside_of_a_block_begins_none(mac: _Mac) -> None:
    _asks_later()
    with working():
        pass
    _asks_later()

    assert mac.count("start") == 1


def test_none_runs_in_a_wait_and_the_next_question_begins_one(mac: _Mac) -> None:
    with working():
        with working():
            pause()
            assert mac.left()
            pause()
            beat(1.0)
            assert mac.runs()
        assert mac.runs()


def test_what_nobody_waits_for_has_none_and_nothing_in_it_has(mac: _Mac) -> None:
    with working(False):
        with working():
            _asks_later()
            pause()
            _asks_later()
    assert not mac.calls

    with working():
        assert mac.runs()


# ── what macOS refuses ──


@pytest.mark.parametrize("refused", ["make", "join", "start"])
def test_what_macos_refuses_changes_nothing(mac: _Mac, refused: str) -> None:
    mac.refuses.add(refused)
    with working():
        _asks_later()
        assert not mac.runs()
        pause()
        _asks_later()
    assert mac.left()

    mac.refuses.clear()
    with working():
        assert mac.runs()
    assert not mac.given_back


def test_one_that_was_not_finished_is_finished_first(mac: _Mac) -> None:
    with working():
        pass
    mac._runs.add(1)  # as if the last one of this thread still ran
    with working():
        assert mac.runs() and len(mac.times) == 2


# ── whose it is ──


def test_a_thread_has_one_of_its_own_until_it_ends(mac: _Mac) -> None:
    """Some calls ask each app on a thread that ends with its answer."""
    seen: "list[tuple[int, list[int]]]" = []

    def reads() -> None:
        for _ in range(2):
            with working():
                _asks_later()
        made = [name for _thread, name in mac.calls].count("make")
        seen.append((made, [*mac.given_back]))

    for number in (1, 2):
        _threads(reads)
        wait_until(lambda: len(mac.given_back) == number)

    assert seen == [(1, []), (2, [1])] and mac.given_back == [1, 2]


def test_an_end_of_the_process_takes_none_from_a_thread(
    mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thread of a desktop call is not waited for, and can still be joined then."""
    made: "list[weakref.finalize]" = []

    class Finalize(weakref.finalize):
        def __init__(self, *given: Any) -> None:
            super().__init__(*given)
            made.append(self)

    monkeypatch.setattr(work_interval_macos, "weakref", SimpleNamespace(finalize=Finalize))
    with working():
        pass

    assert [(one.alive, one.atexit) for one in made] == [(True, False)]


# ── loading it ──


class _Library:
    """What ``CDLL`` gives: each function when it is asked for, but the one that is *missing*. What
    ``PyDLL`` gives *holds* the interpreter's lock in each call."""

    def __init__(self, missing: str, holds: bool) -> None:
        self._missing, self.holds = missing, holds
        self.functions: "dict[str, _FakeFn]" = {}
        self.calls: "list[tuple[Any, ...]]" = []

    def __getattr__(self, name: str) -> Any:
        if name == self._missing:
            raise AttributeError(name)

        def call(*args: Any) -> _Group:
            self.calls.append((name, *args))
            return _Group(None if self._missing == "an answer" else 7)

        return self.functions.setdefault(name, _FakeFn(call))


@pytest.fixture(name="load")
def load_fixture(monkeypatch: pytest.MonkeyPatch) -> "Callable[[str], list[_Library]]":
    """Load it on a Mac where *missing* is not there, and give the libraries that were opened."""
    monkeypatch.setattr(work_interval_macos, "_lib", None)

    def load(missing: str) -> "list[_Library]":
        opened: "list[_Library]" = []

        def library(path: "str | None", holds: bool = False) -> _Library:
            if path is not None and path == missing:
                raise OSError(path)
            opened.append(_Library(missing, holds))
            return opened[-1]

        monkeypatch.setattr(work_interval_macos, "CDLL", library)
        monkeypatch.setattr(work_interval_macos, "PyDLL", lambda path: library(path, True))
        work_interval_macos._load()
        return opened

    return load


def test_every_function_is_told_what_it_takes_and_gives(load) -> None:
    libc, audio = load("")
    at, number, ticks = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint64

    assert work_interval_macos._lib is libc
    assert {
        name: (call.restype, *call.argtypes)
        for name, call in {**libc.functions, **audio.functions}.items()
    } == {
        "AudioWorkIntervalCreate": (_Group, ctypes.c_char_p, ctypes.c_uint32, at),
        "os_release": (None, at),
        "os_workgroup_join": (number, at, at),
        "os_workgroup_leave": (None, at, at),
        "os_workgroup_interval_start": (number, at, ticks, ticks, at),
        "os_workgroup_interval_finish": (number, at, at),
    }


def test_only_the_call_that_can_take_long_lets_another_thread_run(load) -> None:
    """One that works all the time has the lock for 5 ms, each time that it is let go."""
    libc, audio = load("")

    assert libc.holds and len(libc.functions) == 5
    assert not audio.holds and [*audio.functions] == ["AudioWorkIntervalCreate"]


def test_the_one_that_tries_it_out_is_given_back(load) -> None:
    libc, audio = load("")

    assert audio.calls == [("AudioWorkIntervalCreate", *work_interval_macos.NEW)]
    assert libc.calls == [("os_release", 7)]


@pytest.mark.parametrize(
    "missing",
    [
        work_interval_macos.AUDIO_TOOLBOX,
        "AudioWorkIntervalCreate",
        "os_release",
        "os_workgroup_join",
        "os_workgroup_leave",
        "os_workgroup_interval_start",
        "os_workgroup_interval_finish",
        "an answer",
    ],
)
def test_without_one_part_there_is_none(load, missing: str) -> None:
    load(missing)

    assert work_interval_macos._lib is None
    with working():
        beat(1.0)


@pytest.mark.parametrize(
    "mac_os,chip,loads", [(True, "arm64", 1), (True, "x86_64", 0), (False, "arm64", 0)]
)
def test_it_is_loaded_once_and_never_by_the_thread_that_asks(
    monkeypatch: pytest.MonkeyPatch, mac_os: bool, chip: str, loads: int
) -> None:
    loaded: "queue.Queue[threading.Thread]" = queue.Queue()
    monkeypatch.setattr(
        work_interval_macos, "_load", lambda: loaded.put(threading.current_thread())
    )
    monkeypatch.setattr(platform_compat, "IS_MACOS", mac_os)
    monkeypatch.setattr(work_interval_macos, "platform", SimpleNamespace(machine=lambda: chip))
    warm.cache_clear()
    try:
        warm()
        warm()
    finally:
        warm.cache_clear()

    for _ in range(loads):
        thread = loaded.get(timeout=default_timeout())
        thread.join(default_timeout())
        assert thread.daemon and thread is not threading.current_thread()
    assert loaded.empty()


def test_a_process_that_ends_cannot_load_it_and_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuses(_thread: threading.Thread) -> None:
        raise RuntimeError("can't create new thread at interpreter shutdown")

    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(work_interval_macos, "platform", SimpleNamespace(machine=lambda: "arm64"))
    monkeypatch.setattr(threading.Thread, "start", refuses)
    warm.cache_clear()
    try:
        warm()
    finally:
        warm.cache_clear()


def test_the_first_use_asks_for_it_and_goes_on_without(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: "list[int]" = []
    monkeypatch.setattr(work_interval_macos, "_lib", None)
    monkeypatch.setattr(work_interval_macos, "warm", lambda: asked.append(1))
    with working():
        beat(1.0)

    assert asked == [1] and not work_interval_macos._joined


@pytest.mark.parametrize("mac_os, loads", [(True, [1]), (False, [])])
def test_the_panel_loads_it_as_it_is_summoned(
    monkeypatch: pytest.MonkeyPatch, mac_os: bool, loads: "list[int]"
) -> None:
    asked: "list[int]" = []
    monkeypatch.setattr(platform_compat, "IS_MACOS", mac_os)
    monkeypatch.setattr(work_interval_macos, "warm", lambda: asked.append(1))
    monkeypatch.setattr(gate, "capabilities", lambda: None)
    monkeypatch.setattr("kiro_crew.computer_use.desktop_agent.decide.qualifies", lambda _can: False)
    asyncio.run(desktop_run.warm("dashboard:chat-1-100"))

    assert asked == loads


# ── the end of the process ──


def test_the_end_waits_until_a_thread_has_left(mac: _Mac, monkeypatch: pytest.MonkeyPatch) -> None:
    inside, ends = threading.Event(), threading.Event()
    left: "list[bool]" = []

    class Waits(ManualClock):
        def sleep(self, secs: float) -> None:
            ends.set()
            reader.join(default_timeout())

    clock = Waits(monotonic_start=1000.0)
    clock.install(monkeypatch, work_interval_macos)

    def reads() -> None:
        with working():
            inside.set()
            assert ends.wait(default_timeout())
            beat(0.0)  # the one that runs is not over
            left.append(not mac.joined())
            beat(clock.monotonic() + 1)
            left.append(not mac.joined())
            beat(clock.monotonic() + 2)
            left.append(not mac.joined())

    reader = threading.Thread(target=reads)
    reader.start()
    assert inside.wait(default_timeout())
    work_interval_macos._at_exit()

    assert left == [False, True, True] and mac.left()
    with working():
        beat(clock.monotonic() + 3)
        assert not mac.joined()


def test_the_end_does_not_wait_for_ever(mac: _Mac, clock: ManualClock) -> None:
    work_interval_macos._joined.add(-1)  # a thread that does not come back
    try:
        work_interval_macos._at_exit()
    finally:
        work_interval_macos._joined.discard(-1)

    assert sum(clock.sleeps) == pytest.approx(work_interval_macos.EXIT_WAIT_SECS, abs=0.01)


def test_the_end_does_not_wait_for_its_own_thread(mac: _Mac, clock: ManualClock) -> None:
    """Ctrl-C within ``pause`` can leave the main thread in the list."""
    work_interval_macos._joined.add(threading.get_ident())
    work_interval_macos._at_exit()

    assert not clock.sleeps


def test_a_thread_that_begins_as_the_process_ends_begins_none(
    mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Ends(set):
        def add(self, thread: int) -> None:
            super().add(thread)
            monkeypatch.setattr(work_interval_macos, "_over", True)

    monkeypatch.setattr(work_interval_macos, "_joined", Ends())
    with working():
        assert not mac.joined()


def test_the_end_waits_longer_than_an_app_gets_for_one_answer() -> None:
    assert work_interval_macos.EXIT_WAIT_SECS > macos_ffi.AX_MESSAGING_TIMEOUT_SECS


@pytest.mark.skipif(not platform_compat.IS_MACOS, reason="asks the real functions of macOS")
def test_a_real_process_ends_well_while_a_thread_is_in_one() -> None:
    """The threads of desktop calls are not waited for, and end with the interpreter. macOS ends
    a process with a crash report when one of its threads ends while it is joined."""
    script = """
import threading, time
from kiro_crew.computer_use import work_interval_macos as w
w._load()
inside = threading.Event()
def reads():
    with w.working():
        inside.set()
        while True:
            time.sleep(0.001)
            w.beat(time.monotonic())
threading.Thread(target=reads, daemon=True).start()
inside.wait()
"""
    ended = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, timeout=default_timeout()
    )

    assert (ended.returncode, ended.stderr) == (0, b"")


# ── where it is, and where not ──


@pytest.fixture(name="asked")
def asked_fixture(fakes: _Fakes, mac: _Mac) -> "list[tuple[str, bool]]":
    """Each call to the fake app and window server, and whether the thread was in an interval."""
    asked: "list[tuple[str, bool]]" = []
    fakes.ax.calls = fakes.cg.calls = _Heard(lambda name, _args: asked.append((name, mac.runs())))
    return asked


@pytest.fixture(name="waits")
def waits_fixture(mac: _Mac, monkeypatch: pytest.MonkeyPatch) -> "list[bool]":
    """For each wait on a test's clock, whether the thread was still joined."""
    waits: "list[bool]" = []
    sleep = ManualClock.sleep

    def sleeps(clock: ManualClock, secs: float) -> None:
        waits.append(mac.joined())
        sleep(clock, secs)

    monkeypatch.setattr(ManualClock, "sleep", sleeps)
    return waits


def _questions(asked: "list[tuple[str, bool]]") -> "list[bool]":
    return [runs for name, runs in asked if name.startswith("AXUIElementCopy")]


_ROWS = [{"role": "AXButton", "title": f"Row {n}", "actions": ["AXPress"]} for n in range(20)]


def test_every_question_of_a_read_is_in_one(fakes, mac, asked) -> None:
    _stage_window(fakes, children=_ROWS)
    snapshot_macos.build_snapshot(_APP, _req())

    assert len(_questions(asked)) > 40 and all(_questions(asked))
    assert mac.left()


def test_a_control_is_looked_up_in_one_and_handed_over_outside(fakes, mac, asked) -> None:
    _stage_window(fakes, children=_ROWS)
    rec = snapshot_macos.build_snapshot(_APP, _req()).elements[-1]
    asked.clear()
    with snapshot_macos.resolve_element(_APP, rec) as (element, found):
        assert element and found == rec
        assert mac.left()

    assert len(_questions(asked)) > 40 and all(_questions(asked))


def test_the_apps_are_listed_in_one(mac, monkeypatch: pytest.MonkeyPatch) -> None:
    listed: "list[bool]" = []
    monkeypatch.setattr(apps_macos, "on_screen_windows", lambda: listed.append(mac.runs()) or [])
    monkeypatch.setattr(apps_macos.other_space_macos, "windows", lambda: [])
    apps_macos._unasked()

    assert listed == [True]


def test_an_app_with_no_window_to_see_is_looked_for_in_one(
    mac: _Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed: "list[bool]" = []
    waited: "list[bool]" = []

    def found(**_which: Any) -> "list[Any]":
        listed.append(mac.runs())
        return []

    monkeypatch.setattr(other_space_macos, "app_windows_off_screen", found)
    monkeypatch.setattr(macos_ffi, "all_windows", found)
    monkeypatch.setattr(apps_macos, "ask_at_once", lambda *_: waited.append(mac.joined()) or {})
    window_state_macos.parked(())
    window_state_macos.without_window(())

    assert (listed, waited) == ([True, True], [False])


def test_the_menus_of_an_app_behind_are_searched_in_one(fakes, mac, asked) -> None:
    _stage_textedit(fakes)
    found = _find("cmd+g")

    assert found.label == "Edit > Find > Find Next"
    assert _questions(asked) and all(_questions(asked))
    assert not mac.joined()


def test_the_picture_of_a_read_is_taken_in_one(mac, monkeypatch: pytest.MonkeyPatch) -> None:
    taken: "list[bool]" = []
    monkeypatch.setattr(
        capture_macos,
        "capture_window_frame",
        lambda snap, **_size: taken.append(mac.runs()) or snap,
    )
    capture_macos.capture_snapshot_image(Snapshot(app=_APP))

    assert taken == [True]


def test_none_is_open_while_macos_makes_the_picture(mac, monkeypatch: pytest.MonkeyPatch) -> None:
    """That can take seconds, and an end of the process waits 2.5 s for a thread in one."""
    made: "list[bool]" = []
    monkeypatch.setattr(
        macos_ffi,
        "capture_window_jpeg",
        lambda *_window, **_size: made.append(mac.joined()) or (b"picture", 1, 1),
    )
    with working():
        assert mac.runs()
        assert capture_macos._encode_window(_APP, max_px=800, quality=80) == (b"picture", 1, 1, "")
        _asks_later()
        assert mac.runs()  # what comes after it is in one again

    assert made == [False]


def test_no_wait_for_the_process_that_reads_the_grant_is_in_one(
    fakes, mac, asked, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: "list[bool]" = []
    monkeypatch.setattr(
        ax_trust_probe, "_spawn", lambda _argv: waited.append(mac.joined()) or b"granted"
    )
    fakes.ax.trusted = False
    _stage_window(fakes, children=_ROWS)
    snapshot_macos.build_snapshot(_APP, _req())

    assert waited == [False]
    assert all(_questions(asked))  # those after it too


def test_no_wait_for_an_app_that_builds_its_tree_is_in_one(
    waits, fakes, mac, asked, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, snapshot_macos)
    monkeypatch.setattr(macos_ffi, "ELECTRON_OPT_IN_WAIT_SECS", 1.0)  # flake-ok: faked clock
    monkeypatch.setattr(macos_ffi, "ELECTRON_OPT_IN_POLL_SECS", 0.5)  # flake-ok: faked clock
    monkeypatch.setattr(snapshot_macos, "_may_be_electron", lambda _pid: True)
    _stage_window(fakes, children=_ROWS[:1])
    snapshot_macos.build_snapshot(_APP, _req())

    assert waits == [False, False]
    assert all(_questions(asked))  # those after a wait too


def test_no_wait_for_a_page_is_in_one(
    waits, fakes, mac, asked, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, chromium_page_macos)
    monkeypatch.setattr(chromium_page_macos, "browser_process", lambda pid: (pid, "start-1"))
    monkeypatch.setattr(chromium_page_macos, "_CHROMIUM_OPT_IN_RETRY_AT", {})
    browser = replace(_APP, bundle_id="com.google.Chrome")
    _stage_window(fakes, children=_ROWS[:1])
    snapshot_macos.build_snapshot(browser, _req())

    assert len(waits) > 2 and not any(waits)
    assert all(_questions(asked))


@pytest.mark.parametrize("kind", ["light", "full", "agent"])
@pytest.mark.parametrize("act", sorted(ACTS))
def test_no_wait_around_an_act_is_in_one(waits, mac, desk: _Desk, act: str, kind: str) -> None:
    if act == "row":
        _rooms(desk, act)
    assert desk.acts(act, kind).ok

    assert not any(waits) and mac.left()
    assert bool(waits) is (kind != "light")


def test_the_wait_for_the_person_is_not_in_one(waits, mac, desk: _Desk) -> None:
    def types() -> None:
        desk.types()
        waits.clear()

    assert desk.acts("switch", "agent", at=1, does=types).ok

    assert len(waits) > 5 and not any(waits)


def test_the_press_itself_is_in_none(mac, desk: _Desk) -> None:
    """An app may take two seconds to answer one, and it is done no sooner for an interval."""
    desk.acts("switch", "light")
    press = desk.calls.index(desk.sent()[0]) + 1
    joined: "list[bool]" = []
    desk.fresh()
    desk.acts("switch", "light", at=press, does=lambda: joined.append(mac.joined()))

    assert joined == [False] and mac.calls


@pytest.mark.parametrize("kind", ["light", "full", "agent"])
def test_a_call_that_is_refused_at_any_moment_leaves(mac, desk: _Desk, kind: str) -> None:
    """Stop, and another control in the place of the one that was read, raise inside the act."""
    desk.acts("switch", kind)
    refused = 0
    for at in _places(desk.calls):
        for happens in (desk.stops, desk.renames):
            desk.fresh()
            refused += not desk.acts("switch", kind, at=at, does=happens).ok
            assert mac.left()
    assert refused > 2


def test_a_call_that_is_cancelled_leaves_when_the_app_has_answered(mac: _Mac) -> None:
    inside, answers, over = threading.Event(), threading.Event(), threading.Event()

    def reads() -> None:
        try:
            with working():
                inside.set()
                assert answers.wait(default_timeout())
        finally:
            over.set()

    async def cancels() -> None:
        call = asyncio.ensure_future(dispatch_pool.run_dispatch(reads, lambda: None))
        await async_wait_until(inside.is_set)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert not mac.left()
        answers.set()
        await async_wait_until(over.is_set)
        assert mac.left()

    asyncio.run(cancels())


def test_a_live_picture_has_none(fakes, mac, asked, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_capture_macos.session_macos, "screen_locked", lambda: False)
    monkeypatch.setattr(
        live_capture_macos.capture_macos, "capture_window_frame", lambda walked, **_size: walked
    )
    _stage_window(fakes, children=_ROWS)
    assert MacOSBackend().live_frame(_APP, _req()).ok

    assert len(_questions(asked)) > 40 and not any(_questions(asked))
    assert not mac.calls


# ── the modules that every system shares ──


def test_elsewhere_a_function_stays_the_very_same_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)

    assert urgency.somebody_waits(len) is len


def _loaded_again(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """A second *module* from the same file. The first one stays what everybody else uses."""
    assert module.__file__
    spec = importlib.util.spec_from_file_location("loaded_again", module.__file__)
    assert spec and spec.loader
    again = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, again)  # a dataclass looks for its module there
    spec.loader.exec_module(again)
    return again


@pytest.mark.parametrize("mac_os", [True, False])
@pytest.mark.parametrize(
    "module, calls", [(render, ("cleaned", "render_tree")), (structured, ("export",))]
)
def test_rows_and_text_are_made_in_one_and_elsewhere_nothing_is_loaded(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, calls: "tuple[str, ...]", mac_os: bool
) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", mac_os)
    if not mac_os:  # to load it raises then
        monkeypatch.delattr(computer_use, "work_interval_macos")
        monkeypatch.setitem(sys.modules, work_interval_macos.__name__, None)
    again = _loaded_again(module, monkeypatch)

    assert [hasattr(getattr(again, call), "__wrapped__") for call in calls] == [mac_os] * len(calls)
