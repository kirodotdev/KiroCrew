"""``click_method: "sky_click"`` — the PRIVATE SkyLight background-window click.

**This module is quarantine.** It is the ONLY file in the package allowed to load a
private framework, and it exists as its own module rather than living in
``macos_ffi.py`` so that:

* ``macos_ffi.py`` and its owners load no private framework, which is what makes
  them reviewable against Apple's documentation. Their one private-but-stable
  lookup, ``_AXUIElementGetWindow``, is an optional row of
  ``macos_ffi_bind._OPTIONAL_FN_SPECS`` with a documented fallback;
* every future macOS-compatibility break has ONE review boundary — if a point
  release changes a byte offset or drops a symbol, the blast radius is this file;
* the private surface can be disabled wholesale (see :func:`available`) without
  touching any other code path.

``test_computer_use_skylight.py`` pins each private symbol to the one file allowed to
bind it. Another module of the package fails it when its code spells one of this
module's symbols, as a string or a name, or reads a name here that holds one
(``_SYM_POST_TO_PID``, ``_SKYLIGHT_PATH``, or a table built or grown from them).

Other implementations of this technique isolate it the same way; at least one ships
it in a separate signed helper process rather than inside the main binary, which is
the same instinct one level further. Worth revisiting if this surface grows.

**What it buys.** ``sky_click`` clicks a window that is BEHIND other windows,
without raising it and without moving the operator's pointer. Neither public path
can do that: ``accessibility`` needs an addressable element (and many canvases have
none), and ``app_post`` delivers to the app but is ignored by renderers that
hit-test against the window server's idea of which window is in front — the
browser-engine-backed apps, in practice. That
gap is real and was hit in practice: a Freeform canvas behind a Zoom annotation
overlay could not be drawn on by any public method.

**The borrowed key window.** :func:`key_window` is the second thing this module offers,
for typing into an app that is not in front. An application drops or damages posted
characters while none of its windows is the key window: measured on macOS 26, PowerPoint
took none of a text, and Excel lost its first character. The two records that make a
window key go to that one process, so the app in front keeps the front and the user's
own keys, and everything is given back when the block ends.

**Where the ABI comes from.** The symbol declarations and the event-field recipe
follow prior art published under the MIT License: the background click recipe and
the target-only activation record of Cua Driver (Copyright (c) 2025 Cua AI, Inc.),
as open-codex-computer-use (Copyright (c) 2026 Leo) also publishes them, and the
focus-without-raise and key-window event records of yabai (Copyright (c) 2019 Åsmund Vikane). All
three are credited in ``NOTICE`` and ``THIRD-PARTY-NOTICES``. This module is written
anew from those designs, and no source is copied. None of it is published by
Apple: the byte layout of the activation record and the numeric event fields are
observed behaviour, and ``WindowServer`` does not document the accepted width of the
click-group field. Treat every constant here as observed, not specified.

**Fail-closed, always.** :func:`available` reports which symbols are missing and
every entry point raises a typed, model-readable refusal when the SPI is not
usable. A future macOS that removes one of them must degrade to "this
method is unavailable, use app_post" — never to a crash, and never to a silently
mis-delivered click. Only ``SLEventPostToPid`` has a public substitute (:func:`_post_recipe`).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import logging
import threading
import time
from contextlib import contextmanager
from ctypes import (
    POINTER,
    c_double,
    c_int32,
    c_int64,
    c_uint8,
    c_uint32,
    c_uint64,
    c_void_p,
)
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator, Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use import apps_macos, macos_ffi, other_space_macos, served_call
from kiro_crew.computer_use.types import ERR_SKY_CLICK_BUTTON
from kiro_crew.computer_use.types import MOUSE_BUTTON_LEFT as _LEFT_BUTTON
from kiro_crew.computer_use.types import AppRef, ComputerUseError

logger = logging.getLogger(__name__)

# ── The private frameworks ──
# Absolute paths, not ``find_library``: these are PrivateFrameworks and are not on
# the standard search path. ``dlopen`` of an absent path simply fails, which is the
# degradation we want.
_SKYLIGHT_PATH = "/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight"
_APP_SERVICES_PATH = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"

# ── The private symbols ──
# ``CGEventSetWindowLocation`` lives in SkyLight despite the CG prefix, and
# ``GetProcessForPID`` is a deprecated-but-present Carbon call in
# ApplicationServices. Named as constants so the "which symbol is missing"
# diagnostic can quote them back to the operator.
_SYM_POST_TO_PID = "SLEventPostToPid"
_SYM_SET_INT_FIELD = "SLEventSetIntegerValueField"
_SYM_SET_WINDOW_LOCATION = "CGEventSetWindowLocation"
_SYM_POST_EVENT_RECORD = "SLPSPostEventRecordTo"
_SYM_GET_PROCESS_FOR_PID = "GetProcessForPID"
_SYM_GET_FRONT_PROCESS = "GetFrontProcess"
# Reads only: which Spaces a window is on, and which one the person has on the screen.
_SYM_CONNECTION = "SLSMainConnectionID"
_SYM_ACTIVE_SPACE = "SLSGetActiveSpace"
_SYM_SPACES_FOR_WINDOWS = "SLSCopySpacesForWindows"
# Every kind of Space: desktops and full-screen ones, current or not.
_SPACES_ALL = 7

# ── The activation record ──
# A 0xF8-byte event record that tells the window server to treat one window of one
# process as synthetically focused. Every offset below is OBSERVED behaviour, as the
# prior art in the module docstring records it; none is documented. Apple can change
# any of it.
_RECORD_SIZE = 0xF8
_RECORD_OFF_SIZE = 0x04  # carries the record's own length
_RECORD_OFF_KIND = 0x08  # 0x0D = the activation/deactivation kind
_RECORD_OFF_WINDOW_ID = 0x3C  # 4 bytes, little-endian
_RECORD_OFF_FOCUSED = 0x8A  # 0x01 = activate, 0x02 = deactivate
_RECORD_KIND_ACTIVATE = 0x0D
_RECORD_FOCUSED_YES = 0x01
_RECORD_FOCUSED_NO = 0x02
# ── The key-window records ──
# The same record as a press and a release of the mouse at no point of the window:
# AppKit makes the window key for the press, and no control is under it.
_RECORD_OFF_POINT = 0x20
_RECORD_NO_POINT = b"\xff" * 16
_RECORD_OFF_KEY_FLAGS = 0x3A
_RECORD_KEY_FLAGS = 0x10
_RECORD_KINDS_KEY = (0x01, 0x02)
# A ProcessSerialNumber is two 32-bit halves; ``GetProcessForPID`` fills both.
_PSN_SIZE = 8

# ── The private event fields ──
# Raw ``CGEventField`` numbers the window server reads when routing a click to a
# specific window. The public enum does not name them.
_FIELD_GESTURE_PHASE = 0
_FIELD_CLICK_STATE = 1
_FIELD_BUTTON_NUMBER = 3
_FIELD_SUBTYPE = 7
_FIELD_TARGET_PID = 40
_FIELD_WINDOW_NUMBER = 51
_FIELD_CLICK_GROUP_ID = 58
_FIELD_WINDOW_UNDER_POINTER = 91
_FIELD_HANDLING_WINDOW_UNDER_POINTER = 92
# Observed constant: subtype 3 is what a real windowed mouse event carries.
_EVENT_SUBTYPE_WINDOWED = 3

# ── The click recipe ──
# A "primer" down/up pair at (-1, -1) precedes the real click. It is not a retry:
# it is what makes the window server accept the following pair as a click on the
# TARGET window rather than on whatever is frontmost. Removing it makes the real
# click land on the front window, which is the exact bug this method exists to
# avoid.
_PRIMER_POINT = (-1.0, -1.0)
_PHASE_MOVED = 2
_PHASE_PRIMER_DOWN = 1
_PHASE_PRIMER_UP = 2
_PHASE_TARGET = 3
# Sleeps, in seconds. Tuned live against real applications. They are
# the cost of the method: ~0.12s for a single click.
_DELAY_AFTER_MOVE = 0.015
_DELAY_AFTER_PRIMER_DOWN = 0.001
_DELAY_AFTER_PRIMER_UP = 0.100
_DELAY_AFTER_TARGET_DOWN = 0.001
_DELAY_BETWEEN_CLICK_PAIRS = 0.080
# Synthetic focus needs time to be observed by the target, and the final mouse-up
# needs to be consumed BEFORE focus is dropped, or a browser-engine renderer that
# does its own hit-testing misses it.
_DELAY_FOCUS_SETTLE = 0.040
_DELAY_BEFORE_FOCUS_RELEASE = 0.100
# How long :func:`key_window` waits for the app to read as not in front once the focus is
# given back. A busy app answers late, and "it came to the front" would then be false.
_FOCUS_RELEASE_WAIT_SECS = 1.0
_FOCUS_RELEASE_POLL_SECS = 0.05
# ``kCGEventSourceStateHIDSystemState``. Declared HERE rather than imported from
# ``macos_ffi``: that module only ever builds PRIVATE-source events (modifier
# hygiene), so it has no HID constant to borrow, and adding one there would invite
# a public path to use it. See ``_built_recipe`` for why this method needs it.
_K_CG_EVENT_SOURCE_STATE_HID = 1

# Field 58's accepted width is unpublished, so the group id is kept in the range
# observed to be accepted (a nanosecond component, always < 1e9).
_CLICK_GROUP_MODULUS = 1_000_000_000

#: ``sky_click`` supports single and double clicks only. A triple click is not in
#: the observed recipe, and inventing a third pair would be guessing at ABI.
MAX_SKY_CLICK_COUNT = 2
MIN_SKY_CLICK_COUNT = 1

_REFUSAL_UNAVAILABLE = (
    "click_method 'sky_click' is unavailable on this system ({reason}). Use "
    "click_method 'app_post' instead — it delivers to the same application through "
    "a public API, and only fails to reach renderers that hit-test against the "
    "window server"
)
_REFUSAL_COUNT = (
    "click_method 'sky_click' supports click_count 1 or 2 (got {count}). Use "
    "click_method 'app_post' for a triple click"
)
#: ``sky_click`` is a LEFT-button recipe only — see ``types.ERR_SKY_CLICK_BUTTON``
#: for the wording and ``policy.check_method_button`` for the enforcing gate. The
#: observed private event sequence (the primer pair at (-1,-1), the focus-flag
#: record, the nine private fields) was reverse-engineered for a left click; the
#: button number is one field among those, and there is no evidence the rest of the
#: recipe is button-agnostic.
_REFUSAL_BUTTON = ERR_SKY_CLICK_BUTTON
_REFUSAL_STALE_WINDOW = (
    "the sky_click target window is no longer on screen or no longer belongs to "
    "that application. Call computer_get_state again to re-resolve it"
)
_REFUSAL_NO_WINDOW_ID = (
    "click_method 'sky_click' needs a resolved window id, and the driver did not "
    "report one for this application. Use click_method 'app_post' instead"
)
_REFUSAL_OUTSIDE_WINDOW = (
    "the sky_click point is outside the target window's bounds. Call "
    "computer_get_state again — the window has probably moved or resized"
)
_REFUSAL_WINDOW_MOVED = (
    "the sky_click target window moved or changed size while the click waited to be "
    "sent, so the point may now be over a different control. Nothing was pressed there; "
    "call computer_get_state again and aim from the new state"
)
_REFUSAL_WINDOW_RETITLED = (
    "the sky_click target window shows something else now, with a title that computer use may "
    "not drive. Nothing was pressed in it; ask the user to show another tab or document there"
)
_REFUSALS_WINDOW_CHANGED = {
    apps_macos.WINDOW_MOVED: _REFUSAL_WINDOW_MOVED,
    apps_macos.WINDOW_REFUSED: _REFUSAL_WINDOW_RETITLED,
    apps_macos.WINDOW_UNCONFIRMED: "the title of the sky_click target window could not be read, "
    "so it is not known whether computer use may drive it now. Nothing was pressed in it; try "
    "again once the app is idle",
}
_REFUSAL_PSN = (
    "click_method 'sky_click' could not resolve pid {pid} to a process serial "
    "number (OSStatus {status}). Use click_method 'app_post' instead"
)
_REFUSAL_FOCUS = (
    "click_method 'sky_click' could not synthesize target-window focus (OSStatus "
    "{status}). Use click_method 'app_post' instead"
)
_REFUSAL_EVENT = (
    "click_method 'sky_click' could not build its mouse events, so nothing was sent. "
    "It is safe to try again, or use click_method 'app_post' instead"
)

_REFUSAL_KEY_WINDOW_GONE = (
    "nothing was sent: the window you named is gone. Call computer_get_state again"
)
_REFUSAL_KEY_WINDOW = (
    "nothing was sent: macOS did not let the window take keys while another app is in "
    "front. It is safe to try again"
)

# ONE click at a time, process-wide. The method mutates global window-server focus
# state and restores it afterwards; two interleaved sequences would restore each
# other's state and leave a window synthetically focused.
_dispatch_lock = threading.Lock()
_init_lock = threading.Lock()
_spi: "_SkyLightSPI | None" = None


@dataclass(frozen=True)
class SkyLightCapability:
    """Whether the private SPI is usable here, and why not when it is not."""

    missing_symbols: tuple[str, ...] = field(default_factory=tuple)
    load_error: str = ""

    @property
    def is_available(self) -> bool:
        return not self.missing_symbols and not self.load_error

    @property
    def reason(self) -> str:
        """A model-readable explanation. Empty when available."""
        if self.load_error:
            return self.load_error
        if self.missing_symbols:
            return "missing private symbols: " + ", ".join(self.missing_symbols)
        return ""


class _SkyLightSPI:
    """The bound private symbols, or a capability report explaining the absence.

    Constructed once. Unlike ``macos_ffi``'s bind pass this NEVER raises on a
    missing symbol: an unavailable private API is an expected state (a future
    macOS, a stripped system), not an error, and the caller turns it into a
    refusal that names the public alternative.
    """

    def __init__(self) -> None:
        # ``Any``, not ``Callable | None``: these are ctypes function pointers, and
        # every caller is reached only after ``capability.is_available`` proved they
        # are bound. Narrowing them to Optional would force an ignore at each of the
        # five call sites, which reads as noise rather than as a real invariant.
        self.post_to_pid: Any = None
        self.set_int_field: Any = None
        self.set_window_location: Any = None
        self.post_event_record: Any = None
        self.get_process_for_pid: Any = None
        self.get_front_process: Any = None
        self.connection: Any = None
        self.active_space: Any = None
        self.spaces_for_windows: Any = None

        if not platform_compat.IS_MACOS:
            self.capability = SkyLightCapability(
                load_error="sky_click requires macOS (the SkyLight framework is Apple-only)"
            )
            return

        sky = _dlopen(_SKYLIGHT_PATH)
        app_services = _dlopen(_APP_SERVICES_PATH)
        if sky is None:
            self.capability = SkyLightCapability(
                load_error="the private SkyLight framework could not be loaded"
            )
            return

        missing: list[str] = []
        self.post_to_pid = _bind(sky, _SYM_POST_TO_PID, None, [c_int32, c_void_p], [])
        self.set_int_field = _bind(
            sky, _SYM_SET_INT_FIELD, None, [c_void_p, c_uint32, c_int64], missing
        )
        # Scalar doubles, NOT a CGPoint by value: the prior art models this private
        # ABI as (event, double, double) and notes that relying on the aggregate
        # calling convention is what breaks. Keep the scalar form.
        self.set_window_location = _bind(
            sky, _SYM_SET_WINDOW_LOCATION, None, [c_void_p, c_double, c_double], missing
        )
        self.post_event_record = _bind(
            sky, _SYM_POST_EVENT_RECORD, c_int32, [c_void_p, POINTER(c_uint8)], missing
        )
        # Without these only windows of other Spaces go unseen.
        self.connection = _bind(sky, _SYM_CONNECTION, c_int32, [], [])
        self.active_space = _bind(sky, _SYM_ACTIVE_SPACE, c_uint64, [c_int32], [])
        self.spaces_for_windows = _bind(
            sky, _SYM_SPACES_FOR_WINDOWS, c_void_p, [c_int32, c_int32, c_void_p], []
        )
        if app_services is None:
            missing.append(_SYM_GET_PROCESS_FOR_PID)
        else:
            self.get_process_for_pid = _bind(
                app_services,
                _SYM_GET_PROCESS_FOR_PID,
                c_int32,
                [c_int32, c_void_p],
                missing,
            )
            # Without it only :func:`key_window` is lost.
            self.get_front_process = _bind(
                app_services, _SYM_GET_FRONT_PROCESS, c_int32, [c_void_p], []
            )
        self.capability = SkyLightCapability(missing_symbols=tuple(missing))


def _dlopen(path: str) -> "ctypes.CDLL | None":
    """Load a framework by absolute path, or ``None``. Never raises."""
    try:
        return ctypes.CDLL(path)
    except OSError:
        logger.debug("sky_click: could not load %s", path, exc_info=True)
        return None


def _bind(lib: Any, symbol: str, restype: Any, argtypes: Any, missing: list) -> Any:
    """Bind one symbol with explicit argtypes, recording it when absent.

    ``argtypes`` is mandatory here for the same reason it is in ``macos_ffi``: with
    it unset ctypes marshals a Python int as a 32-bit C int and TRUNCATES, which
    for a window id or a pid means addressing the wrong window.
    """
    try:
        fn = getattr(lib, symbol)
    except AttributeError:
        missing.append(symbol)
        return None
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


def _get_spi() -> _SkyLightSPI:
    global _spi
    if _spi is not None:
        return _spi
    with _init_lock:
        if _spi is None:
            _spi = _SkyLightSPI()
    return _spi


def available() -> SkyLightCapability:
    """Whether ``sky_click`` can run here. Cheap after the first call.

    Read by the dashboard's config payload and by :func:`sky_click` itself, so the
    Settings panel can say "unavailable on this macOS" rather than letting the
    operator select a method that always refuses.
    """
    return _get_spi().capability


def on_other_spaces(window_ids: "Iterable[int]") -> "frozenset[int]":
    """Those of *window_ids* that are on a Space, and not on the one on the screen.

    A window on no Space (an app's hidden helper, one of a background launch, a minimized
    one on some versions) is not among them. Empty when macOS lacks one of the three reads.

    Asked about many windows, macOS names every Space that one of them is on. So one question is
    enough while none of them is elsewhere, and any other answer is looked into by halves.
    """
    active, spaces_of = _space_on_screen()
    there: list[int] = []
    left = [[int(w) for w in window_ids]] if active else []
    while left:
        part = left.pop()
        found = spaces_of(part) if part else []
        if found is not None and set(found) <= {active}:
            continue
        if len(part) > 1:
            half = len(part) // 2
            left += [part[:half], part[half:]]
        elif found and active not in found:
            there += part
    return frozenset(there)


def on_current_space(window_ids: "Iterable[int]") -> "frozenset[int]":
    """Those of *window_ids* that belong to the Space on the screen, shown there or not.

    A hidden app's windows and a minimized one do, and an app's helpers on no Space do not.
    """
    active, spaces = _spaces_by_window(window_ids)
    return frozenset(window_id for window_id, found in spaces.items() if active in found)


def on_no_space(window_ids: "Iterable[int]") -> "frozenset[int]":
    """Those of *window_ids* that macOS says are on no Space. One that could not be asked about
    is not among them."""
    _active, spaces = _spaces_by_window(window_ids)
    return frozenset(window_id for window_id, found in spaces.items() if not found)


def _spaces_by_window(window_ids: "Iterable[int]") -> "tuple[int, dict[int, list[int]]]":
    """The Space on the screen, and the Spaces of each window that could be asked about."""
    active, spaces_of = _space_on_screen()
    asked = {int(w): spaces_of([int(w)]) for w in window_ids} if active else {}
    return active, {window_id: found for window_id, found in asked.items() if found is not None}


def _space_on_screen() -> "tuple[int, Callable[[list[int]], list[int] | None]]":
    """The Space on the screen, 0 when macOS does not say, and what asks :func:`_spaces_of`."""
    spi = _get_spi()
    if None in (spi.connection, spi.active_space, spi.spaces_for_windows):
        return 0, lambda _window_ids: None
    connection = c_int32(int(spi.connection()))
    return int(spi.active_space(connection)), functools.partial(_spaces_of, spi, connection)


def _spaces_of(
    spi: _SkyLightSPI, connection: c_int32, window_ids: "list[int]"
) -> "list[int] | None":
    """The ids of the Spaces that *window_ids* are on together, or ``None`` when that could not
    be read."""
    libs = macos_ffi._frameworks()
    numbers = [
        libs.cf.CFNumberCreate(None, macos_ffi.K_CF_NUMBER_SINT32, ctypes.byref(c_int32(window_id)))
        for window_id in window_ids
    ]
    array = result = None
    try:
        if not all(numbers):
            return None
        items = (c_void_p * len(numbers))(*numbers)
        array = c_void_p(libs.cf.CFArrayCreate(None, items, len(numbers), None))
        if not array:
            return None
        result = c_void_p(spi.spaces_for_windows(connection, _SPACES_ALL, array))
        if not result:
            return None
        ids = [macos_ffi.cf_number_int(item) for item in macos_ffi.cf_array_items(result)]
        return [space for space in ids if space] if all(ids) else None
    finally:
        for ref in (result, array, *numbers):
            if ref:
                libs.cf.CFRelease(ref)


def activation_record(window_id: int, *, focused: bool) -> bytes:
    """Build the 0xF8-byte window-activation record.

    Pure, and separated from the posting so the byte layout is unit-testable
    without a window server. That matters more here than anywhere else in the
    package: this is undocumented ABI, so the ONLY way to notice a future edit
    silently changing an offset is to pin the bytes.
    """
    record = bytearray(_RECORD_SIZE)
    record[_RECORD_OFF_SIZE] = _RECORD_SIZE
    record[_RECORD_OFF_KIND] = _RECORD_KIND_ACTIVATE
    wid = int(window_id) & 0xFFFFFFFF
    record[_RECORD_OFF_WINDOW_ID : _RECORD_OFF_WINDOW_ID + 4] = wid.to_bytes(4, "little")
    record[_RECORD_OFF_FOCUSED] = _RECORD_FOCUSED_YES if focused else _RECORD_FOCUSED_NO
    return bytes(record)


def key_window_records(window_id: int) -> "tuple[bytes, bytes]":
    """The two records, in order, that make *window_id* its app's key window. Pure."""
    wid = (int(window_id) & 0xFFFFFFFF).to_bytes(4, "little")
    records = []
    for kind in _RECORD_KINDS_KEY:
        record = bytearray(_RECORD_SIZE)
        record[_RECORD_OFF_SIZE] = _RECORD_SIZE
        record[_RECORD_OFF_KIND] = kind
        record[_RECORD_OFF_POINT : _RECORD_OFF_POINT + len(_RECORD_NO_POINT)] = _RECORD_NO_POINT
        record[_RECORD_OFF_KEY_FLAGS] = _RECORD_KEY_FLAGS
        record[_RECORD_OFF_WINDOW_ID : _RECORD_OFF_WINDOW_ID + 4] = wid
        records.append(bytes(record))
    return records[0], records[1]


