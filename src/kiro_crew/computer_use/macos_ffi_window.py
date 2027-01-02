"""CoreGraphics windows in :mod:`kiro_crew.computer_use.macos_ffi`.

The on-screen window list (the package's one app and pid resolution), one window's
identity read by id, whether this process has a GUI session at all and whether that
session's screen is locked, a pid's executable path through ``proc_pidpath``, the
bounds of the display under a point, the process facts the responsible-app reading
needs (the process table, a pid's parent and flags, and macOS's responsibility record),
and the in-process capture of one window: the CoreGraphics image, the blank-frame check
over its pixels, the ImageIO JPEG encode, the JPEG size check and the default spool
directory.

:mod:`kiro_crew.computer_use.macos_ffi` stays the import path and the patch surface for
every name defined here.
"""

from __future__ import annotations

import ctypes
import os
import struct
import tempfile
from contextlib import contextmanager
from ctypes import c_double, c_int32, c_uint32, c_void_p
from typing import Any, Callable, Container, Iterator

from kiro_crew.computer_use import blank_frame
from kiro_crew.computer_use.blank_frame import NO_ALPHA, BlankFrame, PixelLayout
from kiro_crew.computer_use.capture_identity import WindowIdentity
from kiro_crew.computer_use.macos_ffi_bind import (
    CG_BOUNDS_H,
    CG_BOUNDS_W,
    CG_BOUNDS_X,
    CG_BOUNDS_Y,
    CG_DISPLAYS_PER_POINT,
    CG_WINDOW_ALPHA,
    CG_WINDOW_BOUNDS,
    CG_WINDOW_LAYER,
    CG_WINDOW_LAYER_NORMAL,
    CG_WINDOW_NAME,
    CG_WINDOW_NUMBER,
    CG_WINDOW_OWNER_NAME,
    CG_WINDOW_OWNER_PID,
    IO_KEY_LOSSY_QUALITY,
    IO_KEY_MAX_PIXEL_SIZE,
    K_CF_NUMBER_DOUBLE,
    K_CF_NUMBER_SINT32,
    K_CF_STRING_ENCODING_UTF8,
    K_CG_ERROR_SUCCESS,
    K_CG_NULL_WINDOW_ID,
    K_CG_WINDOW_IMAGE_BOUNDS_IGNORE_FRAMING,
    K_CG_WINDOW_LIST_ALL,
    K_CG_WINDOW_LIST_EXCLUDE_DESKTOP,
    K_CG_WINDOW_LIST_INCLUDING_WINDOW,
    K_CG_WINDOW_LIST_ON_SCREEN_ONLY,
    PROC_BSDSHORTINFO_FLAGS_OFFSET,
    PROC_BSDSHORTINFO_PPID_OFFSET,
    PROC_BSDSHORTINFO_SIZE,
    PROC_PIDPATH_MAX,
    PROC_PIDT_SHORTBSDINFO,
    UTI_JPEG,
    CGPoint,
    CGRect,
    CGSize,
    WindowInfo,
    _frameworks,
    cg_session_dictionary_function,
    logger,
    responsible_pid_function,
    type_ids,
)
from kiro_crew.computer_use.macos_ffi_cf import (
    _cf_type_dict,
    cf_array_items,
    cf_bool_value,
    cf_is,
    cf_number_double,
    cf_number_int,
    cf_string,
    cf_string_value,
)
from kiro_crew.computer_use.types import SCREENSHOT_DIR_NAME

# ── CoreGraphics: window list ──


def window_list(*, titles: bool = True) -> list[WindowInfo]:
    """Enumerate on-screen windows, excluding desktop elements.

    *titles* false reads no window's title: each is ``""``.

    This list is the ONLY app/pid resolution mechanism in the package. A
    process-name search returns short-lived helper processes: ``pgrep -n
    "Google Chrome"`` answered 47492 (a helper that answered ``-25204`` to every
    attribute read and then exited) while the real browser was 637, and Slack's
    helper 1614 shadowed the real 942. The pid that owns a visible, layer-0
    window is the one whose accessibility tree is populated.
    """
    return _listed(K_CG_WINDOW_LIST_ON_SCREEN_ONLY, titles=titles)


