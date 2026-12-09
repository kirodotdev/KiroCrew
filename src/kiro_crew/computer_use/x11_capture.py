"""Window screenshots over X11 for the native Linux driver.

``GetImage`` on a window returns what the screen shows in the window's area.
With no compositor that includes any other window drawn on top, so a window
another toplevel overlaps is never captured: its frame would carry that
window's pixels. It also includes a window another client embedded inside it,
so such a window is not captured either. Both are checked again once the pixels
are back, so a window that mapped in between drops them; one that mapped and
went away again while GetImage ran is the residual. A window that is unmapped
or hidden has no pixels at all.

The listing a capture is handed is as old as the accessibility walk that ran
after it, so every check reads where the window is now. A window that is gone,
has another size than the listing (the tree was read at that size), or moved
while GetImage ran is not captured.

Only the pixel layouts this module can read exactly are accepted: a TrueColor
visual at depth 24 or 32 with 8-bit red, green and blue masks, stored 32 bits a
pixel. Anything else (16-bit, 30-bit, a colormap visual) is a failed capture,
never a guessed decode.

The JPEG is encoded with Pillow, imported where it is used, so importing this
module loads no image library. :func:`capture_window` never raises: the tree is
the primary channel, and a capture that cannot be taken is a typed
``image_omitted`` code.
"""

from __future__ import annotations

import io
import logging
import math
from dataclasses import dataclass, replace

from kiro_crew.computer_use import x11_windows
from kiro_crew.computer_use.types import (
    MAX_SCREENSHOT_MAX_PX,
    MIN_SCREENSHOT_MAX_PX,
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    OMITTED_MINIMIZED,
    OMITTED_OBSCURED,
)
from kiro_crew.computer_use.x11_windows import X11Window
from kiro_crew.computer_use.x11_wire import PixmapFormat, SetupInfo, Visual, X11Connection

logger = logging.getLogger(__name__)

#: The largest window captured, matching the largest reply x11_wire reads.
MAX_CAPTURE_PIXELS = 4096 * 4096
#: A frame whose sampled pixels are all one colour is a failed capture, not a
#: screenshot, as on Windows.
MIN_DISTINCT_PIXELS = 2
BLANK_PROBES = 4096
JPEG_QUALITY_MAX = 95

_TRUECOLOR = 4
_RED_MASK = 0xFF0000
_GREEN_MASK = 0x00FF00
_BLUE_MASK = 0x0000FF
_CAPTURE_DEPTHS = frozenset({24, 32})
_BITS_PER_PIXEL = 32
_BYTES_PER_PIXEL = _BITS_PER_PIXEL // 8
#: Pillow raw modes by the setup's image byte order. A 32-bit pixel 0x00RRGGBB
#: is stored B, G, R, X when the server is LSBFirst (0) and X, R, G, B when it
#: is MSBFirst (1).
_RAWMODES = {0: "BGRX", 1: "XRGB"}
#: Where the three colour bytes start inside a pixel, per raw mode.
_COLOUR_OFFSETS = {"BGRX": 0, "XRGB": 1}
_COLOUR_BYTES = 3


@dataclass(frozen=True, repr=False)
class CaptureResult:
    """A JPEG with its encoded size, or the ``OMITTED_*`` code of why there is none."""

    jpeg: bytes = b""
    width: int = 0
    height: int = 0
    omitted: str = ""

    def __repr__(self) -> str:
        return (
            f"CaptureResult(jpeg=<{len(self.jpeg)} bytes>, width={self.width}, "
            f"height={self.height}, omitted={self.omitted!r})"
        )


def _omitted(code: str) -> CaptureResult:
    return CaptureResult(omitted=code)


def _visual(setup: SetupInfo, depth: int, visual_id: int) -> Visual | None:
    for screen in setup.screens:
        for entry in screen.depths:
            if entry.depth != depth:
                continue
            for visual in entry.visuals:
                if visual.visual_id == visual_id:
                    return visual
    return None


def _pixmap_format(setup: SetupInfo, depth: int) -> PixmapFormat | None:
    for fmt in setup.formats:
        if fmt.depth == depth:
            return fmt
    return None


def rawmode_for(setup: SetupInfo, depth: int, visual_id: int) -> str | None:
    """The Pillow raw mode for a GetImage of this depth and visual, or None.

    None means the layout is one this module does not decode exactly.
    """
    if depth not in _CAPTURE_DEPTHS:
        return None
    visual = _visual(setup, depth, visual_id)
    if visual is None or visual.klass != _TRUECOLOR:
        return None
    if (visual.red_mask, visual.green_mask, visual.blue_mask) != (
        _RED_MASK,
        _GREEN_MASK,
        _BLUE_MASK,
    ):
        return None
    fmt = _pixmap_format(setup, depth)
    if fmt is None or fmt.bits_per_pixel != _BITS_PER_PIXEL:
        return None
    return _RAWMODES.get(setup.image_byte_order)


