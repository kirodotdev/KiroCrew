"""The rules that keep a Windows capture from hurting, or waiting on, the window it reads.

* A layered window (``WS_EX_LAYERED``) is never asked to paint: ``PrintWindow`` on
  one can end the process that owns it.
* A window whose ``WM_NULL`` probe times out is never asked to paint either:
  ``PrintWindow`` would wait on its thread.
* A capture is bounded: ``PrintWindow`` waits for the window to paint, so a window
  whose thread hangs held the whole observation, and with it a dispatch worker.

Runs on every platform. The native reads are fakes, ``_capture_window_bitmap`` is
replaced, and the deadline is decided through ``capture_bound._wait_done``, so no
window is captured and no test waits on the clock.
"""

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import threading
from typing import Iterator

import pytest

from kiro_crew.computer_use import capture_bound
from kiro_crew.computer_use import capture_windows as C
from kiro_crew.computer_use import stuck_windows, windows_ffi
from kiro_crew.computer_use.types import (
    OMITTED_CAPTURE_FAILED,
    OMITTED_LAYERED,
    AppRef,
    Snapshot,
)
from kiro_crew.testing.wait import default_timeout

_HUNG = 0x10
_OTHER = 0x20
_HUNG_BITMAP = f"bitmap {_HUNG:#x}"


def _snap(window_id: int = _HUNG) -> Snapshot:
    app = AppRef(name="app", pid=1, bundle_id="app.exe", window_id=window_id, window_title="T")
    return Snapshot(app=app, elements=(), captured_at=1.0)


def _assert_dropped(snap: Snapshot, out: Snapshot, code: str) -> None:
    """*out* is *snap* with no image and *code* as the one stamped reason."""
    assert out.image_omitted == code
    assert out.image_jpeg == b"" and out.image_path == ""
    for f in dataclasses.fields(Snapshot):
        if f.name != "image_omitted":
            assert getattr(out, f.name) == getattr(snap, f.name), f.name


class _Gdi:
    """Records every capture asked of a window and every GDI+ bitmap disposed."""

    def __init__(self) -> None:
        self.captured: list[int] = []
        self.disposed: list[object] = []
        self._changed = threading.Condition()

    def GdipDisposeImage(self, bitmap: object) -> int:  # noqa: N802 - the native name
        with self._changed:
            self.disposed.append(bitmap)
            self._changed.notify_all()
        return 0

    def wait_disposed(self, bitmap: object, count: int = 1) -> bool:
        with self._changed:
            return self._changed.wait_for(
                lambda: self.disposed.count(bitmap) >= count, default_timeout()
            )


@pytest.fixture
def gdi(monkeypatch) -> _Gdi:
    """Everything around the capture faked: no window is minimized or layered, every
    window answers the probe, the capture of each window records itself and returns a
    bitmap, the encode and the
    spool succeed. A capture expected in time waits under the lost-run bound rather
    than the 5 s production deadline, so a slow runner cannot turn it into a drop."""
    fake = _Gdi()

    def capture(hwnd: int) -> "tuple[object, int, int]":
        fake.captured.append(hwnd)
        return (f"bitmap {hwnd:#x}", 100, 50)

    monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", contextlib.nullcontext)
    monkeypatch.setattr(windows_ffi, "window_is_minimized", lambda h: False)
    monkeypatch.setattr(windows_ffi, "window_is_layered", lambda h: False)
    monkeypatch.setattr(windows_ffi, "window_responds", lambda h: True)
    monkeypatch.setattr(C, "_capture_window_bitmap", capture)
    monkeypatch.setattr(C, "_encode_jpeg", lambda b, w, h, **k: (b"JPEG", 64, 32))
    monkeypatch.setattr(C, "persist_jpeg", lambda raw: "/tmp/s.jpeg")
    monkeypatch.setattr(C, "_gdi_libraries", lambda: (object(), object(), fake))
    monkeypatch.setattr(capture_bound, "CAPTURE_DEADLINE_SECS", default_timeout())
    return fake