def all_windows(
    *, titles: bool = True, among: "Callable[[list[int]], Container[int]] | None" = None
) -> list[WindowInfo]:
    """Every window of the session, on the screen or not, excluding desktop elements.

    Minimized and hidden windows, those of other Spaces and helpers on no Space are all in
    it, with nothing that tells them apart, so only ``other_space_macos`` and
    ``point_guard_macos.window_above_target`` read it.

    A session has hundreds of them. *among* gets the ids of those on the normal layer and
    answers which ones are wanted. The others are left out, and nothing more is read of them.
    """
    return _listed(K_CG_WINDOW_LIST_ALL, titles=titles, among=among)


def _listed(
    option: int,
    *,
    titles: bool,
    among: "Callable[[list[int]], Container[int]] | None" = None,
) -> list[WindowInfo]:
    libs = _frameworks()
    info = c_void_p(
        libs.cg.CGWindowListCopyWindowInfo(
            option | K_CG_WINDOW_LIST_EXCLUDE_DESKTOP, K_CG_NULL_WINDOW_ID
        )
    )
    if not info:
        return []
    try:
        dict_type = type_ids().dictionary
        entries = [entry for entry in cf_array_items(info) if cf_is(entry, dict_type)]
        if among is not None:
            normal = [
                (_dict_int(entry, CG_WINDOW_NUMBER), entry)
                for entry in entries
                if (_dict_int(entry, CG_WINDOW_LAYER) or 0) == CG_WINDOW_LAYER_NORMAL
            ]
            wanted = among([window_id for window_id, _entry in normal if window_id is not None])
            entries = [entry for window_id, entry in normal if window_id in wanted]
        found = (_window_info(entry, titles=titles) for entry in entries)
        return [window for window in found if window is not None]
    finally:
        # The window list is a "Copy" API: we own the array and must release it,
        # even if a malformed entry raised on the way through.
        libs.cf.CFRelease(info)


def _window_info(entry: Any, *, titles: bool = True) -> "WindowInfo | None":
    """One window dictionary as a :class:`WindowInfo`; ``None`` without an id and a pid."""
    window_id = _dict_int(entry, CG_WINDOW_NUMBER)
    pid = _dict_int(entry, CG_WINDOW_OWNER_PID)
    if window_id is None or pid is None:
        return None
    bounds = _dict_bounds(entry, empty=True)
    return WindowInfo(
        window_id=window_id,
        pid=pid,
        owner_name=_dict_str(entry, CG_WINDOW_OWNER_NAME),
        title=_dict_str(entry, CG_WINDOW_NAME) if titles else "",
        layer=_dict_int(entry, CG_WINDOW_LAYER) or 0,
        bounds=bounds if bounds is not None and min(bounds[2:]) > 0.0 else None,
        unread=bounds is None,
        alpha=_dict_float(entry, CG_WINDOW_ALPHA),
    )


def window_identity(window_id: int) -> "WindowIdentity | None":
    """One window's owner pid, layer and bounds as they are now, or ``None``.

    ``CGWindowListCreateDescriptionFromArray`` describes exactly the ids it is handed,
    on screen or not, so a capture re-checks its one window without listing them all.
    The id goes in a CFArray of raw ``CGWindowID`` values with no callbacks, the shape
    the call reads. ``None`` when the window is gone, the entry names another id, or its
    owner or bounds cannot be read: a capture is checked against a window that was read,
    never a guessed one. Both arrays follow the Create Rule and are released here.
    """
    libs = _frameworks()
    wanted = int(window_id)
    ids = (c_void_p * 1)(wanted)
    request = c_void_p(libs.cf.CFArrayCreate(None, ids, 1, None))
    if not request:
        return None
    try:
        described = c_void_p(libs.cg.CGWindowListCreateDescriptionFromArray(request))
    finally:
        libs.cf.CFRelease(request)
    if not described:
        return None
    try:
        dict_type = type_ids().dictionary
        for entry in cf_array_items(described):
            window = _window_info(entry) if cf_is(entry, dict_type) else None
            if window is not None and window.window_id == wanted and window.bounds is not None:
                return WindowIdentity(
                    pid=window.pid, layer=window.layer, bounds=window.bounds, title=window.title
                )
        return None
    finally:
        libs.cf.CFRelease(described)


def _entry_value(entry: Any, key: str) -> Any:
    """What a window-list dictionary has for *key*, borrowed from it, or ``None``."""
    libs = _frameworks()
    ref = libs.entry_keys.get(key)
    if not ref:
        ref = libs.cf.CFStringCreateWithCString(
            None, key.encode("utf-8"), K_CF_STRING_ENCODING_UTF8
        )
        if not ref:
            return None
        libs.entry_keys[key] = ref
    return libs.cf.CFDictionaryGetValue(entry, ref)