@dataclass(frozen=True)
class SkyClickStep:
    """One event in the click recipe. See :func:`click_recipe`."""

    event_type: int
    at_target: bool
    click_state: int
    phase: int
    delay_after: float


def click_recipe(click_count: int, button: str = _LEFT_BUTTON) -> tuple[SkyClickStep, ...]:
    """The ordered event sequence for a ``sky_click``.

    Pure and separately tested, because the ORDER and the primer pair are the
    load-bearing parts: a future edit that drops the primer, or reorders the
    move-before-down, produces a click on the FRONT window instead of the target —
    a silent mis-delivery rather than a failure.

    *button* is accepted only to be REFUSED when it is not the left one. Making it
    an explicit parameter keeps the constraint checkable instead of implicit:
    without a named button the recipe builds with the left-button codes regardless
    of what the caller asked for, silently turning a right-click request into a
    left click on a background window the operator cannot see. See
    ``ERR_SKY_CLICK_BUTTON`` for why refusing beats downgrading.

    Raises :class:`ComputerUseError` for an unsupported count OR button; the
    dispatcher turns either into a refusal that names ``app_post``.
    """
    if not MIN_SKY_CLICK_COUNT <= int(click_count) <= MAX_SKY_CLICK_COUNT:
        raise ComputerUseError(_REFUSAL_COUNT.format(count=click_count))
    if button != _LEFT_BUTTON:
        raise ComputerUseError(_REFUSAL_BUTTON.format(button=button))
    _, down_type, up_type, _dragged = macos_ffi.mouse_button_codes(_LEFT_BUTTON)
    moved_type = macos_ffi.K_CG_EVENT_MOUSE_MOVED
    steps = [
        SkyClickStep(moved_type, True, 0, _PHASE_MOVED, _DELAY_AFTER_MOVE),
        SkyClickStep(down_type, False, 1, _PHASE_PRIMER_DOWN, _DELAY_AFTER_PRIMER_DOWN),
        SkyClickStep(up_type, False, 1, _PHASE_PRIMER_UP, _DELAY_AFTER_PRIMER_UP),
    ]
    for pair in range(1, int(click_count) + 1):
        last = pair == int(click_count)
        steps.append(SkyClickStep(down_type, True, pair, _PHASE_TARGET, _DELAY_AFTER_TARGET_DOWN))
        steps.append(
            SkyClickStep(
                up_type,
                True,
                pair,
                _PHASE_TARGET,
                0.0 if last else _DELAY_BETWEEN_CLICK_PAIRS,
            )
        )
    return tuple(steps)


