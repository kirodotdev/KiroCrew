"""A Windows walk or lookup never starts in a window that does not answer.

Two checks run before the first UI Automation call into a window, both in
``snapshot_windows._answering``:

* ``windows_ffi.window_responds`` sends the window one ``WM_NULL`` through
  ``SendMessageTimeoutW`` with ``SMTO_ABORTIFHUNG``, bounded by the UI Automation
  connection timeout, and only a zero return that got no answer (timed out, or cut
  short for a thread the system counts as hung) refuses the call as not responding;
* the window's :mod:`stuck_windows` entry is held for the whole call, so a retry into a
  window an earlier call is still stuck in is refused at once instead of parking a
  second worker on the same thread.

Runs on every platform: ``user32`` and every UI Automation call are fakes, the gate's
threshold is driven by a manual clock, and the one call that "hangs" blocks on an
``Event`` the test releases, so every wait is bounded by ``default_timeout``. The one
exception is :class:`TestTheRealProbe`, which runs on Windows only and sends the probe
through the real ``user32`` to a window the test itself owns.
"""

from __future__ import annotations

import ast
import contextlib
import ctypes
import inspect
import logging
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import (
    capture_windows,
    point_hit_windows,
    snapshot_windows,
    stuck_windows,
    windows_ffi,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    AppRef,
    ClickRequest,
    ElementRec,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout

_HWND = 0x3C0
_APP = AppRef(name="calc", pid=7, bundle_id="calc.exe", window_id=_HWND, window_title="Calc")
_REQ = SnapshotRequest(max_nodes=50, max_depth=5, text_limit=40, want_image=False)
_REC = ElementRec(index=0, role="Button", title="Seven", walk_position=0)
_BUTTON = 50000
_NOT_RESPONDING = stuck_windows.ERR_NOT_RESPONDING.format(app="calc.exe")


#: What the thread's last error holds before a probe: the timeout an earlier call left.
#: A probe that read it without resetting it would see a timeout that never happened.
_STALE_LAST_ERROR = 1460


class _User32:
    """``SendMessageTimeoutW`` that records each call and answers *answer*.

    It also keeps the calling thread's last error, read and reset through the patched
    ``ctypes`` pair. The send leaves *error* there when it is set, and leaves the slot
    alone when it is ``None``, as a failure that does not call ``SetLastError`` does.
    """

    def __init__(self, answer: int) -> None:
        self.answer = answer
        self.error: int | None = None
        self.last_error = _STALE_LAST_ERROR
        self.sent: list[tuple[Any, ...]] = []
        self.last_error_at_send: list[int] = []

    def set_last_error(self, code: int) -> int:
        previous, self.last_error = self.last_error, code
        return previous

    def get_last_error(self) -> int:
        return self.last_error

    def SendMessageTimeoutW(self, hwnd, msg, wparam, lparam, flags, timeout, out):  # noqa: N802
        self.sent.append((int(hwnd.value), msg, wparam, lparam, flags, timeout))
        self.last_error_at_send.append(self.last_error)
        if self.error is not None:
            self.last_error = self.error
        return self.answer


@pytest.fixture
def user32(monkeypatch) -> _User32:
    fake = _User32(answer=1)
    monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"user32": fake})
    monkeypatch.setattr(windows_ffi._ct, "set_last_error", fake.set_last_error, raising=False)
    monkeypatch.setattr(windows_ffi._ct, "get_last_error", fake.get_last_error, raising=False)
    return fake