def _dict_int(entry: Any, key: str) -> "int | None":
    """Read an int out of a window-list dictionary."""
    return cf_number_int(_entry_value(entry, key))


def _dict_str(entry: Any, key: str) -> str:
    """Read a string out of a window-list dictionary."""
    return cf_string_value(_entry_value(entry, key))


def _dict_float(entry: Any, key: str) -> "float | None":
    """Read a float out of a CFDictionary (the bounds sub-dictionary)."""
    return cf_number_double(_entry_value(entry, key))


def _dict_bounds(entry: Any, *, empty: bool = False) -> "tuple[float, float, float, float] | None":
    """Read ``kCGWindowBounds`` as ``(x, y, w, h)`` in TOP-LEFT coordinates.

    Returns ``None`` — never a partial or zero rect — when the key is missing or
    any component is unreadable. A caller uses this to decide whether a screen
    point belongs to an authorized application, so "unknown" must be
    distinguishable from "a rect at the origin": the latter would silently claim
    the top-left corner of the display. *empty* true returns one of no size as well.
    """
    raw = _entry_value(entry, CG_WINDOW_BOUNDS)
    if not cf_is(raw, type_ids().dictionary):
        return None
    x = _dict_float(raw, CG_BOUNDS_X)
    y = _dict_float(raw, CG_BOUNDS_Y)
    width = _dict_float(raw, CG_BOUNDS_W)
    height = _dict_float(raw, CG_BOUNDS_H)
    # Read into four names rather than a comprehension so the None-checks actually
    # narrow the types (a list comprehension keeps them ``float | None`` no matter
    # what the ``any(... is None)`` guard proved).
    if x is None or y is None or width is None or height is None:
        return None
    if not empty and (width <= 0.0 or height <= 0.0):
        return None
    return (x, y, width, height)


def executable_path(pid: int) -> str:
    """Absolute executable path of *pid* via ``proc_pidpath``, or ``""``.

    ``proc_pidpath`` rather than reading ``/proc`` (which macOS does not have) or
    shelling out to ``ps``: it is a single syscall, needs no subprocess, and
    measured under 1ms. Returns ``""`` for a dead pid or a process we cannot
    inspect — never raises, because this feeds identity resolution, and a failure
    there must produce "identity unknown" (which the governance gate DENIES), not
    an exception.
    """
    libs = _frameworks()
    buf = ctypes.create_string_buffer(PROC_PIDPATH_MAX)
    written = int(libs.proc.proc_pidpath(int(pid), buf, PROC_PIDPATH_MAX))
    if written <= 0:
        return ""
    return buf.value.decode("utf-8", "replace")


def display_bounds_at(x: float, y: float) -> "tuple[float, float, float, float] | None":
    """``(left, top, width, height)`` of the display holding ``(x, y)``, or ``None``.

    ``CGGetDisplaysWithPoint`` for the display id, then ``CGDisplayBounds`` for its rect,
    in the same top-left global coordinates as the window list's bounds. ``None`` when
    the call fails, when no display holds the point, or when the rect is empty. The
    real-pointer guard refuses on ``None``: it needs this rect to identify the Dock's
    backing window and to keep a click out of a display corner.
    """
    libs = _frameworks()
    display = c_uint32(0)
    count = c_uint32(0)
    err = int(
        libs.cg.CGGetDisplaysWithPoint(
            CGPoint(float(x), float(y)),
            CG_DISPLAYS_PER_POINT,
            ctypes.byref(display),
            ctypes.byref(count),
        )
    )
    if err != K_CG_ERROR_SUCCESS or int(count.value) < 1:
        return None
    rect = libs.cg.CGDisplayBounds(int(display.value))
    width, height = float(rect.size.width), float(rect.size.height)
    if width <= 0.0 or height <= 0.0:
        return None
    return (float(rect.origin.x), float(rect.origin.y), width, height)


#: The most displays :func:`active_displays` reads.
MAX_DISPLAYS = 16