def _window_is_current(window_id: int, pid: int) -> bool:
    """Is *window_id* still on the screen or on another Space, AND still owned by *pid*?

    Re-checked immediately before clicking rather than trusted from the snapshot.
    A window id is recycled by the window server, so a stale id can name a
    DIFFERENT window — and this method's whole purpose is clicking something the
    operator cannot see, where a mis-aimed click is invisible to them.
    """
    try:
        for info in macos_ffi.window_list():
            if info.window_id == int(window_id):
                return info.pid == int(pid)
    except Exception:
        logger.debug("sky_click: window re-check failed", exc_info=True)
        return False
    return other_space_macos.find(window_id, pid) is not None


def sky_click(
    *,
    pid: int,
    window_id: int,
    screen_x: float,
    screen_y: float,
    window_x: float,
    window_y: float,
    window_width: float,
    window_height: float,
    window_origin: "tuple[float, float]",
    click_count: int = 1,
    button: str = _LEFT_BUTTON,
) -> None:
    """Click ``(screen_x, screen_y)`` in a BACKGROUND window, without raising it.

    *window_x* / *window_y* are the same point expressed in the window's own
    top-left coordinates; the window server routes by the window-local point, so
    both are required and the caller (the driver) computes the conversion from the
    window's live rect: *window_origin* is that rect's top-left, and *window_width* /
    *window_height* its size.

    The click waits for the process's one dispatch lock, then for the synthetic focus
    to settle. So the rect is read again after both, right before the first event is
    posted (``apps_macos.window_changed``), and any difference from the rect the local
    point came from refuses, with no mouse event sent and the focus released: a window
    that moved or resized meanwhile would take the click at another place in it. So does a
    title that may not be driven: a window keeps its id and its rect when its tab changes.
    The recipe takes a moment before it comes to the point, so both are read once more right
    before the first press there, and then nothing is pressed in the window.

    Contracted to raise :class:`ComputerUseError` — never a ctypes error and never
    an ``OSError`` — so ``macos_driver``'s ``_guarded`` seam turns every failure
    into a model-readable refusal that names ``app_post`` as the alternative.

    **Does not move the operator's pointer** and does not change which app is
    frontmost. It DOES briefly mark the target window synthetically focused, and
    restores that afterwards; the restore runs even when the click sequence fails.
    Every event of the click is built before that focus flip, so one macOS cannot
    build refuses the click before the window server has been sent anything.
    """
    spi = _get_spi()
    capability = spi.capability
    if not capability.is_available:
        raise ComputerUseError(_REFUSAL_UNAVAILABLE.format(reason=capability.reason))
    if not int(window_id):
        raise ComputerUseError(_REFUSAL_NO_WINDOW_ID)
    for value in (screen_x, screen_y, window_x, window_y):
        if not _finite(value):
            raise ComputerUseError(_REFUSAL_OUTSIDE_WINDOW)
    if window_width <= 0 or window_height <= 0:
        raise ComputerUseError(_REFUSAL_OUTSIDE_WINDOW)
    if not (0 <= window_x <= window_width and 0 <= window_y <= window_height):
        raise ComputerUseError(_REFUSAL_OUTSIDE_WINDOW)

    left, top = window_origin
    rect = (float(left), float(top), float(window_width), float(window_height))
    recipe = click_recipe(click_count, button)
    # Serialized: the synthetic-focus flip is global window-server state.
    with served_call.turn(_dispatch_lock):
        if not _window_is_current(window_id, pid):
            raise ComputerUseError(_REFUSAL_STALE_WINDOW)
        with _built_recipe(
            spi,
            recipe,
            pid=pid,
            window_id=window_id,
            screen=(screen_x, screen_y),
            window=(window_x, window_y),
        ) as built:
            served_call.check()
            focused, earlier = False, apps_macos.borrowed_fronts.get(int(pid))

            def confirm() -> None:
                """Raise when the window may not be pressed now. Stop is looked at last."""
                served_call.check()
                changed = apps_macos.window_changed(window_id, pid, rect)
                if changed:
                    raise ComputerUseError(_REFUSALS_WINDOW_CHANGED[changed])
                served_call.check_over()

            try:
                focused = _begin_synthetic_focus(spi, pid=pid, window_id=window_id)
                confirm()
                with served_call.asking_last(lambda: None):
                    _post_recipe(spi, built, pid=pid, confirm=confirm)
            finally:
                try:
                    if focused:
                        # SkyLight delivery is asynchronous: drop focus too early and a
                        # renderer that hit-tests independently never sees the final
                        # mouse-up, so the click
                        # registers as a press with no release.
                        time.sleep(_DELAY_BEFORE_FOCUS_RELEASE)
                        _end_synthetic_focus(spi, pid=pid, window_id=window_id)
                finally:
                    late = focused and spi.get_front_process is not None
                    _follow(pid, _late_release(spi, pid) if late else earlier)