def _probe_log(caplog) -> list[str]:
    """What the probe logged: every line it writes names ``WM_NULL``."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == windows_ffi.logger.name and "WM_NULL" in record.getMessage()
    ]


class TestTheProbe:
    def test_it_sends_one_wm_null_that_aborts_on_a_hung_thread(self, user32) -> None:
        assert windows_ffi.window_responds(_HWND) is True
        assert user32.sent == [
            (
                _HWND,
                windows_ffi.WM_NULL,
                0,
                0,
                windows_ffi.SMTO_ABORTIFHUNG | windows_ffi.SMTO_BLOCK,
                windows_ffi.RESPONSE_PROBE_MS,
            )
        ]
        assert (
            windows_ffi.WM_NULL,
            windows_ffi.SMTO_BLOCK,
            windows_ffi.SMTO_ABORTIFHUNG,
            windows_ffi.ERROR_TIMEOUT,
        ) == (0, 1, 2, 1460)

    def test_its_bound_is_the_uia_connection_timeout(self) -> None:
        """So the probe refuses no window that answers within the client's connection
        timeout, except one the system already counts as hung, for which
        ``SMTO_ABORTIFHUNG`` returns at once."""
        assert windows_ffi.RESPONSE_PROBE_MS == windows_ffi.UIA_CONNECTION_TIMEOUT_MS

    def test_a_caller_may_pass_its_own_bound_and_the_checks_before_a_call_wait_the_default(
        self, user32, monkeypatch
    ) -> None:
        """The live stream's check passes a shorter bound; the checks before a walk or
        lookup and before ``PrintWindow`` pass none and still wait 2 s."""
        monkeypatch.setattr(windows_ffi, "window_is_live", lambda h: True)
        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", contextlib.nullcontext)
        monkeypatch.setattr(capture_windows, "_capture_window_bitmap", lambda h: None)
        answered = windows_ffi.window_responds(
            _HWND, timeout_ms=250  # flake-ok: a bound the fake records; nothing waits on it
        )
        assert answered is True
        with snapshot_windows._answering(_APP):
            pass
        assert capture_windows._capture_in_scope(_HWND) is None
        assert [sent[-1] for sent in user32.sent] == [250, 2000, 2000]
        assert windows_ffi.RESPONSE_PROBE_MS == 2000

    def test_the_last_error_is_reset_before_the_send(self, user32) -> None:
        """``SendMessageTimeoutW`` does not always set the last error when it fails, so
        an unreset slot can still hold an earlier call's code."""
        windows_ffi.window_responds(_HWND)
        assert user32.last_error_at_send == [0]

    @pytest.mark.parametrize(
        ("error", "logged", "responds"),
        [
            pytest.param(1460, 1460, False, id="timed-out"),
            pytest.param(None, 0, False, id="hung-thread-cut-short"),
            pytest.param(5, 5, True, id="blocked-by-uipi"),
            pytest.param(1400, 1400, True, id="handle-died"),
        ],
    )
    def test_only_a_zero_return_that_got_no_answer_is_not_responding(
        self, user32, caplog, error, logged, responds
    ) -> None:
        """A send that waited out its bound leaves 1460. One that ``SMTO_ABORTIFHUNG``
        cut short, for a thread the system counts as hung, sets no error, so the slot
        still reads the 0 it was reset to: measured on a Windows host from about five
        seconds into a hang. Any other failure goes on to the call, which the client
        timeouts or the capture deadline bound, and which fails with its own text."""
        user32.answer, user32.error = 0, error
        caplog.set_level(logging.DEBUG, logger=windows_ffi.logger.name)
        assert windows_ffi.window_responds(_HWND) is responds
        assert [f"GetLastError={logged}" in line for line in _probe_log(caplog)] == [True]

    def test_a_reply_answers_whatever_the_last_error_reads(self, user32, caplog) -> None:
        """A send that succeeds leaves the last error unspecified."""
        user32.answer, user32.error = 1, 1460
        caplog.set_level(logging.DEBUG, logger=windows_ffi.logger.name)
        assert windows_ffi.window_responds(_HWND) is True
        assert _probe_log(caplog) == []

    def test_the_call_is_bound_with_an_explicit_signature(self) -> None:
        rows = [row for row in windows_ffi._FN_SPECS if row[1] == "SendMessageTimeoutW"]
        assert rows == [
            (
                "user32",
                "SendMessageTimeoutW",
                wintypes.LPARAM,
                [
                    ctypes.c_void_p,
                    wintypes.UINT,
                    wintypes.WPARAM,
                    wintypes.LPARAM,
                    wintypes.UINT,
                    wintypes.UINT,
                    ctypes.POINTER(ctypes.c_size_t),
                ],
            )
        ]


