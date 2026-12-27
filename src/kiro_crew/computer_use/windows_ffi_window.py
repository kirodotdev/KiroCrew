"""Top-level windows in :mod:`kiro_crew.computer_use.windows_ffi`: DPI scope, enumeration, hit test.

:func:`dpi_awareness_scope`, the thread-scoped awareness that every measurement and click
runs under; the per-window reads (title, class, pid, root, bounds, liveness, on-screen,
minimized and cloaked state, the layered style, :func:`window_render_scale`); the responsiveness
probe :func:`window_responds`; :func:`quantize_point`,
the one rounding the hit test and the click share; :func:`root_window_at_point` and
:func:`root_window_beneath`; and :func:`window_list`.

:mod:`kiro_crew.computer_use.windows_ffi` stays the import path and the patch surface for
every name defined here.
"""

from __future__ import annotations

import ctypes
import math
from contextlib import contextmanager
from ctypes import wintypes  # type aliases only; imports cleanly on every platform
from typing import Any, Iterator

from kiro_crew.computer_use.types import ComputerUseUnsupported
from kiro_crew.computer_use.windows_ffi_com import (
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
    GA_ROOT,
    GUITHREADINFO,
    POINT,
    PROCESS_QUERY_LIMITED_INFORMATION,
    RECT,
    S_OK,
    UIA_CONNECTION_TIMEOUT_MS,
    WindowInfo,
    _ct,
    _libraries,
    logger,
)

# ── The responsiveness probe (SendMessageTimeoutW) ──
WM_NULL = 0x0000
#: The calling thread handles no other sent message while it waits.
SMTO_BLOCK = 0x0001
#: Return at once, without waiting, when the system already counts the thread as hung.
SMTO_ABORTIFHUNG = 0x0002
#: The last error of a ``SendMessageTimeoutW`` that waited out its bound.
ERROR_TIMEOUT = 1460
#: The two last errors a zero return reads as "not responding": a send that waited
#: out its bound leaves :data:`ERROR_TIMEOUT`, and one that ``SMTO_ABORTIFHUNG`` cut
#: short leaves the slot as reset, 0. Measured on a Windows Server 2025 host: 1460
#: after 2 s one second into a hang, and 0 within a few milliseconds from about five
#: seconds in, once ``IsHungAppWindow`` reads True.
_NOT_ANSWERING_ERRORS = (ERROR_TIMEOUT, 0)
#: How long the probe waits for a window's thread to answer: the UI Automation
#: connection timeout (``windows_ffi_com.UIA_CONNECTION_TIMEOUT_MS``), so the probe
#: refuses no window that answers within that timeout, and a stuck window holds the
#: worker for at most as long as that call would. The exception is a thread the system
#: already counts as hung (no message read for five seconds): ``SMTO_ABORTIFHUNG``
#: returns for it at once, so it is refused at once.
RESPONSE_PROBE_MS = UIA_CONNECTION_TIMEOUT_MS

# ── DPI ──