def click_at(
    app: AppRef,
    point: "tuple[float, float]",
    bounds: "tuple[float, float, float, float]",
    *,
    count: int,
    button: str,
) -> None:
    """:func:`sky_click` at the screen *point* of *app*'s window, whose live rect is *bounds*.

    The window server ignores the screen point on this path and routes by the window-local
    one, so passing the screen point twice would click the wrong place, off by the window's
    origin. Both are sent, since that is the shape it was observed to accept. *button* is
    passed and never assumed: a right click must open the context menu, not activate the
    control in a window the user cannot see.
    """
    left, top, width, height = bounds
    sky_click(
        pid=app.pid,
        window_id=app.window_id,
        screen_x=point[0],
        screen_y=point[1],
        window_x=point[0] - left,
        window_y=point[1] - top,
        window_width=width,
        window_height=height,
        window_origin=(left, top),
        click_count=count,
        button=button,
    )


@contextmanager
def key_window(pid: int, window_id: int) -> "Iterator[bool]":
    """Make *window_id* the key window of background app *pid* for the block.

    Yields True while it is borrowed. Yields False, with nothing changed, when there is
    nothing to borrow or no way to: the app is in front, no window id, a window that is
    neither on the screen nor on another Space (minimized, hidden), or a macOS without the
    private symbols. The caller then sends its input as it is. Raises, for nothing to be sent, when the window is gone
    or another app's, since the input would go to another window of *pid*, and when macOS
    refuses the borrow or does not say which app is in front, since the app would damage
    the input.

    Nothing is raised, the app in front stays in front, and the user's keys still go to
    it: the records reach *pid* alone. The caller waits, inside the block, until the app
    has worked through what it was sent, since input it reads after the release is lost.
    """
    spi = _get_spi()
    if not spi.capability.is_available or spi.get_front_process is None or not int(window_id):
        yield False
        return
    with served_call.turn(_dispatch_lock):
        if not _window_is_current(window_id, pid):
            identity = macos_ffi.window_identity(window_id)
            if identity is None or identity.pid != int(pid):
                raise ComputerUseError(_REFUSAL_KEY_WINDOW_GONE)
            yield False
            return
        in_front = _is_front_process(spi, pid)
        if in_front is None:
            raise ComputerUseError(_REFUSAL_KEY_WINDOW)
        if in_front:
            yield False
            return
        for answer in list(apps_macos.borrowed_fronts.values()):
            answer()  # one kept from an earlier borrow goes once it is over
        served_call.check()
        begun, released, earlier = False, True, _answer_for(spi, pid)
        try:
            try:
                _activate(spi, pid=pid, window_id=window_id)
                begun = True
                served_call.current().borrowed()
                psn = _process_serial_number(spi, pid)
                for record in key_window_records(window_id):
                    _post_activation(spi, psn, record)
            except ComputerUseError as exc:
                raise ComputerUseError(_REFUSAL_KEY_WINDOW) from exc
            time.sleep(_DELAY_FOCUS_SETTLE)
            yield True
        finally:
            try:
                if begun:
                    # Given back only on a clear no: the user may have brought the app
                    # forward meanwhile, and the focus is then theirs.
                    in_front = _is_front_process(spi, pid)
                    released = in_front is True
                    if in_front is False:
                        _end_synthetic_focus(spi, pid=pid, window_id=window_id)
                        released = _await_released(pid)
            finally:
                # One not released still calls itself in front and goes on being answered for.
                if begun:
                    earlier = None if released else _late_release(spi, pid)
                _follow(pid, earlier)