class _Window:
    """A one-button window behind every UI Automation seam the walk and lookup use."""

    def __init__(self, monkeypatch, *, responds: bool = True) -> None:
        self.responds = responds
        self.probed: list[int] = []
        self.resolved: list[int] = []
        self.on_resolve: Callable[[int], None] = lambda call: None
        self.pressed: list[object] = []
        walk = windows_ffi.WalkResult(elements=["E0"], parents=[None], places=[(0,)])

        def window_responds(hwnd: int) -> bool:
            self.probed.append(hwnd)
            return self.responds

        def element_from_hwnd(hwnd: int) -> str:
            self.resolved.append(hwnd)
            self.on_resolve(len(self.resolved))
            return "ROOT"

        def fake_walk(*args: Any, stop: Any = None, **kwargs: Any) -> Any:
            for element in walk.elements:
                if stop is not None and stop(element):
                    break
            return walk

        def press(element: object) -> int:
            self.pressed.append(element)
            return windows_ffi.S_OK

        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", contextlib.nullcontext)
        monkeypatch.setattr(windows_ffi, "window_is_live", lambda h: True)
        monkeypatch.setattr(windows_ffi, "window_responds", window_responds)
        monkeypatch.setattr(windows_ffi, "window_bounds", lambda h: (0.0, 0.0, 300.0, 200.0))
        monkeypatch.setattr(windows_ffi, "window_text", lambda h: "Calc")
        monkeypatch.setattr(windows_ffi, "element_from_hwnd", element_from_hwnd)
        monkeypatch.setattr(windows_ffi, "create_cache_request", lambda **k: "CACHE")
        monkeypatch.setattr(windows_ffi, "walk_bounded", fake_walk)
        monkeypatch.setattr(windows_ffi, "owned", lambda p: contextlib.nullcontext(p))
        monkeypatch.setattr(
            windows_ffi,
            "cached_prop",
            lambda e, pid: _BUTTON if pid == windows_ffi.UIA_ControlTypePropertyId else "Seven",
        )
        monkeypatch.setattr(snapshot_windows, "_secure_for_role", lambda e, r: False)
        monkeypatch.setattr(windows_ffi, "add_ref", lambda p: None)
        monkeypatch.setattr(windows_ffi, "release", lambda p: None)
        monkeypatch.setattr(windows_ffi, "release_all", lambda ps: None)
        monkeypatch.setattr(windows_ffi, "invoke_element", press)


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    clock = ManualClock(monotonic_start=50.0)
    clock.install(monkeypatch, stuck_windows)
    return clock


class TestAWindowThatDoesNotAnswerIsNeverWalked:
    def test_a_snapshot_is_refused_before_the_first_uia_call_and_so_is_the_retry(
        self, monkeypatch
    ) -> None:
        window = _Window(monkeypatch, responds=False)
        for _ in range(2):
            result = WindowsBackend().snapshot(_APP, _REQ)
            assert result.ok is False
            assert result.text == _NOT_RESPONDING
        assert window.probed == [_HWND, _HWND]
        assert window.resolved == [], "a UIA call reached a window that did not answer"
        assert _HWND not in stuck_windows._held, "a refused call left its entry held"

    def test_a_lookup_is_refused_before_anything_is_sent(self, monkeypatch) -> None:
        window = _Window(monkeypatch, responds=False)
        req = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
        for _ in range(2):
            result = WindowsBackend().click(_APP, _REC, req)
            assert result.ok is False
            assert result.text == _NOT_RESPONDING
        assert window.resolved == [] and window.pressed == []

    def test_a_window_that_answers_is_walked_and_pressed(self, monkeypatch) -> None:
        window = _Window(monkeypatch)
        snap = WindowsBackend().snapshot(_APP, _REQ)
        assert snap.ok is True and snap.snapshot is not None
        assert [e.title for e in snap.snapshot.elements] == ["Seven"]
        pressed = WindowsBackend().click(
            _APP, _REC, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
        )
        assert pressed.ok is True, pressed.text
        assert window.probed == [_HWND, _HWND]
        assert window.resolved == [_HWND, _HWND]
        assert window.pressed == ["E0"]
        assert _HWND not in stuck_windows._held, "a finished call left its entry held"

    def test_a_gone_window_is_refused_as_gone_without_a_probe(self, monkeypatch) -> None:
        window = _Window(monkeypatch)
        monkeypatch.setattr(windows_ffi, "window_is_live", lambda h: False)
        result = WindowsBackend().snapshot(_APP, _REQ)
        assert result.ok is False and "no longer on screen" in result.text
        assert window.probed == []