class TestALayeredWindowIsNeverAskedToPaint:
    def test_the_tree_comes_back_with_the_layered_note_and_no_capture(
        self, monkeypatch, gdi
    ) -> None:
        monkeypatch.setattr(windows_ffi, "window_is_layered", lambda h: True)
        snap = _snap()
        _assert_dropped(snap, C.capture_snapshot_image(snap), OMITTED_LAYERED)
        assert gdi.captured == [], "PrintWindow was asked of a layered window"

    def test_an_unreadable_style_refuses_the_capture_too(self, monkeypatch, gdi) -> None:
        """A wrong "not layered" costs the user their app, so the probe fails closed,
        unlike the minimized probe, which only costs a wasted capture."""

        def unreadable(hwnd: int) -> bool:
            raise OSError("GetWindowLongW(GWL_EXSTYLE) failed (GetLastError=1400)")

        monkeypatch.setattr(windows_ffi, "window_is_layered", unreadable)
        snap = _snap()
        _assert_dropped(snap, C.capture_snapshot_image(snap), OMITTED_CAPTURE_FAILED)
        assert gdi.captured == []

    def test_a_window_without_the_style_still_captures(self, gdi) -> None:
        out = C.capture_snapshot_image(_snap())
        assert out.image_jpeg == b"JPEG" and out.image_omitted == ""
        assert gdi.captured == [_HUNG]


class TestAWindowThatDoesNotAnswerIsNeverAskedToPaint:
    def test_the_tree_comes_back_with_the_capture_failed_note_and_no_capture(
        self, monkeypatch, gdi
    ) -> None:
        probed: list[tuple[int, str]] = []

        def responds(hwnd: int) -> bool:
            probed.append((hwnd, threading.current_thread().name))
            return False

        monkeypatch.setattr(windows_ffi, "window_responds", responds)
        snap = _snap()
        _assert_dropped(snap, C.capture_snapshot_image(snap), OMITTED_CAPTURE_FAILED)
        assert gdi.captured == [], "PrintWindow was asked of a window that did not answer"
        # Probed on the capture worker, under the capture's own gate entry and deadline.
        assert [hwnd for hwnd, _ in probed] == [_HUNG]
        assert probed[0][1].startswith(capture_bound.THREAD_NAME_PREFIX)
        assert _HUNG not in stuck_windows._held

    def test_a_window_that_answers_is_captured(self, monkeypatch, gdi) -> None:
        probed: list[int] = []
        monkeypatch.setattr(windows_ffi, "window_responds", lambda h: probed.append(h) or True)
        assert C.capture_snapshot_image(_snap()).image_jpeg == b"JPEG"
        assert probed == [_HUNG] and gdi.captured == [_HUNG]


class TestTheLayeredRead:
    """``windows_ffi.window_is_layered`` over a fake ``GetWindowLongW``."""

    @staticmethod
    def _user32(monkeypatch, *, style: int, last_error: int = 0) -> "list[tuple[int, int]]":
        asked: list[tuple[int, int]] = []

        class _User32:
            @staticmethod
            def GetWindowLongW(hwnd, index):  # noqa: N802 - the native name
                asked.append((int(hwnd.value), index))
                return style

        monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"user32": _User32()})
        monkeypatch.setattr(windows_ffi._ct, "set_last_error", lambda code: None, raising=False)
        monkeypatch.setattr(windows_ffi._ct, "get_last_error", lambda: last_error, raising=False)
        return asked

    def test_it_reads_the_extended_style_of_that_window(self, monkeypatch) -> None:
        asked = self._user32(monkeypatch, style=windows_ffi.WS_EX_LAYERED)
        assert windows_ffi.window_is_layered(0x1234) is True
        assert asked == [(0x1234, windows_ffi.GWL_EXSTYLE)]
        assert windows_ffi.GWL_EXSTYLE == -20
        assert windows_ffi.WS_EX_LAYERED == 0x00080000

    @pytest.mark.parametrize(
        ("style", "layered"),
        [
            (0x00080000 | 0x08000000 | 0x00000080, True),  # layered, no-activate, tool
            (0x00000100, False),  # WS_EX_WINDOWEDGE alone
            (-(2**31) | 0x00080000, True),  # a style LONG that reads back negative
            (0, False),  # no extended style, and the read succeeded
        ],
    )
    def test_only_the_layered_bit_decides(self, monkeypatch, style: int, layered: bool) -> None:
        self._user32(monkeypatch, style=style)
        assert windows_ffi.window_is_layered(0x10) is layered

    def test_a_failed_read_raises_rather_than_answering_no(self, monkeypatch) -> None:
        """``GetWindowLongW`` answers 0 for a failed read too; only the last error
        tells it from a window with no extended style."""
        self._user32(monkeypatch, style=0, last_error=1400)
        with pytest.raises(OSError):
            windows_ffi.window_is_layered(0x10)

    def test_the_read_is_bound_with_an_explicit_signature(self) -> None:
        rows = [row for row in windows_ffi._FN_SPECS if row[1] == "GetWindowLongW"]
        assert rows == [
            ("user32", "GetWindowLongW", ctypes.c_long, [ctypes.c_void_p, ctypes.c_int])
        ]