_Answer = Callable[[], "bool | None"]


def _answer_for(spi: _SkyLightSPI, pid: int) -> "_Answer | None":
    """Let the window server say whether *pid* is in front, and return who said so before.

    Called before the app is told anything: from then on it calls itself frontmost.
    """
    earlier = apps_macos.borrowed_fronts.get(int(pid))
    apps_macos.borrowed_fronts[int(pid)] = lambda: _is_front_process(spi, pid)
    return earlier


def _follow(pid: int, answer: "_Answer | None") -> None:
    """Let *answer* say it from here on, or the app itself for ``None``."""
    apps_macos.borrowed_fronts.pop(int(pid), None)
    if answer is not None:
        apps_macos.borrowed_fronts[int(pid)] = answer


def _is_front_process(spi: _SkyLightSPI, pid: int) -> "bool | None":
    """Is *pid* really in front, as the window server has it? ``None`` when unreadable.

    The app itself says so too while it is borrowed. True means that the user brought it
    forward meanwhile, and the focus is then theirs to keep.
    """
    if spi.get_front_process is None:
        return None
    try:
        front = (c_uint8 * _PSN_SIZE)()
        if int(spi.get_front_process(ctypes.cast(front, c_void_p))) != 0:
            return None
        return bytes(front) == _process_serial_number(spi, pid)
    except Exception:
        logger.debug("key_window: the front process could not be read", exc_info=True)
        return None