class TestARetryIntoAStuckCallIsRefusedAtOnce:
    """A window that answers ``WM_NULL`` can still hold a UIA call (a provider stuck
    on another of its threads), so the gate is the second check."""

    @staticmethod
    @contextmanager
    def _first_call_stuck(window: _Window) -> Iterator[threading.Event]:
        """Start a snapshot on a worker that blocks inside its first ``ElementFromHandle``."""
        inside = threading.Event()
        release = threading.Event()
        results: list[Any] = []

        def resolve(call: int) -> None:
            if call == 1:
                inside.set()
                assert release.wait(default_timeout()), "the test never released the call"

        window.on_resolve = resolve
        worker = threading.Thread(
            target=lambda: results.append(WindowsBackend().snapshot(_APP, _REQ))
        )
        worker.start()
        try:
            assert inside.wait(default_timeout()), "the first walk never reached the window"
            yield release
        finally:
            release.set()
            worker.join(default_timeout())
        assert not worker.is_alive()
        assert results and results[0].ok is True, "the stuck call itself was refused"

    def test_past_the_threshold_the_retry_is_refused_without_a_uia_call(
        self, monkeypatch, clock
    ) -> None:
        window = _Window(monkeypatch)
        with self._first_call_stuck(window):
            clock.advance(stuck_windows.STUCK_AFTER_SECS)
            retry = WindowsBackend().snapshot(_APP, _REQ)
            assert retry.ok is False
            assert retry.text == _NOT_RESPONDING
            assert window.resolved == [_HWND], "the retry asked the stuck window again"
            press = WindowsBackend().click(
                _APP, _REC, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
            )
            assert press.text == _NOT_RESPONDING and window.pressed == []
        # Once the stuck call returns, the window takes calls again: no cooldown.
        assert WindowsBackend().snapshot(_APP, _REQ).ok is True

    def test_before_the_threshold_a_concurrent_call_is_admitted(self, monkeypatch, clock) -> None:
        window = _Window(monkeypatch)
        with self._first_call_stuck(window):
            clock.advance(stuck_windows.STUCK_AFTER_SECS / 2)
            assert WindowsBackend().snapshot(_APP, _REQ).ok is True
            assert window.resolved == [_HWND, _HWND]


def _entered(lookup: Any) -> None:
    with lookup:
        pass


#: Every public entry that reaches a window through UI Automation, and how it is called.
_ENTRIES: "dict[str, Callable[[], Any]]" = {
    "snapshot_windows.build_snapshot": lambda: snapshot_windows.build_snapshot(_APP, _REQ),
    "snapshot_windows.refresh_fingerprints": (
        lambda: snapshot_windows.refresh_fingerprints(_APP, _REQ)
    ),
    "snapshot_windows.addressed": lambda: _entered(snapshot_windows.addressed(_APP, _REC, _REQ)),
    "snapshot_windows.addressed_chain": (
        lambda: _entered(snapshot_windows.addressed_chain(_APP, _REC, _REQ))
    ),
    "point_hit_windows.hit": lambda: point_hit_windows.hit(
        _APP, (10.0, 10.0), origin=(0.0, 0.0, 300.0, 200.0)
    ),
}
#: The public entries that take a window but run only inside a lookup above, whose checks
#: they rely on: the driver calls them on the element ``addressed`` yielded.
_INSIDE_A_LOOKUP = {"point_hit_windows.confirm", "snapshot_windows.secure_refusal"}


