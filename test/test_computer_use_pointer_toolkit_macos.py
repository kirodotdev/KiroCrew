"""A macOS point click into Tk, LibreOffice's VCL or Quartz GDK is refused, not sent.

``app_post`` and ``sky_click`` deliver a click at a point without moving the real
pointer. Tk acts where the real pointer is, VCL drops the event and Quartz GDK brings
its window to the front instead, and each time the result said the click was sent.
``pointer_toolkit_macos`` reads which of them the target has mapped, and the driver
refuses a point gesture into such an app by name with nothing sent. Pinned here:

* which mapped files mark a toolkit, and which near names do not;
* the walk over ``proc_pidinfo(PROC_PIDREGIONPATHINFO)``: region after region from the
  end of the last, first match wins, and every way it cannot finish (no handle, a short
  fill, an exception, no progress, the region bound, the time bound) answers ``None``
  and never raises;
* the driver asks before an ``app_post`` click or drag and a ``sky_click``, never for
  an element click or a ``global`` one, and an ordinary app is still sent the point;
* on a Mac, the kernel fills exactly the struct size the module reads, and the
  walk decodes whole paths of the files this process maps.
"""

from __future__ import annotations

import ctypes
import os
from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    fakes_fixture,
    keys_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew import platform_compat
from kiro_crew.computer_use import apps_macos, macos_driver, macos_skylight
from kiro_crew.computer_use import pointer_toolkit_macos as toolkit
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    ClickRequest,
    DragRequest,
)

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_IDLE_TK = "/Library/Frameworks/Python.framework/Versions/3.12/lib/libtk8.6.dylib"


def _region(start: int, size: int, path: str) -> bytes:
    """One ``proc_regionwithpathinfo`` as the kernel lays it out."""
    raw = bytearray(toolkit.REGION_WITH_PATH_SIZE)
    raw[80:88] = start.to_bytes(8, "little")
    raw[88:96] = size.to_bytes(8, "little")
    encoded = path.encode()
    raw[248 : 248 + len(encoded)] = encoded
    return bytes(raw)


class _Libproc:
    """``proc_pidinfo`` over a list of ``(start, size, path)`` regions."""

    def __init__(self, regions: "list[tuple[int, int, str]]", *, fill: "int | None" = None):
        self.regions = regions
        self.fill = fill
        self.calls: "list[tuple[int, int, int, int]]" = []

    def proc_pidinfo(self, pid: int, flavor: int, address: int, buf: Any, size: int) -> int:
        self.calls.append((pid, flavor, address, size))
        for start, length, path in self.regions:
            if start + length > address:
                data = _region(start, length, path)
                ctypes.memmove(buf, data, len(data))
                return self.fill if self.fill is not None else len(data)
        return 0


def _install(monkeypatch: pytest.MonkeyPatch, lib: object) -> None:
    monkeypatch.setattr(toolkit, "_libproc", lambda: lib)


# ── which files mark a toolkit ──


class TestWhichFilesMarkAToolkit:
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            (_IDLE_TK, toolkit.TOOLKIT_TK),
            ("/opt/py/lib/libtcl9tk9.0.dylib", toolkit.TOOLKIT_TK),
            ("/opt/py/lib-dynload/_tkinter.cpython-312-darwin.so", toolkit.TOOLKIT_TK),
            ("/Library/Frameworks/Tk.framework/Versions/8.6/Tk", toolkit.TOOLKIT_TK),
            (
                "/Applications/LibreOffice.app/Contents/Frameworks/libvclplug_osxlo.dylib",
                toolkit.TOOLKIT_VCL,
            ),
            (
                "/Applications/Gnucash.app/Contents/Resources/lib/libgdk-3.0.dylib",
                toolkit.TOOLKIT_GDK,
            ),
            (
                "/Applications/GIMP-2.10.app/Contents/Resources/lib/libgdk-quartz-2.0.0.dylib",
                toolkit.TOOLKIT_GDK,
            ),
        ],
    )
    def test_a_toolkit_file_is_named(self, path: str, expected: str) -> None:
        assert toolkit.toolkit_of(path) == expected

    @pytest.mark.parametrize(
        "path",
        [
            "/usr/lib/libSystem.B.dylib",
            "/opt/py/lib/libtcl8.6.dylib",
            "/opt/lib/libgdk_pixbuf-2.0.0.dylib",
            "/opt/lib/libgtk-3.0.dylib",
            "/Applications/Tkinter Notes.app/Contents/MacOS/Tkinter Notes",
            "/Users/someone/libtk8/notes.txt",
            "/System/Library/Frameworks/AppKit.framework/Versions/C/AppKit",
            "",
        ],
    )
    def test_a_near_name_is_not(self, path: str) -> None:
        assert toolkit.toolkit_of(path) is None


# ── the walk ──