def _late_release(spi: _SkyLightSPI, pid: int) -> "Callable[[], bool | None]":
    """:func:`_is_front_process` after a borrow whose end the app has not confirmed.

    Takes itself, and no newer borrow's answer, away once the app says that it is not in
    front, or is gone.
    """

    def answer() -> "bool | None":
        if apps_macos.reads_as_frontmost(pid) is False or not macos_ffi.executable_path(pid):
            if apps_macos.borrowed_fronts.get(int(pid)) is answer:
                del apps_macos.borrowed_fronts[int(pid)]
        return _is_front_process(spi, pid)

    return answer


def _await_released(pid: int) -> bool:
    """Wait until *pid* says that it is not in front, for at most a second. Did it?"""
    deadline = time.monotonic() + _FOCUS_RELEASE_WAIT_SECS
    while apps_macos.reads_as_frontmost(pid) is not False:
        if time.monotonic() >= deadline:
            return False
        time.sleep(_FOCUS_RELEASE_POLL_SECS)
    return True


def _finite(value: float) -> bool:
    return value == value and value not in (float("inf"), float("-inf"))


@contextmanager
def _built_recipe(
    spi: _SkyLightSPI,
    recipe: "tuple[SkyClickStep, ...]",
    *,
    pid: int,
    window_id: int,
    screen: "tuple[float, float]",
    window: "tuple[float, float]",
) -> "Iterator[list[tuple[SkyClickStep, c_void_p]]]":
    """Build and stamp every event of *recipe*, then release them and their source.

    The same rule as every other macOS gesture (``macos_ffi._built``): a down posted
    before its up exists leaves the target holding a button when that up comes back
    NULL. :func:`sky_click` enters this before it flips window focus, so one event
    macOS cannot build, or one stamp that raises, refuses the click before the window
    server has been sent an activation record or a mouse event.
    """
    libs = macos_ffi._frameworks()
    # The HID source, NOT the private source every other path in this package
    # uses. The window server's routing of these private fields is only observed
    # to work with a HID-state source; a private-source event is delivered but
    # ignored. The usual modifier-inheritance hazard does not apply because the
    # flags are explicitly zeroed on every event below.
    source = c_void_p(libs.cg.CGEventSourceCreate(_K_CG_EVENT_SOURCE_STATE_HID))
    if not source:
        raise ComputerUseError(_REFUSAL_EVENT)
    click_group = int(time.monotonic_ns() % _CLICK_GROUP_MODULUS)
    button_number, _down, _up, _dragged = macos_ffi.mouse_button_codes(_LEFT_BUTTON)

    def build(step: SkyClickStep) -> "c_void_p | None":
        point = screen if step.at_target else _PRIMER_POINT
        event = c_void_p(
            libs.cg.CGEventCreateMouseEvent(
                source,
                c_uint32(int(step.event_type)),
                macos_ffi.CGPoint(float(point[0]), float(point[1])),
                c_uint32(int(button_number)),
            )
        )
        if not event:
            return None
        # Released here when a setter raises, because no caller holds it yet.
        try:
            libs.cg.CGEventSetFlags(event, ctypes.c_uint64(0))
            _stamp(
                spi,
                event,
                pid=pid,
                window_id=window_id,
                local=window if step.at_target else _PRIMER_POINT,
                click_state=step.click_state,
                phase=step.phase,
                click_group=click_group,
            )
        except BaseException:
            libs.cf.CFRelease(event)
            raise
        return event

    try:
        with macos_ffi._built(libs, recipe, build, _REFUSAL_EVENT) as built:
            yield built
    finally:
        libs.cf.CFRelease(source)


