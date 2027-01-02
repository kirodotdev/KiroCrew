"""The macOS Electron opt-in wait is paid once a minute by a window it cannot grow.

A window under ``ELECTRON_STUB_NODE_THRESHOLD`` nodes is either an Electron app that
has not turned accessibility on or a native window that really is that small (an
alert, a small panel). Each snapshot of it set ``AXManualAccessibility`` and polled
for the full wait, and every action walks the window twice more (the drift check and
the refresh), so a small native window paid the wait three times per action.

What these tests pin:

* a wait that ended with the tree still under the threshold and no larger records the
  process, and that process's small window skips the wait for
  ``ELECTRON_STUB_RETRY_SECS``, then waits again;
* a wait that grew the tree records nothing, so an app still building it keeps waiting;
* the write's return code decides nothing, in either direction;
* the record names one process (pid plus start identity), so a new process on the same
  pid waits again;
* the error trigger (no window, ``-25204``) keeps waiting on every snapshot;
* expired entries are dropped when the record is written;
* a small window waits only when its app may be Electron: an app whose bundle carries
  ``Contents/Frameworks/Electron Framework.framework``, or one whose executable the OS
  does not give. A known native app's small window reads with no opt-in and no wait,
  and the error trigger still waits for every app.

The clock is injected at the module's own ``time`` binding, so nothing sleeps.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _name_no_window,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes

from kiro_crew.computer_use import chromium_page_macos, macos_ffi, snapshot_macos
from kiro_crew.computer_use.types import ComputerUseError
from kiro_crew.testing.clock import ManualClock

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_SMALL = [{"role": "AXButton", "title": "OK"}, {"role": "AXStaticText", "title": "Saved"}]
_COPY = "AXUIElementCopyAttributeValue"


@pytest.fixture(name="clock")
def clock_fixture(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """A frozen clock at the module's binding, and a pinned start identity per pid."""
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, snapshot_macos)
    # The fake pid is not a real process, so its start identity is pinned.
    monkeypatch.setattr(chromium_page_macos, "browser_process", lambda pid: (pid, "start-1"))
    return clock


def _opt_ins(fakes: _Fakes) -> int:
    return sum(
        1
        for (name, args) in fakes.ax.calls
        if name == "AXUIElementSetAttributeValue" and args[1] == macos_ffi.AX_MANUAL_ACCESSIBILITY
    )


def _grow_on_opt_in(fakes: _Fakes, window: int, specs: list[dict]) -> None:
    """Give *window* the children in *specs* once the opt-in is written."""
    real = fakes.ax.AXUIElementSetAttributeValue

    def write(elem, key, value):
        result = real(elem, key, value)
        if fakes.heap.payload(key) == macos_ffi.AX_MANUAL_ACCESSIBILITY:
            kids = [_stage_element(fakes, spec) for spec in specs]
            fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array(kids)
        return result

    fakes.ax.AXUIElementSetAttributeValue = _FakeFn(write)


def _refuse_opt_in(fakes: _Fakes) -> None:
    """Answer the opt-in write with an error, as a native app does."""
    real = fakes.ax.AXUIElementSetAttributeValue

    def write(elem, key, value):
        result = real(elem, key, value)
        if fakes.heap.payload(key) == macos_ffi.AX_MANUAL_ACCESSIBILITY:
            return macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED
        return result

    fakes.ax.AXUIElementSetAttributeValue = _FakeFn(write)