def active_displays() -> "dict[int, tuple[float, float, float, float]]":
    """``(left, top, width, height)`` of every display that is on by its id, the main one first.

    In the window list's top-left global coordinates, so the main display's corner is
    ``(0, 0)``. Empty when the list or one display's bounds cannot be read: a caller that
    draws on the answer must not draw on part of it.
    """
    libs = _frameworks()
    ids = (c_uint32 * MAX_DISPLAYS)()
    count = c_uint32(0)
    if int(libs.cg.CGGetActiveDisplayList(MAX_DISPLAYS, ids, ctypes.byref(count))):
        return {}
    out = {}
    for display in ids[: min(int(count.value), MAX_DISPLAYS)]:
        rect = libs.cg.CGDisplayBounds(int(display))
        width, height = float(rect.size.width), float(rect.size.height)
        if width <= 0.0 or height <= 0.0:
            return {}
        out[int(display)] = (float(rect.origin.x), float(rect.origin.y), width, height)
    return out


#: The most pids :func:`all_pids` reads. A Mac runs a thousand or two; the cap bounds
#: the buffer whatever the first count call answers.
MAX_LISTED_PIDS = 16384


def all_pids() -> list[int]:
    """Every pid in the process table through ``proc_listallpids``, or ``[]``.

    The first call with no buffer answers the count; the buffer is sized with room for
    processes started in between and capped at :data:`MAX_LISTED_PIDS`.
    """
    libs = _frameworks()
    count = int(libs.proc.proc_listallpids(None, 0))
    if count <= 0:
        return []
    capacity = min(count + 64, MAX_LISTED_PIDS)
    buf = (ctypes.c_int * capacity)()
    filled = int(libs.proc.proc_listallpids(buf, ctypes.sizeof(buf)))
    return [int(pid) for pid in buf[: max(0, min(filled, capacity))] if pid > 0]


def process_parent_and_flags(pid: int) -> tuple[int, int] | None:
    """``(ppid, flags)`` of *pid* from ``PROC_PIDT_SHORTBSDINFO``, or ``None``.

    The short form answers for a process another user owns, which the full BSD info
    flavor refuses. ``None`` for a dead pid or a short read.
    """
    libs = _frameworks()
    buf = ctypes.create_string_buffer(PROC_BSDSHORTINFO_SIZE)
    written = int(
        libs.proc.proc_pidinfo(int(pid), PROC_PIDT_SHORTBSDINFO, 0, buf, PROC_BSDSHORTINFO_SIZE)
    )
    if written != PROC_BSDSHORTINFO_SIZE:
        return None
    (ppid,) = struct.unpack_from("<I", buf.raw, PROC_BSDSHORTINFO_PPID_OFFSET)
    (flags,) = struct.unpack_from("<I", buf.raw, PROC_BSDSHORTINFO_FLAGS_OFFSET)
    return int(ppid), int(flags)


def responsible_pid(pid: int) -> int:
    """The pid macOS records as responsible for *pid*, or ``-1``.

    ``-1`` when the lookup is missing on this macOS or the record cannot be read (a
    dead pid, or a process another user owns).
    """
    lookup = responsible_pid_function()
    if lookup is None:
        return -1
    answer = int(lookup(int(pid)))
    return answer if answer > 0 else -1


# ── CoreGraphics + ImageIO: in-process window capture ──


#: The session dictionary's key for a locked screen. It is not in Apple's public
#: headers, so ``test_computer_use_skylight`` pins it to this one file.
_SESSION_SCREEN_LOCKED_KEY = "CGSSessionScreenIsLocked"


@contextmanager
def _session_dictionary() -> Iterator["c_void_p | None"]:
    """This process's GUI session dictionary for the block, released after it.

    ``CGSessionCopyCurrentDictionary`` is a Create-Rule copy. Yields ``None`` when this
    macOS has no such symbol, and a NULL ``c_void_p`` for a caller outside a Quartz GUI
    session, the documented answer there.
    """
    copy = cg_session_dictionary_function()
    if copy is None:
        yield None
        return
    ref = c_void_p(copy())
    try:
        yield ref
    finally:
        if ref:
            _frameworks().cf.CFRelease(ref)


def session_dictionary_present() -> "bool | None":
    """Whether CoreGraphics gives this process a GUI session dictionary.

    ``True`` when it returns one, ``False`` on NULL, ``None`` when this macOS has no
    such symbol. Raises when the frameworks cannot load, which the caller reads as
    unknown too.
    """
    with _session_dictionary() as ref:
        return None if ref is None else bool(ref)