def _post_recipe(
    spi: _SkyLightSPI,
    built: "Sequence[tuple[SkyClickStep, c_void_p]]",
    *,
    pid: int,
    confirm: "Callable[[], None]",
) -> None:
    """Post every event :func:`_built_recipe` built, in order, and each of them once.

    Through the same poster as every other macOS gesture (``macos_ffi._post_built``),
    so the last up is posted whenever a press is out, and each step settles for its
    own ``delay_after``.

    *confirm* raises when the window may not be pressed any more. It is asked right before the
    first press at the point: by then the click's own move can have made a control show there, and
    a browser another tab. Before the second one only a Stop or another reading of the window
    counts (``served_call.asking_last``): the app can be busy with the first and give no title.

    The public per-pid post is only for a macOS without the private one, never a second one:
    both reach the app, so it would hear every press twice.
    """
    post = spi.post_to_pid or macos_ffi._frameworks().cg.CGEventPostToPid

    def deliver(step: SkyClickStep, event: c_void_p) -> None:
        if step.at_target and step.click_state == 1 and macos_ffi._mouse_presses(step.event_type):
            confirm()
        post(int(pid), event)

    macos_ffi._post_built(
        built,
        deliver,
        presses=lambda step: macos_ffi._mouse_presses(step.event_type),
        pause=lambda step: step.delay_after,
        control="left mouse button",
        gesture="click",
    )