@contextmanager
def dpi_awareness_scope() -> Iterator[None]:
    """Run a block per-monitor-DPI-aware, restoring the previous context.

    ONE awareness scope must cover the tree walk, the capture, the confinement
    lookup and the click. UIA rectangles follow the CALLER's awareness rather
    than always being physical pixels, and a mismatch does not merely offset a
    point: a physical coordinate fed to ``WindowFromPoint`` from an unaware
    thread resolved to a DIFFERENT APPLICATION than the same numbers from an
    aware thread. So the confinement check and the click can agree with each
    other while both pointing at the wrong window.

    Thread-scoped rather than process-wide: the process-wide setter is
    irreversible and would change behaviour for the whole gateway, including
    surfaces that have nothing to do with computer use.

    **A FAILED set raises rather than running the block unaware.** The setter
    returns NULL on failure, which is the same falsy value a successfully-restored
    default context can marshal as, so "the set failed" and "there is nothing to
    restore" cannot be told apart by the return value alone — and silently
    proceeding degrades into exactly the unaware state this scope exists to
    prevent, where the confinement check and the click agree with each other about
    the wrong window. ``GetLastError`` distinguishes them, and an unset awareness is
    a refusal (a caller sees ``ComputerUseUnsupported``) rather than a wrong answer.

    The restore is unconditional on a successful set, so this thread's awareness is
    never left changed. That matters because the pooled worker is shared with chat,
    terminal and browse work, and a leaked PER_MONITOR_AWARE_V2 would make later
    ``GetWindowRect`` / ``GetCursorPos`` calls from unrelated code read physical
    rather than virtualized coordinates.
    """
    libs = _libraries()
    setter = getattr(libs["user32"], "SetThreadDpiAwarenessContext", None)
    if setter is None:
        # Pre-1607 / 8.1: the API does not exist, so there is nothing to set and
        # nothing to restore. Reachable only if the symbol is absent while the
        # library bound successfully.
        yield
        return
    _ct.set_last_error(0)
    previous = setter(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
    if not previous:
        error = _ct.get_last_error()
        if error:
            raise ComputerUseUnsupported(
                f"SetThreadDpiAwarenessContext failed (GetLastError={error}); refusing to "
                "measure or click under an unknown DPI awareness"
            )
        # NULL with no error: the previous context marshalled falsy. The set
        # SUCCEEDED, so the block runs aware; there is simply nothing to restore.
        yield
        return
    try:
        yield
    finally:
        try:
            setter(previous)
        except Exception:
            logger.debug("restoring DPI awareness context failed", exc_info=True)


#: ``MONITOR_DEFAULTTONEAREST`` — a window is always on SOME monitor, so the
#: nearest one is the right answer even for a rect parked partly off-screen.
MONITOR_DEFAULTTONEAREST = 2
#: ``MONITOR_DPI_TYPE.MDT_EFFECTIVE_DPI`` — the scaling actually in effect,
#: which is what a rendered size has to be compared against.
MDT_EFFECTIVE_DPI = 0

#: ``DWMWA_CLOAKED``. A NON-ZERO value means the window is composited but not shown:
#: a suspended packaged app, or a window on another virtual desktop. Distinct from
#: minimized, which ``IsIconic`` reports, and from hidden, which ``IsWindowVisible``
#: reports — so all three have to be asked separately.
DWMWA_CLOAKED = 14

#: ``WindowInfo.parked`` for a window :func:`window_list` keeps when asked for parked
#: ones: its app holds it, but the operator cannot see it right now.
PARKED_MINIMIZED = "minimized"
PARKED_CLOAKED = "cloaked"

#: ``GWL_EXSTYLE``: the index ``GetWindowLongW`` reads a window's extended style at.
GWL_EXSTYLE = -20
#: ``WS_EX_LAYERED``: the window composes its own pixels (an overlay, a floating
#: widget, a see-through or fading window). See :func:`window_is_layered`.
WS_EX_LAYERED = 0x00080000


# ── Window enumeration ──


def _exe_name(pid: int) -> str:
    """Best-effort image name for *pid*, or ``""``.

    ``PROCESS_QUERY_LIMITED_INFORMATION`` rather than a fuller right: this is the
    least privilege that answers the question, and it succeeds against processes
    a broader open would be denied on.
    """
    libs = _libraries()
    handle = libs["kernel32"].OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        written = libs["psapi"].GetModuleFileNameExW(handle, None, buf, 512)
        if not written:
            return ""
        path = buf.value or ""
        return path.replace("/", "\\").rsplit("\\", 1)[-1]
    finally:
        libs["kernel32"].CloseHandle(handle)


#: ``QueryFullProcessImageNameW`` buffer sizes, in characters: the first read, and the
#: one retry after ``ERROR_INSUFFICIENT_BUFFER`` at the longest path Windows allows.
IMAGE_PATH_CHARS = 1024
IMAGE_PATH_MAX_CHARS = 32768
ERROR_INSUFFICIENT_BUFFER = 122


def _image_path(pid: int) -> str:
    """The program file *pid* was created from, as the kernel reports it, or ``""``.

    ``QueryFullProcessImageNameW`` with flags 0 (the Win32 path form), on a
    ``PROCESS_QUERY_LIMITED_INFORMATION`` handle like :func:`_exe_name`'s. Unlike the
    module list that function reads, this record lives in the kernel and is fixed when
    the process is created, so the process cannot change it afterwards.

    A path is never accepted cut off: a buffer that is too small is retried once at the
    longest path Windows allows, and anything still short is ``""``. Never raises,
    because it runs inside the ``EnumWindows`` callback and one unreadable process must
    not cost the rest of the listing.
    """
    try:
        libs = _libraries()
        handle = libs["kernel32"].OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            for chars in (IMAGE_PATH_CHARS, IMAGE_PATH_MAX_CHARS):
                buf = ctypes.create_unicode_buffer(chars)
                size = wintypes.DWORD(chars)
                _ct.set_last_error(0)
                if libs["kernel32"].QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return buf.value if 0 < size.value < chars else ""
                if _ct.get_last_error() != ERROR_INSUFFICIENT_BUFFER:
                    return ""
            return ""
        finally:
            libs["kernel32"].CloseHandle(handle)
    except Exception:  # noqa: BLE001 - an unreadable path is an empty one, see above
        logger.debug("reading the image path of pid %s failed", pid, exc_info=True)
        return ""


def window_text(hwnd: int) -> str:
    """The window's title, or ``""``."""
    return window_text_read(hwnd)[0]


def window_text_read(hwnd: int) -> "tuple[str, bool]":
    """The window's title as ``(text, read)``.

    *text* is what :func:`window_text` returns: at most the ``length`` units the length
    call answered, up to the first NUL. *read* is false when *text* came back shorter
    than what ``GetWindowTextW`` copied: a title with a NUL in it is cut there, and a
    title that grew between the two calls copies more than the ``length`` units *text*
    keeps. Both are counted in UTF-16 units, as the copy counts them, so a surrogate pair
    and a lone surrogate are read in full.
    """
    libs = _libraries()
    handle = ctypes.c_void_p(int(hwnd))
    length = int(libs["user32"].GetWindowTextLengthW(handle))
    if length <= 0:
        return "", True
    # One slot past the title and its terminator: a title that grew in between fills it,
    # so the copy answers more units than the ``length`` the text keeps, and reads as cut.
    buf = ctypes.create_unicode_buffer(length + 2)
    copied = int(libs["user32"].GetWindowTextW(handle, buf, length + 2) or 0)
    text = ctypes.wstring_at(ctypes.addressof(buf), length).split("\0", 1)[0]
    return text, len(text.encode("utf-16-le", "surrogatepass")) // 2 >= copied


def window_class(hwnd: int) -> str:
    """The window's class name, or ``""``."""
    libs = _libraries()
    buf = ctypes.create_unicode_buffer(256)
    if not libs["user32"].GetClassNameW(ctypes.c_void_p(int(hwnd)), buf, 256):
        return ""
    return buf.value or ""


def window_pid(hwnd: int) -> int:
    """The pid owning *hwnd*, or 0."""
    libs = _libraries()
    pid = wintypes.DWORD()
    libs["user32"].GetWindowThreadProcessId(ctypes.c_void_p(int(hwnd)), ctypes.byref(pid))
    return int(pid.value)


def window_root(hwnd: int) -> int:
    """The top-level ancestor of *hwnd*, or *hwnd* itself."""
    libs = _libraries()
    root = libs["user32"].GetAncestor(ctypes.c_void_p(int(hwnd)), GA_ROOT)
    return int(root or int(hwnd))


#: The window class of every native menu, a menu bar's drop-down and a context menu alike.
MENU_WINDOW_CLASS = "#32768"
#: The window class of the list a native drop-down control (``COMBOBOX``) opens.
DROPDOWN_LIST_WINDOW_CLASS = "ComboLBox"


def _thread_window_root(hwnd: int, field: str) -> int:
    """The root of the window *field* of *hwnd*'s ``GUITHREADINFO`` names, or 0."""
    user32 = _libraries()["user32"]
    thread = user32.GetWindowThreadProcessId(ctypes.c_void_p(int(hwnd)), None)
    if not thread:  # a zero id would ask about the foreground thread instead
        return 0
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if not user32.GetGUIThreadInfo(thread, ctypes.byref(info)):
        return 0
    named = getattr(info, field)
    return window_root(named) if named else 0


def window_menu_owner(hwnd: int) -> int:
    """The top-level window whose menu the menu window *hwnd* shows, or 0.

    Windows names no owner for a menu's window: ``GA_ROOTOWNER`` answers the menu itself.
    Only its thread's ``hwndMenuOwner`` names the window the menu was opened for.
    """
    return _thread_window_root(hwnd, "hwndMenuOwner")


def window_thread_active(hwnd: int) -> int:
    """The top-level window active on *hwnd*'s thread, or 0.

    A drop-down control's list is a child of the desktop, so ``GA_ROOTOWNER`` answers the
    desktop. Only its thread's ``hwndActive`` names the window the list was opened in.
    """
    return _thread_window_root(hwnd, "hwndActive")


#: ``GetWindow``'s relation from an owned window to the one that owns it.
GW_OWNER = 4
#: How many owners :func:`window_is_owned_by` asks for, so a changing chain ends too.
_OWNER_CHAIN_MAX_STEPS = 32


def window_is_owned_by(hwnd: int, owner: int) -> bool:
    """Whether *owner* is anywhere in *hwnd*'s owner chain, a dialog midway included."""
    user32 = _libraries()["user32"]
    current = int(hwnd)
    for _ in range(_OWNER_CHAIN_MAX_STEPS):
        current = int(user32.GetWindow(ctypes.c_void_p(current), GW_OWNER) or 0)
        if not current:
            return False
        if current == int(owner):
            return True
    return False


def window_bounds(hwnd: int) -> "tuple[float, float, float, float] | None":
    """``(left, top, width, height)`` for *hwnd*, or ``None``.

    Top-left convention, matching every other coordinate in this package.
    """
    libs = _libraries()
    rect = RECT()
    if not libs["user32"].GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(rect)):
        return None
    return (
        float(rect.left),
        float(rect.top),
        float(rect.right - rect.left),
        float(rect.bottom - rect.top),
    )