def session_screen_locked() -> "bool | None":
    """Whether this process's GUI session says its screen is locked.

    Read from the session dictionary on every call, because the Mac can be locked or
    unlocked at any moment. The value is read as a CFBoolean or a CFNumber, so either
    way of storing it reads the same: ``True`` for true or nonzero, ``False`` for false
    or zero and when the key is absent (macOS sets it while the screen is locked).
    ``None`` when there is no dictionary to read or the value has another type. Raises
    when the frameworks cannot load.
    """
    with _session_dictionary() as ref:
        if not ref:
            return None
        with cf_string(_SESSION_SCREEN_LOCKED_KEY) as key:
            if not key:
                return None
            # Get Rule: the value belongs to the dictionary, which is alive until the
            # outer block ends, after both reads below.
            value = _frameworks().cf.CFDictionaryGetValue(ref, key)
        if not value:
            return False
        flag = cf_bool_value(value)
        if flag is not None:
            return flag
        number = cf_number_double(value)
        return None if number is None else number != 0


def preflight_screen_capture() -> bool:
    """``CGPreflightScreenCaptureAccess()`` — ADVISORY. See :mod:`permissions`.

    The request variant is deliberately not bound: it pops a system dialog from
    the calling process, which from a background sidecar is an unattributable
    prompt.
    """
    return bool(_frameworks().cg.CGPreflightScreenCaptureAccess())


# ``CGBitmapInfo`` fields (CGImage.h): the alpha info, the float flag, the byte order and
# the pixel format.
_CG_ALPHA_INFO_MASK = 0x1F
_CG_FLOAT_COMPONENTS = 0x100
_CG_BYTE_ORDER_MASK = 0x7000
_CG_BYTE_ORDER_32_LITTLE = 0x2000
_CG_BYTE_ORDER_32_BIG = 0x4000
_CG_PIXEL_FORMAT_MASK = 0xF0000
#: Alpha infos whose alpha or spare byte comes first in component order (premultiplied
#: first, first, none-skip-first), and last (premultiplied last, last, none-skip-last).
_CG_ALPHA_FIRST = frozenset({2, 4, 6})
_CG_ALPHA_LAST = frozenset({1, 3, 5})
#: The two whose byte is spare rather than coverage (none-skip-last, none-skip-first).
_CG_ALPHA_SKIPPED = frozenset({5, 6})
_CG_BITS_PER_COMPONENT = 8
_CG_BITS_PER_PIXEL = 32


def _pixel_layout(
    *,
    width: int,
    height: int,
    stride: int,
    bits_per_component: int,
    bits_per_pixel: int,
    bitmap_info: int,
) -> "PixelLayout | None":
    """Where a CGImage's colour bytes sit, or ``None`` for a layout the check does not read.

    Only 8-bit integer components packed four to a 32-bit pixel are read; 16-bit or
    float components, another pixel format or a pixel without an alpha or spare byte
    are not guessed at: the check reads nothing, and :func:`capture_window_jpeg`
    encodes such a frame unchecked. The alpha info says whether
    that byte comes first or last in component order, and a 32-bit little-endian byte
    order reverses the four bytes in memory, so the usual window capture
    (premultiplied first, little-endian) is B, G, R, A in memory. A spare byte is left
    out like any padding; a real alpha byte tells the check which pixels show nothing.
    """
    alpha_info = bitmap_info & _CG_ALPHA_INFO_MASK
    order = bitmap_info & _CG_BYTE_ORDER_MASK
    if (
        bits_per_component != _CG_BITS_PER_COMPONENT
        or bits_per_pixel != _CG_BITS_PER_PIXEL
        or bitmap_info & (_CG_FLOAT_COMPONENTS | _CG_PIXEL_FORMAT_MASK)
        or order not in (0, _CG_BYTE_ORDER_32_LITTLE, _CG_BYTE_ORDER_32_BIG)
        or alpha_info not in _CG_ALPHA_FIRST | _CG_ALPHA_LAST
    ):
        return None
    alpha_leads = (alpha_info in _CG_ALPHA_FIRST) != (order == _CG_BYTE_ORDER_32_LITTLE)
    alpha_at = 0 if alpha_leads else _CG_BITS_PER_PIXEL // 8 - 1
    return PixelLayout(
        width=width,
        height=height,
        stride=stride,
        bytes_per_pixel=_CG_BITS_PER_PIXEL // 8,
        colour_offset=1 if alpha_leads else 0,
        alpha_offset=NO_ALPHA if alpha_info in _CG_ALPHA_SKIPPED else alpha_at,
    )