class TestTheWalk:
    def test_it_walks_from_each_regions_end_and_stops_at_the_first_match(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lib = _Libproc(
            [
                (0x1000, 0x1000, "/opt/app/bin/app"),
                (0x4000, 0x2000, ""),
                (0x8000, 0x1000, _IDLE_TK),
                (0xA000, 0x1000, "/opt/lib/libgdk-3.0.dylib"),
            ]
        )
        _install(monkeypatch, lib)
        assert toolkit.pointer_toolkit(321) == toolkit.TOOLKIT_TK
        assert lib.calls == [
            (321, toolkit.PROC_PIDREGIONPATHINFO, 0, toolkit.REGION_WITH_PATH_SIZE),
            (321, toolkit.PROC_PIDREGIONPATHINFO, 0x2000, toolkit.REGION_WITH_PATH_SIZE),
            (321, toolkit.PROC_PIDREGIONPATHINFO, 0x6000, toolkit.REGION_WITH_PATH_SIZE),
        ]

    def test_an_ordinary_app_reads_to_the_end_and_answers_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lib = _Libproc([(0x1000, 0x1000, "/opt/app/bin/app"), (0x3000, 0x1000, "")])
        _install(monkeypatch, lib)
        assert toolkit.pointer_toolkit(321) is None
        assert len(lib.calls) == 3

    def test_no_handle_answers_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(monkeypatch, None)
        assert toolkit.pointer_toolkit(321) is None

    def test_a_short_fill_answers_none_without_reading_the_path(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A count other than the struct size means the layout did not hold."""
        _install(monkeypatch, _Libproc([(0x1000, 0x1000, _IDLE_TK)], fill=1176))
        assert toolkit.pointer_toolkit(321) is None

    def test_an_exception_answers_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class _Broken:
            def proc_pidinfo(self, *_args: Any) -> int:
                raise OSError("no such process")

        _install(monkeypatch, _Broken())
        assert toolkit.pointer_toolkit(321) is None

    def test_a_region_that_does_not_advance_ends_the_walk(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A kernel that answers the same region again would loop to the bounds."""

        class _Stuck(_Libproc):
            def proc_pidinfo(self, pid: int, flavor: int, address: int, buf: Any, size: int) -> int:
                self.calls.append((pid, flavor, address, size))
                data = _region(0x1000, 0x1000, "/opt/app/bin/app")
                ctypes.memmove(buf, data, len(data))
                return len(data)

        lib = _Stuck([])
        _install(monkeypatch, lib)
        assert toolkit.pointer_toolkit(321) is None
        assert [call[2] for call in lib.calls] == [0, 0x2000]

    def test_the_region_bound_ends_the_walk(self, monkeypatch: pytest.MonkeyPatch) -> None:
        many = [(0x1000 * (i + 1), 0x1000, "") for i in range(20)] + [(0x100000, 0x10, _IDLE_TK)]
        lib = _Libproc(many)
        _install(monkeypatch, lib)
        monkeypatch.setattr(toolkit, "MAX_REGIONS", 5)
        assert toolkit.pointer_toolkit(321) is None
        assert len(lib.calls) == 5

    def test_the_time_bound_ends_the_walk(self, monkeypatch: pytest.MonkeyPatch) -> None:
        lib = _Libproc(
            [(0x1000 * (i + 1), 0x1000, "") for i in range(20)] + [(0x100000, 1, _IDLE_TK)]
        )
        _install(monkeypatch, lib)
        ticks = iter(float(i) * (toolkit.READ_BUDGET_SECS / 3) for i in range(100))
        assert toolkit.pointer_toolkit(321, clock=lambda: next(ticks)) is None
        assert 0 < len(lib.calls) <= 3

    def test_the_refusal_names_the_app_toolkit_method_and_gesture(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(monkeypatch, _Libproc([(0x1000, 0x1000, _IDLE_TK)]))
        assert toolkit.refusal("IDLE", 321, CLICK_METHOD_APP_POST, "drag") == (
            toolkit.ERR_POINTER_TOOLKIT.format(
                app="IDLE", toolkit=toolkit.TOOLKIT_TK, method=CLICK_METHOD_APP_POST, gesture="drag"
            )
        )
        _install(monkeypatch, _Libproc([(0x1000, 0x1000, "/opt/app/bin/app")]))
        assert toolkit.refusal("Notes", 321, CLICK_METHOD_APP_POST, "click") is None


# ── the driver ──


@pytest.fixture
def toolkit_asked(monkeypatch: pytest.MonkeyPatch) -> "list[int]":
    """The target reads as a Tk app; record each pid asked."""
    asked: "list[int]" = []

    def answer(pid: int, **_kwargs: Any) -> str:
        asked.append(pid)
        return toolkit.TOOLKIT_TK

    monkeypatch.setattr(toolkit, "pointer_toolkit", answer)
    monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: (0.0, 0.0, 4000.0, 4000.0))
    monkeypatch.setattr(apps_macos, "window_above_target", lambda *_: apps_macos.PointVerdict(True))
    monkeypatch.setattr(apps_macos, "point_verdict", lambda *_: apps_macos.PointVerdict(True))
    return asked


def _tk_refusal(method: str, gesture: str) -> str:
    return toolkit.ERR_POINTER_TOOLKIT.format(
        app=_APP.name, toolkit=toolkit.TOOLKIT_TK, method=method, gesture=gesture
    )


def _posts(fakes: _Fakes) -> "list[tuple]":
    return fakes.calls_named(fakes.cg, "CGEventPostToPid") + fakes.calls_named(
        fakes.cg, "CGEventPost"
    )


class TestTheDriver:
    def test_an_app_post_click_into_a_tk_app_is_refused_with_nothing_sent(
        self, fakes: _Fakes, toolkit_asked: "list[int]"
    ) -> None:
        result = macos_driver.MacOSBackend().click(
            _APP, None, ClickRequest(method=CLICK_METHOD_APP_POST, point=(10.0, 10.0))
        )
        assert result.ok is False
        assert result.text == _tk_refusal(CLICK_METHOD_APP_POST, "click")
        assert toolkit_asked == [_APP.pid]
        assert _posts(fakes) == []

    def test_an_app_post_drag_into_a_tk_app_is_refused(
        self, fakes: _Fakes, toolkit_asked: "list[int]"
    ) -> None:
        req = DragRequest(start=(10.0, 10.0), end=(60.0, 60.0), method=CLICK_METHOD_APP_POST)
        result = macos_driver.MacOSBackend().drag(_APP, req)
        assert result.text == _tk_refusal(CLICK_METHOD_APP_POST, "drag")
        assert _posts(fakes) == []

    def test_a_sky_click_into_a_tk_app_is_refused_before_any_dispatch(
        self, fakes: _Fakes, toolkit_asked: "list[int]", monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sent: "list[dict]" = []
        monkeypatch.setattr(macos_skylight, "sky_click", lambda **kwargs: sent.append(kwargs))
        result = macos_driver.MacOSBackend().click(
            _APP, None, ClickRequest(method=CLICK_METHOD_SKY_CLICK, point=(10.0, 10.0))
        )
        assert result.text == _tk_refusal(CLICK_METHOD_SKY_CLICK, "click")
        assert sent == []

    def test_a_global_click_is_not_asked(self, fakes: _Fakes, toolkit_asked: "list[int]") -> None:
        """A real-pointer click is what such a toolkit takes; the model named it."""
        result = macos_driver.MacOSBackend().click(
            _APP, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(10.0, 10.0))
        )
        assert result.ok is True
        assert toolkit_asked == []

    def test_an_element_click_is_not_asked(
        self, fakes: _Fakes, toolkit_asked: "list[int]", monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = macos_driver.MacOSBackend()
        monkeypatch.setattr(
            backend, "_click_accessibility", lambda *_a, **_k: macos_driver.DriverResult(ok=True)
        )
        result = backend.click(_APP, None, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
        assert result.ok is True
        assert toolkit_asked == []

    @pytest.mark.usefixtures("keys")
    def test_an_ordinary_app_is_sent_the_point(
        self, fakes: _Fakes, toolkit_asked: "list[int]", monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(toolkit, "pointer_toolkit", lambda *_a, **_k: None)
        result = macos_driver.MacOSBackend().click(
            _APP, None, ClickRequest(method=CLICK_METHOD_APP_POST, point=(10.0, 10.0))
        )
        assert result.ok is True
        assert fakes.calls_named(fakes.cg, "CGEventPostToPid")


# ── the real kernel ──


@pytest.mark.skipif(not platform_compat.IS_MACOS, reason="reads this process's own map")
def test_the_kernel_fills_exactly_the_struct_this_module_reads() -> None:
    lib = platform_compat._darwin_libproc_handle()
    assert lib is not None
    buf = ctypes.create_string_buffer(toolkit.REGION_WITH_PATH_SIZE)
    filled = lib.proc_pidinfo(
        os.getpid(), toolkit.PROC_PIDREGIONPATHINFO, 0, buf, toolkit.REGION_WITH_PATH_SIZE
    )
    assert filled == toolkit.REGION_WITH_PATH_SIZE
    assert int.from_bytes(buf.raw[88:96], "little") > 0


@pytest.mark.skipif(not platform_compat.IS_MACOS, reason="reads this process's own map")
def test_the_walk_decodes_whole_paths_from_the_real_kernel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every path the walk hands on is absolute, and this process maps real files."""
    seen: "list[str]" = []
    monkeypatch.setattr(toolkit, "toolkit_of", lambda path: seen.append(path))
    assert toolkit.pointer_toolkit(os.getpid()) is None
    assert seen, "the walk decoded no mapped file of this process"
    assert all(path.startswith("/") for path in seen), seen[:5]
    assert any(os.path.isfile(path) for path in seen), seen[:5]