class TestAWaitThatFoundNothing:
    def test_the_next_snapshot_inside_the_window_skips_the_wait(
        self, fakes: _Fakes, clock: ManualClock
    ):
        _stage_window(fakes, children=_SMALL)

        first = snapshot_macos.build_snapshot(_APP, _req())
        clock.advance(snapshot_macos.ELECTRON_STUB_RETRY_SECS - 1.0)
        second = snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 1
        assert [r.title for r in second.elements] == [r.title for r in first.elements]

    def test_the_wait_runs_again_once_the_window_has_passed(
        self, fakes: _Fakes, clock: ManualClock
    ):
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())
        clock.advance(60.0)
        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 2

    def test_an_accepted_write_that_found_nothing_is_recorded(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """The fake accepts the write; the poll's outcome is what decides."""
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())
        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 1

    def test_a_refused_write_that_found_nothing_is_recorded(
        self, fakes: _Fakes, clock: ManualClock
    ):
        _stage_window(fakes, children=_SMALL)
        _refuse_opt_in(fakes)

        snapshot_macos.build_snapshot(_APP, _req())
        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 1

    def test_a_new_process_on_the_same_pid_waits_again(
        self, fakes: _Fakes, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
    ):
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())
        monkeypatch.setattr(chromium_page_macos, "browser_process", lambda pid: (pid, "start-2"))
        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 2