class _HungCapture:
    """A capture of ``_HUNG`` that blocks until released; any other window returns."""

    def __init__(self, gdi: _Gdi) -> None:
        self.release = threading.Event()
        self.threads: list[str] = []
        self.starts = 0
        self._started = threading.Condition()
        self._gdi = gdi

    def __call__(self, hwnd: int) -> "tuple[object, int, int]":
        self.threads.append(threading.current_thread().name)
        self._gdi.captured.append(hwnd)
        if hwnd == _HUNG:
            with self._started:
                self.starts += 1
                self._started.notify_all()
            assert self.release.wait(default_timeout()), "the test never released its capture"
        return (f"bitmap {hwnd:#x}", 100, 50)

    def wait_started(self, count: int) -> bool:
        with self._started:
            return self._started.wait_for(lambda: self.starts >= count, default_timeout())


@pytest.fixture
def hung(monkeypatch, gdi) -> Iterator[_HungCapture]:
    """``_HUNG``'s capture blocks, and each of its deadlines passes once it is running.

    Each wait on a ``_HUNG`` deadline waits for one more capture of it to start, so a
    capture that is submitted is always seen running before it is given up on, and a
    retry that reached the window would show in ``captured``.
    """
    capture = _HungCapture(gdi)
    monkeypatch.setattr(C, "_capture_window_bitmap", capture)
    waits = [0]

    def deadline_passes_once_started(key: int, done: threading.Event, timeout: float) -> bool:
        if key != _HUNG:
            return done.wait(default_timeout())
        waits[0] += 1
        assert capture.wait_started(waits[0]), "the hung capture never started"
        return False

    monkeypatch.setattr(capture_bound, "_wait_done", deadline_passes_once_started)
    try:
        yield capture
    finally:
        capture.release.set()
        # Each late capture disposes its bitmap through this test's fake, so the
        # fakes stay installed until every one has.
        assert gdi.wait_disposed(_HUNG_BITMAP, capture.starts), "the late GDI+ bitmap leaked"


def _capture_bounded(snap: Snapshot) -> Snapshot:
    """``capture_snapshot_image`` on a helper thread, waited for under the lost-run bound.

    Without the capture deadline the call never returns, and the test must fail
    rather than hang its worker.
    """
    out: list[Snapshot] = []
    thread = threading.Thread(target=lambda: out.append(C.capture_snapshot_image(snap)))
    thread.start()
    thread.join(default_timeout())
    assert out, "the observation waited on a window that never painted"
    return out[0]


class TestAHungWindowStillReturnsItsTree:
    def test_the_tree_comes_back_with_the_capture_failed_note(self, hung, gdi) -> None:
        snap = _snap()
        _assert_dropped(snap, _capture_bounded(snap), OMITTED_CAPTURE_FAILED)
        assert gdi.captured == [_HUNG]

    def test_a_retry_does_not_ask_the_hung_window_again(self, hung, gdi) -> None:
        _capture_bounded(_snap())
        snap = _snap()
        _assert_dropped(snap, _capture_bounded(snap), OMITTED_CAPTURE_FAILED)
        assert gdi.captured == [_HUNG], "a retry asked the hung window to paint again"

    def test_another_window_still_captures(self, hung, gdi) -> None:
        _capture_bounded(_snap())
        out = _capture_bounded(_snap(_OTHER))
        assert out.image_jpeg == b"JPEG" and out.image_omitted == ""
        assert gdi.disposed == [f"bitmap {_OTHER:#x}"]

    def test_the_late_bitmap_is_disposed_once_the_window_answers(self, hung, gdi) -> None:
        _capture_bounded(_snap())
        assert gdi.disposed == []
        hung.release.set()
        assert gdi.wait_disposed(_HUNG_BITMAP), "the late GDI+ bitmap leaked"
        assert gdi.disposed == [_HUNG_BITMAP]
        assert _HUNG not in stuck_windows._held

    def test_the_capture_enters_the_dpi_scope_on_its_own_worker(self, monkeypatch, gdi) -> None:
        """The awareness is per thread. A capture on a worker that never entered
        the walk's scope would crop a differently measured rectangle."""
        scoped: list[str] = []
        ran: list[str] = []

        @contextlib.contextmanager
        def scope() -> Iterator[None]:
            scoped.append(threading.current_thread().name)
            yield

        def capture(hwnd: int) -> "tuple[object, int, int]":
            ran.append(threading.current_thread().name)
            return ("bitmap", 100, 50)

        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", scope)
        monkeypatch.setattr(C, "_capture_window_bitmap", capture)
        assert _capture_bounded(_snap(_OTHER)).image_jpeg == b"JPEG"
        assert ran and scoped == ran
        assert ran[0] != threading.current_thread().name
