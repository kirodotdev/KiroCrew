"""Whether a captured frame shows anything, platform-free: the one blank-frame check.

A capture can report success and still hand back a frame that shows nothing: Windows
``PrintWindow`` paints a swapchain window (WindowsTerminal measured) in one colour, and
a window can draw one colour, or nothing at all, on the other platforms too. Relaying
such a frame hands the model a blank rectangle it would reason about as though it were
the window, so every driver drops it as ``OMITTED_BLANK_FRAME``. Each driver describes
its buffer with a :class:`PixelLayout`; the rule lives here once, so the drivers cannot
drift apart. The encoders stay per platform, and nothing here imports an image library.

The rule:

* **Whole pixels, not bytes.** A byte count is defeated by a uniform opaque frame:
  32-bit grey is ``20 20 20 FF``, two distinct byte values from one repeated pixel.
  Comparing a pixel's colour bytes as one value also means every colour channel
  counts, whichever one differs.
* **Colour bytes only.** A padding byte, or an alpha byte GDI leaves undefined, is
  never part of the compared value, so one colour with a varying spare byte is still
  blank. Where the alpha byte does say how much of a pixel shows (macOS), a pixel
  whose alpha is 0 shows nothing and is skipped: a fully transparent frame is blank,
  and a translucent one is still compared on its colour.
* **Samples across the whole frame.** About :data:`PROBES` pixels spread over every
  row, never a prefix: the head of a top-down buffer is only the title bar, and a
  solid caption over varied content read as blank that way. The step shares no
  factor with the width, so the samples drift across columns instead of landing on
  the same few.
* **Scanline padding is never a pixel.** Rows are read through the layout's stride,
  so the spare bytes at the end of a padded row are never compared.

A frame with fewer than :data:`MIN_DISTINCT_PIXELS` distinct colours among its samples
is blank, and so is a buffer shorter than its layout says.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

#: Distinct colours a frame must show among its samples to count as content.
MIN_DISTINCT_PIXELS = 2
#: About how many pixels are sampled, evenly across the frame.
PROBES = 4096
#: ``PixelLayout.alpha_offset`` for a pixel with no byte saying how much of it shows.
NO_ALPHA = -1


@dataclass(frozen=True)
class PixelLayout:
    """Where one frame's pixels, and the colour bytes inside each, sit in its buffer."""

    width: int
    height: int
    #: Bytes from the start of one row to the start of the next, padding included.
    stride: int
    bytes_per_pixel: int
    #: Where the colour bytes start inside a pixel, and how many there are.
    colour_offset: int
    colour_bytes: int = 3
    #: The byte that says how much of the pixel shows, or :data:`NO_ALPHA`.
    alpha_offset: int = NO_ALPHA


class BlankFrame(Exception):
    """A capture succeeded and its pixels showed nothing, so the frame was dropped.

    Distinct from a failed capture because the two reach the model as different notes.
    """


def has_content(data: "bytes | memoryview", layout: PixelLayout, *, probes: int = PROBES) -> bool:
    """Whether the frame in *data* shows at least :data:`MIN_DISTINCT_PIXELS` colours."""
    width, height, stride, size = (
        layout.width,
        layout.height,
        layout.stride,
        layout.bytes_per_pixel,
    )
    if width <= 0 or height <= 0 or stride < width * size or len(data) < stride * height:
        return False
    total = width * height
    step = max(1, total // max(1, probes))
    while step > 1 and math.gcd(step, width) != 1:
        step -= 1
    start = layout.colour_offset
    end = start + layout.colour_bytes
    alpha = layout.alpha_offset
    seen: set[bytes] = set()
    for n in range(0, total, step):
        row, col = divmod(n, width)
        at = row * stride + col * size
        if alpha != NO_ALPHA and data[at + alpha] == 0:
            continue
        seen.add(bytes(data[at + start : at + end]))
        if len(seen) >= MIN_DISTINCT_PIXELS:
            return True
    return False


__all__ = [
    "MIN_DISTINCT_PIXELS",
    "NO_ALPHA",
    "PROBES",
    "BlankFrame",
    "PixelLayout",
    "has_content",
]