class TestNoPublicEntryReachesAWindowThatDoesNotAnswer:
    @pytest.mark.parametrize("name", sorted(_ENTRIES))
    def test_it_is_refused_before_the_first_uia_call(self, monkeypatch, name: str) -> None:
        window = _Window(monkeypatch, responds=False)

        def no_uia_call(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("a UI Automation call reached a window that did not answer")

        monkeypatch.setattr(windows_ffi, "vcall", no_uia_call)
        monkeypatch.setattr(windows_ffi, "held_automation", no_uia_call)
        with pytest.raises(stuck_windows.WindowNotResponding) as refused:
            _ENTRIES[name]()
        assert str(refused.value) == _NOT_RESPONDING
        assert window.probed == [_HWND]
        assert window.resolved == []
        assert _HWND not in stuck_windows._held, "a refused call left its entry held"

    def test_every_public_entry_that_takes_a_window_is_listed(self) -> None:
        """A new entry is listed above, or named as one that runs inside a lookup."""
        taking_a_window = {
            f"{module.__name__.rsplit('.', 1)[-1]}.{name}"
            for module in (snapshot_windows, point_hit_windows)
            for name in module.__all__
            if inspect.isfunction(getattr(module, name))
            and next(iter(inspect.signature(getattr(module, name)).parameters), "") == "app"
        }
        assert taking_a_window == set(_ENTRIES) | _INSIDE_A_LOOKUP


_SRC = Path(snapshot_windows.__file__).resolve().parents[1]
#: Where the probe may be called: the checks before a walk or lookup, before a
#: ``PrintWindow`` and before a live frame, as (module, enclosing function).
_PROBE_CALLERS = {
    ("computer_use/snapshot_windows.py", "_answering"),
    ("computer_use/capture_windows.py", "_capture_in_scope"),
    ("computer_use/live_capture_windows.py", "live_frame"),
}


def _probe_calls(path: Path, root: Path) -> "set[tuple[str, str]]":
    """Each ``window_responds`` call in *path*, as (module under *root*, enclosing function)."""
    found: set[tuple[str, str]] = set()
    module = path.relative_to(root).as_posix()

    def visit(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = function
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = child.name
            if isinstance(child, ast.Call):
                callee = child.func
                name = callee.attr if isinstance(callee, ast.Attribute) else None
                if isinstance(callee, ast.Name):
                    name = callee.id
                if name == "window_responds":
                    found.add((module, function))
            visit(child, inner)

    visit(ast.parse(path.read_text(encoding="utf-8")), "")
    return found


class TestTheProbeIsACheckBeforeACallOnly:
    """A reply says the thread read one message, not that an earlier call did anything,
    so no action path may read it as its Effect or as evidence that it landed."""

    def test_its_only_callers_are_the_checks_before_a_call(self) -> None:
        calls: set[tuple[str, str]] = set()
        for path in sorted((_SRC / "computer_use").rglob("*.py")):
            calls |= _probe_calls(path, _SRC)
        assert calls == _PROBE_CALLERS

    def test_the_scan_sees_a_call_and_not_a_mention(self, tmp_path: Path) -> None:
        probe = tmp_path / "probe.py"
        probe.write_text(
            'def act():\n    """window_responds is named here only."""\n'
            "    return windows_ffi.window_responds(1)\n\n\n"
            "def bare():\n    return window_responds(2)\n",
            encoding="utf-8",
        )
        assert _probe_calls(probe, tmp_path) == {("probe.py", "act"), ("probe.py", "bare")}


# ── The real probe, on Windows only ──────────────────────────────────────────

#: ``HWND_MESSAGE``: the parent that makes a window message-only, so it is never shown
#: and never listed among the desktop's top-level windows.
_HWND_MESSAGE = -3
_WM_QUIT = 0x0012
_PM_NOREMOVE = 0x0000
#: How far past its bound the probe of a silent thread may return: the runner's
#: scheduling, never a wait of the probe's own.
_PROBE_SLACK_SECS = 1.0
#: How far short of its bound the probe may read as returning. Windows timers run on a
#: 15.6 ms tick, and ``time.monotonic`` reads at that tick before Python 3.13, so this
#: is three ticks.
_TIMER_MARGIN_SECS = 0.05


class _SilentWindow:
    """A message-only window whose thread stops reading messages until :meth:`pump`.

    The thread creates the window, reads its queue once, then blocks on an ``Event``.
    ``Event.wait`` retrieves no message, so a message sent to the window waits, as it
    does for an app whose UI thread has just become busy. The one ``PeekMessageW`` is
    that app's last read: the system counts a thread as hung only past five seconds
    without one, so ``SMTO_ABORTIFHUNG`` does not return before the bound. Once pumped,
    the thread runs ``GetMessageW`` until :meth:`stop` posts ``WM_QUIT``, then destroys
    the window on the thread that created it.

    ``user32`` is loaded afresh here: ``WinDLL`` returns a new object per call, so the
    ``argtypes`` set below never reach the driver's own bound copy.
    """

    def __init__(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        user32.CreateWindowExW.restype = ctypes.c_void_p
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DestroyWindow.argtypes = [ctypes.c_void_p]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.DispatchMessageW.restype = wintypes.LPARAM
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.PostThreadMessageW.restype = wintypes.BOOL
        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetCurrentThreadId.argtypes = []
        self._user32 = user32
        self._kernel32 = kernel32
        self._created = threading.Event()
        self._pump = threading.Event()
        self.hwnd = 0
        self.thread_id = 0
        self.create_error = 0
        self.thread = threading.Thread(target=self._run, name="silent-window", daemon=True)

    def _run(self) -> None:
        user32 = self._user32
        hwnd = user32.CreateWindowExW(
            0,
            "STATIC",
            "responsiveness probe",
            0,
            0,
            0,
            0,
            0,
            ctypes.c_void_p(_HWND_MESSAGE),
            None,
            None,
            None,
        )
        self.create_error = ctypes.get_last_error()  # type: ignore[attr-defined]
        self.thread_id = self._kernel32.GetCurrentThreadId()
        self.hwnd = hwnd or 0
        # The thread's last read of its queue before it goes silent.
        user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, _PM_NOREMOVE)
        self._created.set()
        if not hwnd:
            return
        try:
            if not self._pump.wait(default_timeout()):
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.DestroyWindow(hwnd)

    def wait_created(self) -> None:
        assert self._created.wait(default_timeout()), "the window thread never created it"
        assert self.hwnd, f"CreateWindowExW failed (GetLastError={self.create_error})"

    def pump(self) -> None:
        self._pump.set()

    def stop(self) -> None:
        self._pump.set()
        if self.thread_id:
            self._user32.PostThreadMessageW(self.thread_id, _WM_QUIT, 0, 0)
        self.thread.join(default_timeout())
        assert not self.thread.is_alive(), "the window thread did not end"


@contextmanager
def _silent_window() -> Iterator[_SilentWindow]:
    window = _SilentWindow()
    window.thread.start()
    try:
        window.wait_created()
        yield window
    finally:
        window.stop()


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="sends a real WM_NULL through user32")
class TestTheRealProbe:
    """The probe against the real ``user32``, which every other test here fakes.

    A fake answers whatever it is told, so it cannot show what the real call does. The
    real call fails this test on a timeout that leaves a last error other than
    ``ERROR_TIMEOUT`` and on a flag the OS rejects (either is a failed send the probe
    lets through, so the silent thread would answer), on a probe that returns before
    its bound, and on a pumping thread that answers with a failed send rather than a
    reply. It cannot see a binding that truncates the HWND or narrows the out-parameter:
    the test window's handle fits in 32 bits, and such a call still times out and
    replies. :meth:`TestTheProbe.test_the_call_is_bound_with_an_explicit_signature`
    pins those types.
    """

    def test_a_thread_that_reads_no_message_does_not_answer_until_it_pumps(self, caplog) -> None:
        caplog.set_level(logging.DEBUG, logger=windows_ffi.logger.name)
        bound = windows_ffi.RESPONSE_PROBE_MS / 1000
        with _silent_window() as window:
            started = time.monotonic()
            answered = windows_ffi.window_responds(window.hwnd)
            waited = time.monotonic() - started
            assert answered is False, _probe_log(caplog)
            took = f"the probe of a silent thread took {waited:.3f} s"
            assert waited >= bound - _TIMER_MARGIN_SECS, took
            limit = bound + _PROBE_SLACK_SECS
            assert waited <= limit, took  # flake-ok: the probe's own bound is the subject
            caplog.clear()
            window.pump()
            assert windows_ffi.window_responds(window.hwnd) is True
            assert _probe_log(caplog) == [], "the True came from a failed send, not a reply"