def _stride(setup: SetupInfo, depth: int, width: int) -> int | None:
    """Bytes per scanline of a ZPixmap of *width*, padded as the server pads it."""
    fmt = _pixmap_format(setup, depth)
    if fmt is None or fmt.scanline_pad <= 0 or fmt.scanline_pad % 8:
        return None
    bits = width * fmt.bits_per_pixel
    return -(-bits // fmt.scanline_pad) * fmt.scanline_pad // 8


def has_content(
    data: bytes,
    *,
    width: int,
    height: int,
    stride: int,
    probes: int = BLANK_PROBES,
    rawmode: str = "BGRX",
) -> bool:
    """Whether a 32-bit frame holds at least MIN_DISTINCT_PIXELS distinct colours.

    The padding byte is left out: a server may leave it undefined, and a
    uniform colour with a varying pad byte is still a blank frame. Samples are
    spread over the whole frame with a step that shares no factor with the
    width, so they drift across columns instead of landing on the same few,
    and the scanline padding is never read as a pixel.
    """
    total = width * height
    if width <= 0 or height <= 0 or len(data) < stride * height:
        return False
    offset = _COLOUR_OFFSETS.get(rawmode, 0)
    step = max(1, total // max(1, probes))
    while step > 1 and math.gcd(step, width) != 1:
        step -= 1
    seen: set[bytes] = set()
    for n in range(0, total, step):
        row, col = divmod(n, width)
        at = row * stride + col * _BYTES_PER_PIXEL + offset
        seen.add(data[at : at + _COLOUR_BYTES])
        if len(seen) >= MIN_DISTINCT_PIXELS:
            return True
    return False


def encode_jpeg(
    data: bytes,
    *,
    width: int,
    height: int,
    stride: int,
    rawmode: str,
    max_px: int,
    quality: int,
) -> tuple[bytes, int, int]:
    """Encode a 32-bit frame as JPEG; return the bytes and the encoded size.

    The long edge is cut to *max_px*, held inside the screenshot bounds every
    driver uses, and never enlarged. Quality is held to 1..95, as the
    downloaded driver's conversion does.
    """
    from PIL import Image

    image = Image.frombuffer("RGB", (width, height), data, "raw", rawmode, stride, 1)
    limit = max(MIN_SCREENSHOT_MAX_PX, min(MAX_SCREENSHOT_MAX_PX, int(max_px)))
    long_edge = max(width, height)
    if long_edge > limit:
        scale = limit / long_edge
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        resampling = getattr(Image, "Resampling", Image)
        image = image.resize(size, resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=max(1, min(int(quality), JPEG_QUALITY_MAX)))
    return out.getvalue(), image.size[0], image.size[1]


def _inside_screen(conn: X11Connection, bounds: tuple[int, int, int, int]) -> bool:
    x, y, w, h = bounds
    screen = conn.screen
    return x >= 0 and y >= 0 and x + w <= screen.width and y + h <= screen.height


def _covered(conn: X11Connection, win: X11Window) -> bool:
    """Whether GetImage of *win* would hold pixels of another window right now.

    A window another client embedded inside this one is that client's pixels,
    which no check of this app has seen, just as a toplevel on top would be.
    """
    return x11_windows.is_obscured(conn, win) or x11_windows.has_foreign_child(conn, win)


def _capture(conn: X11Connection, listed: X11Window, *, max_px: int, quality: int) -> CaptureResult:
    if not listed.viewable or listed.hidden:
        return _omitted(OMITTED_MINIMIZED)
    # A window that is gone raises here, which is a failed capture.
    win = replace(listed, bounds=x11_windows.client_bounds(conn, listed.xid))
    if win.bounds[2:] != listed.bounds[2:]:
        return _omitted(OMITTED_CAPTURE_FAILED)
    if _covered(conn, win):
        return _omitted(OMITTED_OBSCURED)
    _x, _y, width, height = win.bounds
    if width <= 0 or height <= 0 or width * height > MAX_CAPTURE_PIXELS:
        return _omitted(OMITTED_CAPTURE_FAILED)
    # GetImage of a window part of which is off the screen is a BadMatch, and
    # the server has no pixels for that part anyway.
    if not _inside_screen(conn, win.bounds):
        return _omitted(OMITTED_CAPTURE_FAILED)
    image = conn.get_image(win.xid, 0, 0, width, height)
    # A window that moved between the checks above and GetImage was checked at a
    # place other than the one GetImage read.
    if x11_windows.client_bounds(conn, win.xid) != win.bounds:
        return _omitted(OMITTED_CAPTURE_FAILED)
    # A window that mapped over this one between the check above and GetImage is
    # in these pixels, and is still there now unless it went away again as fast.
    if _covered(conn, win):
        return _omitted(OMITTED_OBSCURED)
    rawmode = rawmode_for(conn.setup, image.depth, image.visual)
    stride = _stride(conn.setup, image.depth, width)
    if rawmode is None or stride is None or len(image.data) != stride * height:
        return _omitted(OMITTED_CAPTURE_FAILED)
    if not has_content(image.data, width=width, height=height, stride=stride, rawmode=rawmode):
        return _omitted(OMITTED_BLANK_FRAME)
    jpeg, out_w, out_h = encode_jpeg(
        image.data,
        width=width,
        height=height,
        stride=stride,
        rawmode=rawmode,
        max_px=max_px,
        quality=quality,
    )
    return CaptureResult(jpeg=jpeg, width=out_w, height=out_h)


def capture_window(
    conn: X11Connection, win: X11Window, *, max_px: int, quality: int
) -> CaptureResult:
    """A JPEG of *win*'s client area, or the reason there is none. Never raises.

    The caller has already checked ``floors.screenshot_permitted``.
    """
    try:
        return _capture(conn, win, max_px=max_px, quality=quality)
    except Exception as exc:  # noqa: BLE001 - the tree is the primary channel
        logger.debug(
            "X11 capture of window 0x%x failed (%s)", win.xid, type(exc).__name__, exc_info=True
        )
        return _omitted(OMITTED_CAPTURE_FAILED)


__all__ = [
    "BLANK_PROBES",
    "JPEG_QUALITY_MAX",
    "MAX_CAPTURE_PIXELS",
    "MIN_DISTINCT_PIXELS",
    "CaptureResult",
    "capture_window",
    "encode_jpeg",
    "has_content",
    "rawmode_for",
]