def _image_has_content(image: c_void_p) -> "bool | None":
    """Whether a captured CGImage shows anything; ``None`` when its pixels cannot be read.

    The pixels are read in place from the CFData ``CGDataProviderCopyData`` returns,
    through a view over its bytes, so the frame is not copied again into Python, and a
    copy shorter than the layout says cannot be read. The CFData is released before
    returning; the provider is the image's own.
    """
    libs = _frameworks()
    layout = _pixel_layout(
        width=int(libs.cg.CGImageGetWidth(image)),
        height=int(libs.cg.CGImageGetHeight(image)),
        stride=int(libs.cg.CGImageGetBytesPerRow(image)),
        bits_per_component=int(libs.cg.CGImageGetBitsPerComponent(image)),
        bits_per_pixel=int(libs.cg.CGImageGetBitsPerPixel(image)),
        bitmap_info=int(libs.cg.CGImageGetBitmapInfo(image)),
    )
    if layout is None:
        return None
    provider = libs.cg.CGImageGetDataProvider(image)
    if not provider:
        return None
    pixels = c_void_p(libs.cg.CGDataProviderCopyData(provider))
    if not pixels:
        return None
    try:
        length = int(libs.cf.CFDataGetLength(pixels))
        address = ctypes.cast(libs.cf.CFDataGetBytePtr(pixels), c_void_p).value
        if length <= 0 or length < layout.stride * layout.height or not address:
            return None
        # ``cast("B")``: a ctypes array's view has the format ``<B``, which cannot be
        # indexed; ``B`` reads the same bytes as plain ints.
        view = memoryview((ctypes.c_ubyte * length).from_address(address)).cast("B")
        return blank_frame.has_content(view, layout)
    finally:
        libs.cf.CFRelease(pixels)


def capture_window_jpeg(window_id: int, *, max_px: int, quality: float) -> tuple[bytes, int, int]:
    """Capture one window's pixels and JPEG-encode them, entirely in-process.

    Returns ``(jpeg_bytes, width, height)``, or ``(b"", 0, 0)`` when the window
    cannot be captured (a closed or invalid window id yields a NULL image —
    verified, not a crash). ImageIO performs the downscale itself via
    ``kCGImageDestinationImageMaxPixelSize``, so there is **no subprocess and no
    image library**: no ``screencapture``, no Pillow, nothing for the spawn audit
    to account for and no optional dependency to degrade around.

    A null ``CGRect`` (all zeros) means "the window's own bounds", which is what
    keeps the capture scoped to ONE window rather than to the screen.

    The image's pixels are checked before anything is encoded (:mod:`blank_frame`): a
    frame in one colour, or fully transparent, raises :class:`BlankFrame`. One whose
    pixels cannot be read (a layout the check does not know, no pixel copy) is encoded
    as it is: the check drops a frame only on evidence that it shows nothing.

    Every CF/CG object is released in a ``finally`` — **including when
    ``Finalize`` returns False.** That branch is the easy one to get wrong: an
    early return on a failed encode is exactly when four objects leak, and it is
    also the branch a test exercises.
    """
    libs = _frameworks()
    image = c_void_p(
        libs.cg.CGWindowListCreateImage(
            CGRect(CGPoint(0.0, 0.0), CGSize(0.0, 0.0)),
            K_CG_WINDOW_LIST_INCLUDING_WINDOW,
            c_uint32(int(window_id)),
            K_CG_WINDOW_IMAGE_BOUNDS_IGNORE_FRAMING,
        )
    )
    if not image:
        return b"", 0, 0

    data: "c_void_p | None" = None
    dest: "c_void_p | None" = None
    options: "c_void_p | None" = None
    num_max: "c_void_p | None" = None
    num_quality: "c_void_p | None" = None
    try:
        shows = _image_has_content(image)
        if shows is None:
            logger.debug("the blank check could not read the pixels of window %s", window_id)
        elif not shows:
            raise BlankFrame
        data = c_void_p(libs.cf.CFDataCreateMutable(None, 0))
        if not data:
            return b"", 0, 0
        with cf_string(UTI_JPEG) as uti:
            if not uti:
                return b"", 0, 0
            dest = c_void_p(libs.io.CGImageDestinationCreateWithData(data, uti, 1, None))
        if not dest:
            return b"", 0, 0

        options = _cf_type_dict()
        if not options:
            return b"", 0, 0
        max_value = c_int32(int(max_px))
        num_max = c_void_p(
            libs.cf.CFNumberCreate(None, K_CF_NUMBER_SINT32, ctypes.byref(max_value))
        )
        quality_value = c_double(float(quality))
        num_quality = c_void_p(
            libs.cf.CFNumberCreate(None, K_CF_NUMBER_DOUBLE, ctypes.byref(quality_value))
        )
        max_key = c_void_p.in_dll(libs.io, IO_KEY_MAX_PIXEL_SIZE)
        quality_key = c_void_p.in_dll(libs.io, IO_KEY_LOSSY_QUALITY)
        if num_max:
            libs.cf.CFDictionarySetValue(options, max_key, num_max)
        if num_quality:
            libs.cf.CFDictionarySetValue(options, quality_key, num_quality)

        libs.io.CGImageDestinationAddImage(dest, image, options)
        if not libs.io.CGImageDestinationFinalize(dest):
            # Degrade to "no image": the accessibility tree is the primary
            # channel, so a failed encode must not fail the whole observation.
            logger.debug("ImageIO finalize failed for window %s", window_id)
            return b"", 0, 0
        length = int(libs.cf.CFDataGetLength(data))
        if length <= 0:
            return b"", 0, 0
        raw = ctypes.string_at(libs.cf.CFDataGetBytePtr(data), length)
        width, height = jpeg_dimensions(raw)
        return raw, width, height
    finally:
        for obj in (num_max, num_quality, options, dest, data):
            if obj:
                libs.cf.CFRelease(obj)
        libs.cg.CGImageRelease(image)