def _stamp(
    spi: _SkyLightSPI,
    event: c_void_p,
    *,
    pid: int,
    window_id: int,
    local: "tuple[float, float]",
    click_state: int,
    phase: int,
    click_group: int,
) -> None:
    """Write the private routing fields onto one event."""
    wid = int(window_id)
    fields = (
        (_FIELD_GESTURE_PHASE, int(phase)),
        (_FIELD_CLICK_STATE, int(click_state)),
        (_FIELD_BUTTON_NUMBER, 0),
        (_FIELD_SUBTYPE, _EVENT_SUBTYPE_WINDOWED),
        (_FIELD_TARGET_PID, int(pid)),
        (_FIELD_WINDOW_NUMBER, wid),
        (_FIELD_CLICK_GROUP_ID, int(click_group)),
        # Both "what is under the pointer" fields name the TARGET window: that is
        # the lie that makes the window server route to a background window.
        (_FIELD_WINDOW_UNDER_POINTER, wid),
        (_FIELD_HANDLING_WINDOW_UNDER_POINTER, wid),
    )
    for field_id, value in fields:
        spi.set_int_field(event, c_uint32(field_id), c_int64(value))
    spi.set_window_location(event, c_double(local[0]), c_double(local[1]))


def _process_serial_number(spi: _SkyLightSPI, pid: int) -> bytes:
    """Resolve *pid* to a ProcessSerialNumber, or raise a refusal."""
    buffer = (c_uint8 * _PSN_SIZE)()
    status = int(spi.get_process_for_pid(c_int32(int(pid)), buffer))
    if status != 0:
        raise ComputerUseError(_REFUSAL_PSN.format(pid=pid, status=status))
    return bytes(buffer)


def _post_activation(spi: _SkyLightSPI, psn: bytes, record: bytes) -> None:
    psn_buf = (c_uint8 * len(psn)).from_buffer_copy(psn)
    rec_buf = (c_uint8 * len(record)).from_buffer_copy(record)
    status = int(
        spi.post_event_record(
            ctypes.cast(psn_buf, c_void_p),
            ctypes.cast(rec_buf, POINTER(c_uint8)),
        )
    )
    if status != 0:
        raise ComputerUseError(_REFUSAL_FOCUS.format(status=status))


def _begin_synthetic_focus(spi: _SkyLightSPI, *, pid: int, window_id: int) -> bool:
    """Mark the target window synthetically focused. Returns whether to undo it.

    Skipped when the target is ALREADY frontmost: flipping focus it already has
    would be a no-op followed by a deactivate that takes real focus away. Skipped too
    when that cannot be read, for the same reason: the click may then go unnoticed by
    a background renderer, which the refreshed tree shows, while a release of the
    operator's own frontmost app takes their focus away and nothing reports it.

    In front, but with the keyboard in a panel of another app (:func:`_keys_elsewhere`),
    a renderer drops the click, and the record that it is active is no news to it. So it
    hears first that it is not. It ends active, as it was, so there is nothing to undo,
    and the panel keeps the keyboard.
    """
    front = apps_macos.is_frontmost(pid)
    if front and _keys_elsewhere(pid):
        psn = _process_serial_number(spi, pid)
        _post_activation(spi, psn, activation_record(window_id, focused=False))
        time.sleep(_DELAY_FOCUS_SETTLE)
        try:
            _activate(spi, pid=pid, window_id=window_id)
        except ComputerUseError:
            # Not left with the word that it is inactive.
            _activate(spi, pid=pid, window_id=window_id)
    if front is not False:
        return False
    if spi.get_front_process is not None:
        _answer_for(spi, pid)
    _activate(spi, pid=pid, window_id=window_id)
    return True


def _keys_elsewhere(pid: int) -> bool:
    """Does another app than *pid* have the keyboard? ``False`` when that cannot be read.

    A panel can take it without its app coming to the front, as Kiro Crew's own does.
    """
    with (
        macos_ffi.ax_system_wide() as everything,
        macos_ffi.ax_owned_attr(everything, "AXFocusedApplication") as (app, _err),
    ):
        return macos_ffi.ax_pid(app) not in (0, int(pid))


def _activate(spi: _SkyLightSPI, *, pid: int, window_id: int) -> None:
    psn = _process_serial_number(spi, pid)
    _post_activation(spi, psn, activation_record(window_id, focused=True))
    time.sleep(_DELAY_FOCUS_SETTLE)


def _end_synthetic_focus(spi: _SkyLightSPI, *, pid: int, window_id: int) -> None:
    """Undo :func:`_begin_synthetic_focus`. Best-effort; never raises.

    Swallowing here is deliberate: the click already happened, so raising would
    replace a successful action with an error. A failed restore leaves the target
    marked focused, which the next real click corrects.
    """
    try:
        psn = _process_serial_number(spi, pid)
        _post_activation(spi, psn, activation_record(window_id, focused=False))
        time.sleep(_DELAY_FOCUS_SETTLE)
    except Exception:
        logger.debug("sky_click: releasing synthetic focus failed", exc_info=True)


__all__ = [
    "MAX_SKY_CLICK_COUNT",
    "MIN_SKY_CLICK_COUNT",
    "SkyClickStep",
    "SkyLightCapability",
    "activation_record",
    "click_at",
    "available",
    "click_recipe",
    "key_window",
    "key_window_records",
    "on_current_space",
    "on_no_space",
    "on_other_spaces",
    "sky_click",
]