class TestAWaitThatGrewTheTree:
    def test_growth_still_under_the_threshold_records_nothing(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """An app still building its tree keeps getting the wait."""
        window = _stage_window(fakes, children=_SMALL)
        _grow_on_opt_in(fakes, window, [*_SMALL, {"role": "AXButton", "title": "More"}])

        snapshot_macos.build_snapshot(_APP, _req())
        assert snapshot_macos._ELECTRON_STUB_RETRY_AT == {}
        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 2

    def test_growth_with_a_refused_write_records_nothing(self, fakes: _Fakes, clock: ManualClock):
        """A refused write does not stop the wait when the tree grew."""
        window = _stage_window(fakes, children=_SMALL)
        _grow_on_opt_in(fakes, window, [*_SMALL, {"role": "AXButton", "title": "More"}])
        _refuse_opt_in(fakes)

        snapshot_macos.build_snapshot(_APP, _req())

        assert snapshot_macos._ELECTRON_STUB_RETRY_AT == {}

    def test_an_opt_in_that_opened_the_tree_records_nothing(
        self, fakes: _Fakes, clock: ManualClock
    ):
        window = _stage_window(fakes, children=_SMALL)
        _grow_on_opt_in(
            fakes,
            window,
            [{"role": "AXButton", "title": f"b{i}"} for i in range(30)],
        )

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert len(snap.elements) >= snapshot_macos.ELECTRON_STUB_NODE_THRESHOLD
        assert snapshot_macos._ELECTRON_STUB_RETRY_AT == {}


class TestTheErrorTrigger:
    def test_a_window_read_that_fails_waits_on_every_snapshot(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """With no tree to show instead, the error trigger keeps today's wait."""
        _stage_window(fakes, children=_SMALL)
        snapshot_macos.build_snapshot(_APP, _req())
        assert _opt_ins(fakes) == 1

        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        _name_no_window(fakes)
        for _ in range(2):
            with pytest.raises(ComputerUseError):
                snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 3

    def test_a_failed_read_whose_wait_found_no_window_records_nothing(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """A cold app can answer with a small tree next; that snapshot still waits."""
        _stage_window(fakes, children=_SMALL)
        windows = fakes.ax.attrs[(_H_ELEMENT, "AXWindows")]
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        _name_no_window(fakes)
        with pytest.raises(ComputerUseError):
            snapshot_macos.build_snapshot(_APP, _req())
        assert snapshot_macos._ELECTRON_STUB_RETRY_AT == {}

        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = windows
        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 2

    def test_a_failed_read_whose_wait_found_a_small_window_records_nothing(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """Only the stub trigger records, so the next small walk still waits once."""
        _stage_window(fakes, children=_SMALL)
        windows = fakes.ax.attrs[(_H_ELEMENT, "AXWindows")]
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        _name_no_window(fakes)
        real = fakes.ax.AXUIElementSetAttributeValue

        def write(elem, key, value):
            if fakes.heap.payload(key) == macos_ffi.AX_MANUAL_ACCESSIBILITY:
                fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = windows
            return real(elem, key, value)

        fakes.ax.AXUIElementSetAttributeValue = _FakeFn(write)

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert snap.elements and snap.elements[0].role == "AXWindow"
        assert snapshot_macos._ELECTRON_STUB_RETRY_AT == {}


class TestTheRecord:
    def test_expired_entries_are_dropped_when_it_is_written(
        self, fakes: _Fakes, clock: ManualClock
    ):
        stale = (_APP.pid + 1, "start-old")
        snapshot_macos._ELECTRON_STUB_RETRY_AT[stale] = clock.monotonic() - 1.0
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())

        assert list(snapshot_macos._ELECTRON_STUB_RETRY_AT) == [(_APP.pid, "start-1")]

    def test_its_sweep_and_write_run_under_its_lock(
        self, fakes: _Fakes, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
    ):
        """Two dispatch workers snapshot two apps at once: one's sweep must not iterate
        the record while the other writes it."""
        held: list[tuple[str, bool]] = []
        lock = snapshot_macos._ELECTRON_STUB_LOCK

        class _Record(dict):
            def items(self):
                held.append(("items", lock.locked()))
                return super().items()

            def pop(self, *args):
                held.append(("pop", lock.locked()))
                return super().pop(*args)

            def __delitem__(self, key):
                held.append(("del", lock.locked()))
                super().__delitem__(key)

            def __setitem__(self, key, value):
                held.append(("set", lock.locked()))
                super().__setitem__(key, value)

        record = _Record({(_APP.pid + 1, "start-old"): clock.monotonic() - 1.0})
        monkeypatch.setattr(snapshot_macos, "_ELECTRON_STUB_RETRY_AT", record)
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())

        assert [name for name, _ in held] in (["items", "pop", "set"], ["items", "del", "set"])
        assert all(locked for _, locked in held), held
        assert list(record) == [(_APP.pid, "start-1")]


def _bundle(root: Path, name: str, *, electron: bool) -> str:
    """Lay out ``<name>.app`` under *root*; return its executable's path."""
    contents = root / f"{name}.app" / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    if electron:
        (contents / "Frameworks" / "Electron Framework.framework").mkdir(parents=True)
    executable = contents / "MacOS" / name
    executable.write_text("", encoding="utf-8")
    return str(executable)


class TestElectronByFramework:
    def test_a_native_apps_small_window_reads_with_no_opt_in(
        self, fakes: _Fakes, clock: ManualClock, tmp_path: Path
    ):
        fakes.proc.paths[_APP.pid] = _bundle(tmp_path, "Native", electron=False)
        window = _stage_window(fakes, children=_SMALL)

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 0
        assert [r.title for r in snap.elements][1:] == ["OK", "Saved"]
        walks = [
            args for args in fakes.calls_named(fakes.ax, _COPY) if args == (window, "AXChildren")
        ]
        assert len(walks) == 1
        assert snapshot_macos._ELECTRON_STUB_RETRY_AT == {}

    def test_an_electron_apps_small_window_still_waits(
        self, fakes: _Fakes, clock: ManualClock, tmp_path: Path
    ):
        fakes.proc.paths[_APP.pid] = _bundle(tmp_path, "Notes", electron=True)
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 1

    def test_an_app_whose_executable_is_unknown_still_waits(
        self, fakes: _Fakes, clock: ManualClock
    ):
        assert _APP.pid not in fakes.proc.paths
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 1

    def test_an_executable_outside_a_bundle_reads_with_no_opt_in(
        self, fakes: _Fakes, clock: ManualClock, tmp_path: Path
    ):
        tool = tmp_path / "bin" / "tool"
        tool.parent.mkdir()
        tool.write_text("", encoding="utf-8")
        fakes.proc.paths[_APP.pid] = str(tool)
        _stage_window(fakes, children=_SMALL)

        snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 0

    def test_a_native_app_whose_window_read_fails_still_waits(
        self, fakes: _Fakes, clock: ManualClock, tmp_path: Path
    ):
        fakes.proc.paths[_APP.pid] = _bundle(tmp_path, "Native", electron=False)
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        _name_no_window(fakes)

        with pytest.raises(ComputerUseError):
            snapshot_macos.build_snapshot(_APP, _req())

        assert _opt_ins(fakes) == 1