def window_is_live(hwnd: int) -> bool:
    """Whether *hwnd* still exists and is visible."""
    libs = _libraries()
    handle = ctypes.c_void_p(int(hwnd))
    return bool(libs["user32"].IsWindow(handle)) and bool(libs["user32"].IsWindowVisible(handle))


def window_is_on_screen(hwnd: int) -> bool:
    """Whether *hwnd* is actually visible to the operator right now.

    Three states pass ``IsWindowVisible`` while being invisible, and each produces a
    window the model can read and photograph but the operator cannot see:

    * **minimized** (``IsIconic``) — the rect is parked at ``-32000, -32000``;
    * **cloaked by DWM** (``DWMWA_CLOAKED``) — a suspended packaged app, or a window
      belonging to another virtual desktop;
    * a zero-area rect, which no click can land inside.

    Fails OPEN on an unreadable cloak attribute: ``DwmGetWindowAttribute`` is absent on
    a host without DWM composition, and treating "cannot ask" as "not on screen" would
    empty the whole application list. The ordinary reads above already exclude the
    common cases, and every downstream gesture is still confined by
    ``apps_windows.hwnd_owns_point``.
    """
    libs = _libraries()
    handle = ctypes.c_void_p(int(hwnd))
    if libs["user32"].IsIconic(handle):
        return False
    cloaked = wintypes.DWORD(0)
    try:
        hr = libs["dwmapi"].DwmGetWindowAttribute(
            handle,
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
    except OSError:
        return True
    if hr == S_OK and cloaked.value:
        return False
    bounds = window_bounds(int(hwnd))
    if bounds is None or bounds[2] <= 0 or bounds[3] <= 0:
        return False
    return True


def window_is_minimized(hwnd: int) -> bool:
    """Whether *hwnd* is minimized, and therefore has no pixels to capture.

    A minimized window is still ``IsWindow`` and still ``IsWindowVisible`` — the
    "visible" flag means "not explicitly hidden", not "on screen" — so liveness
    cannot answer this. Its rect is also parked off-screen (measured at
    ``-32000, -32000``), so a capture succeeds and returns a uniform buffer, which
    the blank-frame gate then correctly rejects with no reason a caller can report.
    """
    libs = _libraries()
    return bool(libs["user32"].IsIconic(ctypes.c_void_p(int(hwnd))))


def window_is_cloaked(hwnd: int) -> bool:
    """Whether DWM reports *hwnd* cloaked: on another virtual desktop, or a suspended packaged app.

    The read :func:`window_is_on_screen` makes too, asked on its own so :func:`window_list`
    can say why it kept a window that is not on screen. ``False`` when the attribute
    cannot be read: "cannot ask" is no evidence that a window is cloaked.
    """
    libs = _libraries()
    cloaked = wintypes.DWORD(0)
    try:
        hr = libs["dwmapi"].DwmGetWindowAttribute(
            ctypes.c_void_p(int(hwnd)),
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
    except OSError:
        return False
    return hr == S_OK and bool(cloaked.value)


def _parked_reason(hwnd: int) -> str:
    """Why *hwnd*, which is not on screen, is still its app's window, or ``""``."""
    if window_is_minimized(hwnd):
        return PARKED_MINIMIZED
    if window_is_cloaked(hwnd):
        return PARKED_CLOAKED
    return ""


def window_is_layered(hwnd: int) -> bool:
    """Whether *hwnd* carries the layered extended style, ``WS_EX_LAYERED``.

    ``PrintWindow`` asks a window to paint itself, and asked of a layered window that
    request can end the process that owns it. So a layered window is never captured,
    and this is the read that decides it.

    Raises ``OSError`` when the style cannot be read. ``GetWindowLongW`` answers 0
    both for a window with no extended style and for a failed read, and only
    ``GetLastError`` tells the two apart. The caller refuses the capture on a raise,
    because a wrong "not layered" costs the user their app.

    ``GetWindowLongW`` rather than ``GetWindowLongPtrW``: the extended style is a
    32-bit value at every pointer width, so the narrow read loses nothing.
    """
    libs = _libraries()
    _ct.set_last_error(0)
    style = int(libs["user32"].GetWindowLongW(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE))
    if style == 0:
        error = _ct.get_last_error()
        if error:
            raise OSError(f"GetWindowLongW(GWL_EXSTYLE) failed (GetLastError={error})")
    return bool(style & WS_EX_LAYERED)


def window_responds(hwnd: int, *, timeout_ms: int = RESPONSE_PROBE_MS) -> bool:
    """Whether *hwnd*'s thread answers a ``WM_NULL`` within *timeout_ms*.

    *timeout_ms* defaults to :data:`RESPONSE_PROBE_MS`, the bound the checks before a
    walk, a lookup or ``PrintWindow`` wait. A caller with a shorter budget passes its
    own: the live stream's check before a frame waits
    ``live_capture_windows.LIVE_RESPONSE_TIMEOUT_MS``.

    ``WM_NULL`` does nothing, so the only thing the reply says is that the thread is
    reading its messages, and a thread that is not would hold any UI Automation walk
    or ``PrintWindow`` sent to the window. ``SMTO_ABORTIFHUNG`` returns at once for a
    thread the system already counts as hung, and the bound covers one that has only
    just stopped.

    Only a thread that did not answer answers False, and the caller then refuses the
    call before it sends anything. ``SendMessageTimeoutW`` returns 0 both when it gets
    no answer and when it fails for another reason, so the last error is reset before
    the send and a zero return answers False only when that error reads one of
    :data:`_NOT_ANSWERING_ERRORS`: :data:`ERROR_TIMEOUT` for a send that waited out its
    bound, or still 0 for one ``SMTO_ABORTIFHUNG`` returned at once because the system
    counts the thread as hung. Any other zero return (5 when UIPI blocks the send, 1400
    for a handle that died after the liveness check) is logged and answers True: the
    call goes on, bounded by the UI Automation client timeouts where the system's
    client supports them, or by the capture deadline, and fails with its own text
    rather than a "not responding" that waiting would never cure.

    The probe asks the thread that owns *hwnd*. For a packaged app hosted in a frame
    window, that is the frame's thread, not the app's own.

    It is a check before a call and nothing else: a reply says the thread read one
    message, not that an earlier call into the window did anything, so it is never read
    as an action's Effect and never as evidence that an action landed. Its callers are
    the checks before a walk or lookup (``snapshot_windows._answering``), before
    ``PrintWindow`` (``capture_windows._capture_in_scope``) and before a live frame
    (``live_capture_windows.live_frame``).

    ``IsHungAppWindow`` is not used: it only reports a thread that has not read a
    message for five seconds, so it misses a window that stopped a moment ago, and the
    hung case it does report is the one ``SMTO_ABORTIFHUNG`` already returns for.
    """
    libs = _libraries()
    reply = ctypes.c_size_t(0)
    _ct.set_last_error(0)
    answered = libs["user32"].SendMessageTimeoutW(
        ctypes.c_void_p(int(hwnd)),
        WM_NULL,
        0,
        0,
        SMTO_ABORTIFHUNG | SMTO_BLOCK,
        timeout_ms,
        ctypes.byref(reply),
    )
    if answered:
        return True
    error = _ct.get_last_error()
    if error in _NOT_ANSWERING_ERRORS:
        logger.debug(
            "window 0x%X did not answer WM_NULL within %d ms (GetLastError=%d)",
            int(hwnd),
            timeout_ms,
            error,
        )
        return False
    logger.debug(
        "WM_NULL to window 0x%X failed without timing out (GetLastError=%d); the call goes on",
        int(hwnd),
        error,
    )
    return True


def window_render_scale(hwnd: int) -> float:
    """How much SMALLER *hwnd* draws itself than its DPI-aware rect. 1.0 when equal.

    **MUST be called inside :func:`dpi_awareness_scope`**, and both DPI reads have
    to happen in the same scope: ``GetDpiForMonitor`` is itself virtualized, so
    reading it unaware reports the window's DPI back and the ratio collapses to 1.0
    — the exact bug this function exists to correct, silently.

    ``PrintWindow`` asks a window to draw itself in ITS OWN coordinate space, not
    the caller's. A DPI-unaware window therefore renders at its logical size into
    whatever buffer it is given, and an aware-sized buffer is left with a black
    margin on two sides — an image that does not map linearly onto the window rect
    the element frames are expressed in. Measured on a 125% monitor: a WinForms
    window (``GetDpiForWindow`` 96, monitor 120) drew 620x392 into both a 620x400
    buffer and a 775x500 one, while a Chromium window (both 120) filled each buffer
    it was handed. So the ratio is the window's DPI over the monitor's, and it is
    1.0 for every per-monitor-aware application.
    """
    libs = _libraries()
    handle = ctypes.c_void_p(int(hwnd))
    window_dpi = int(libs["user32"].GetDpiForWindow(handle))
    monitor = libs["user32"].MonitorFromWindow(handle, MONITOR_DEFAULTTONEAREST)
    if not window_dpi or not monitor:
        # Either read failing means the ratio is unknown; 1.0 keeps the capture at
        # the caller's size, which is correct for an aware window and no worse than
        # the unscaled behaviour for any other.
        return 1.0
    dpi_x = wintypes.UINT(0)
    dpi_y = wintypes.UINT(0)
    hr = libs["shcore"].GetDpiForMonitor(
        ctypes.c_void_p(monitor),
        MDT_EFFECTIVE_DPI,
        ctypes.byref(dpi_x),
        ctypes.byref(dpi_y),
    )
    if hr != S_OK or not dpi_x.value:
        return 1.0
    return window_dpi / float(dpi_x.value)


def quantize_point(x: float, y: float) -> "tuple[int, int]":
    """The integer pixel a float coordinate refers to. **The single source of truth.**

    Confinement and delivery MUST agree on which pixel they mean, and they did not:
    ``WindowFromPoint`` took ``int(x)`` (truncation toward zero) while normalization
    scaled the raw float. For a negative coordinate — a monitor left of or above the
    primary — those disagree: ``int(-100.5)`` is -100 while the float scales toward
    -101. So the check authorized one pixel and the event landed on another, which at a
    window edge is a different application.

    ``floor``, not ``int``: truncation rounds toward zero, so it is asymmetric about the
    origin and only correct for positive coordinates. Flooring means "the pixel
    containing this point" on both sides.
    """
    return math.floor(x), math.floor(y)


def root_window_at_point(x: float, y: float) -> int:
    """The top-level window under the screen point, or 0.

    The confinement primitive. Runs inside :func:`dpi_awareness_scope` so the
    point is interpreted in the same space the element rects were measured in;
    without that, this resolves a different window than the one the model was
    shown.
    """
    libs = _libraries()
    with dpi_awareness_scope():
        px, py = quantize_point(x, y)
        hwnd = libs["user32"].WindowFromPoint(POINT(px, py))
        if not hwnd:
            return 0
        return int(libs["user32"].GetAncestor(ctypes.c_void_p(hwnd), GA_ROOT) or hwnd)


#: ``GetWindow``'s step to the next window down the z-order.
GW_HWNDNEXT = 2
#: How many windows :func:`root_window_beneath` steps past before it gives up. The
#: cursor sits directly above the window it is drawn for, so the walk is one step in
#: practice; the bound only keeps a z-order that churns under it from looping.
_WINDOW_BENEATH_MAX_STEPS = 4096


def root_window_beneath(hwnd: int, x: float, y: float) -> int:
    """The window directly below *hwnd* at the screen point, or 0.

    For the one case where :func:`root_window_at_point` names the agent cursor's own
    window: the answer is then what the point would name without it. Steps down the
    z-order from *hwnd* and returns the first live, on-screen top-level window whose
    rect holds the point. 0 when none does within :data:`_WINDOW_BENEATH_MAX_STEPS`,
    which every caller treats as "not the target". Inside :func:`dpi_awareness_scope`,
    like the hit test it stands in for.
    """
    libs = _libraries()
    with dpi_awareness_scope():
        px, py = quantize_point(x, y)
        current = int(hwnd)
        for _ in range(_WINDOW_BENEATH_MAX_STEPS):
            current = int(libs["user32"].GetWindow(ctypes.c_void_p(current), GW_HWNDNEXT) or 0)
            if not current:
                return 0
            if not window_is_live(current) or not window_is_on_screen(current):
                continue
            bounds = window_bounds(current)
            if bounds is None:
                continue
            left, top, width, height = bounds
            if left <= px < left + width and top <= py < top + height:
                return current
        return 0


def window_list(*, include_parked: bool = False) -> list[WindowInfo]:
    """Every ON-SCREEN, titled top-level window, front to back.

    The pid comes from the WINDOW rather than from a process-name search, for the
    same reason the macOS driver reads it from the window list: a name search
    returns short-lived helper processes whose accessibility trees are empty.

    **``IsWindowVisible`` is not "on screen"** — it means "not explicitly hidden", so
    a minimized window (parked at -32000,-32000) and a DWM-CLOAKED one (a packaged app
    suspended in the background, or a window on another virtual desktop) both pass it.
    Measured on one desktop: 4 of 12 windows that passed the old filter were not
    visible to the operator. That is not cosmetic — ``render`` and the tool
    descriptions both say "on-screen windows", ``build_snapshot`` succeeds on a cloaked
    window and publishes an origin that OVERLAPS other applications' real pixels, and
    the capture returns a full bitmap of a window the operator cannot see. Confinement
    then fails closed correctly, but its refusal tells the model to re-read bounds that
    never change, so the retry cannot terminate.

    ``IsIconic`` plus ``DWMWA_CLOAKED`` is the Windows equivalent of the macOS list's
    ``kCGWindowListOptionOnScreenOnly``, which excludes other Spaces the same way.

    *include_parked* also keeps a minimized or cloaked window, with ``parked`` naming
    which. Only the launch verb's "is it already running?" check asks for them: a
    minimized window, or one on another virtual desktop, is a running app that a second
    launch would start again, although nothing may read or drive it.
    """
    libs = _libraries()
    found: list[WindowInfo] = []
    # CPython cannot raise out of a ctypes callback: it prints "Exception ignored on
    # calling ctypes callback function" to stderr and returns 0 to the caller, so an
    # unguarded failure inside ``_collect`` would drop that window AND every window
    # after it while ``EnumWindows`` still reported success. Measured: raising in
    # every second callback yielded 135 of 270 windows with no error reaching Python
    # — a short list indistinguishable from a genuinely small desktop. The failure
    # is recorded here instead and re-raised by the caller, which is what
    # ``apps_windows.list_apps`` relies on: it must never report "no applications on
    # screen" for a read it could not perform.
    failures: list[BaseException] = []

    # WINFUNCTYPE, not CFUNCTYPE: EnumWindows' callback is stdcall. The callback
    # object is held in a local for the duration of the call so it cannot be
    # collected while native code still holds the pointer.
    @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)  # type: ignore[attr-defined]
    def _collect(hwnd: Any, _param: Any) -> bool:
        try:
            handle = int(hwnd or 0)
            if not handle or not libs["user32"].IsWindowVisible(ctypes.c_void_p(handle)):
                return True
            title, title_read = window_text_read(handle)
            # An untitled top-level window is shell furniture, not an application
            # window: the desktop's own thumbnail helpers, the tray, and the XAML
            # islands all pass IsWindowVisible. Dropping them here mirrors how
            # ``apps_macos`` keeps only ``kCGWindowLayer == 0`` entries, and it means
            # the caller never has to know which class names are noise.
            if not title.strip():
                return True
            parked = ""
            if not window_is_on_screen(handle):
                parked = _parked_reason(handle) if include_parked else ""
                if not parked:
                    return True
            root = window_root(handle)
            pid = window_pid(handle)
            found.append(
                WindowInfo(
                    hwnd=handle,
                    root_hwnd=root,
                    pid=pid,
                    title=title,
                    class_name=window_class(handle),
                    exe_name=_exe_name(pid),
                    bounds=window_bounds(handle),
                    image_path=_image_path(pid),
                    parked=parked,
                    title_read=title_read,
                )
            )
        except BaseException as exc:  # noqa: BLE001 - see the comment above
            failures.append(exc)
        # Enumeration CONTINUES after a failure: one unreadable window (an elevated
        # app under UIPI, a window dying mid-enumeration) should not decide the fate
        # of the rest. The recorded failure is what makes the partial list visible.
        return True

    with dpi_awareness_scope():
        libs["user32"].EnumWindows(_collect, 0)
    if failures:
        raise ComputerUseUnsupported(
            f"enumerating windows failed on {len(failures)} of {len(found) + len(failures)} "
            f"window(s): {failures[0]}"
        ) from failures[0]
    return found