# JPEG marker bytes for :func:`jpeg_dimensions`.
_JPEG_SOI = 0xD8
_JPEG_EOI = 0xD9
_JPEG_MARKER = 0xFF
_JPEG_SOF_MARKERS = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB})
_JPEG_RST_FIRST = 0xD0
_JPEG_RST_LAST = 0xD7
_JPEG_SOF_DIMENSION_OFFSET = 5


def jpeg_dimensions(raw: bytes) -> tuple[int, int]:
    """Parse ``(width, height)` out of JPEG bytes, or ``(0, 0)``.

    The ENCODED dimensions are what we report, not the source image's:
    ``kCGImageDestinationImageMaxPixelSize`` downscales inside ImageIO, so
    ``CGImageGetWidth`` on the input would over-report by the scale factor and
    the size line shown to the model would be wrong (verified: a 1676x1320 window
    encoded to 1280x1008).

    A ~25-line stdlib scan rather than an image library: this is the only reason
    a dependency would be needed at all, and reporting ``(0, 0)`` on an
    unparseable stream is a cosmetic degradation, never a failure.
    """
    if len(raw) < 4 or raw[0] != _JPEG_MARKER or raw[1] != _JPEG_SOI:
        return 0, 0
    pos = 2
    while pos + 3 < len(raw):
        if raw[pos] != _JPEG_MARKER:
            pos += 1
            continue
        marker = raw[pos + 1]
        if marker in (_JPEG_MARKER, _JPEG_SOI, _JPEG_EOI) or (
            _JPEG_RST_FIRST <= marker <= _JPEG_RST_LAST
        ):
            pos += 2
            continue
        if marker in _JPEG_SOF_MARKERS:
            start = pos + _JPEG_SOF_DIMENSION_OFFSET
            if start + 4 > len(raw):
                return 0, 0
            height, width = struct.unpack(">HH", raw[start : start + 4])
            return int(width), int(height)
        segment = struct.unpack(">H", raw[pos + 2 : pos + 4])[0]
        if segment < 2:
            return 0, 0
        pos += 2 + segment
    return 0, 0


def shots_dir_default() -> str:
    """Default screenshot directory path (no side effects).

    ``tempfile.gettempdir()`` rather than a hardcoded ``/tmp``: it honours
    ``$TMPDIR`` on POSIX and resolves to ``%TEMP%`` on Windows, where ``/tmp``
    does not exist. Kept here beside the capture primitive so the path and the
    encoder cannot drift apart; :mod:`capture_macos` owns creating it with the
    right mode.
    """
    return os.path.join(tempfile.gettempdir(), SCREENSHOT_DIR_NAME)
