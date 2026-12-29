"""Re-check one window around its capture, platform-free.

A capture reads one window's pixels by id, after the walk that built the tree, and the
read takes long enough for the window to change under it: a drag in progress moves it,
an app opening animates it, it can be resized or closed, and nothing about the id says
which process owns the window it names at that moment. A frame taken then shows
something other than the window the tree describes, and it is attached beside the
tree's frames, so the model would read controls at the wrong place.

So a backend reads the window's owner, layer and bounds just before and just after the
capture, and keeps the frame only when the window before belongs to the app the
snapshot is for and the read after matches the read before. A change is tried once
more, because a window that moved once has usually stopped; a second change, or a
window that cannot be read, omits the frame with ``OMITTED_WINDOW_CHANGED``. A changed
window costs at most one extra capture, and a steady one costs two reads. The reads are
compared with each other, not with the tree's own bounds, so only a change across the
capture drops a frame; a window that moved between the walk and the capture, and then
held still, keeps it.

The OS half supplies the read and the capture; this module owns the comparison and the
retry, so every driver that re-checks a window does it the same way. It keeps no state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, TypeVar

#: Captures tried before the frame is omitted: the first one and one retry.
CAPTURE_ATTEMPTS = 2

_T = TypeVar("_T")


@dataclass(frozen=True)
class WindowIdentity:
    """What a capture re-checks about one window: its owner, its layer and its bounds."""

    pid: int
    layer: int
    bounds: tuple[float, float, float, float]
    #: For the target policy. A new title alone is no other window. Windows gives none.
    title: str = field(default="", compare=False)


def same_window(before: WindowIdentity | None, after: WindowIdentity | None) -> bool:
    """True when both reads exist and agree; a window that could not be read never matches."""
    return before is not None and before == after


def capture_unchanged(
    read: Callable[[], WindowIdentity | None],
    capture: Callable[[], _T],
    *,
    pid: int,
) -> _T | None:
    """Run *capture* between two reads of its window, or return ``None``.

    The capture runs only when the read before it names a window owned by *pid*, and its
    result is kept only when the read after it matches. Otherwise the round runs once
    more. ``None`` means no round saw the same window on both sides, and the caller omits
    the frame. A kept result is returned as *capture* gave it, so a capture that produced
    nothing for a steady window stays the caller's own failure.
    """
    for _ in range(CAPTURE_ATTEMPTS):
        before = read()
        if before is None or before.pid != pid:
            continue
        result = capture()
        if same_window(before, read()):
            return result
    return None


__all__ = ["CAPTURE_ATTEMPTS", "WindowIdentity", "capture_unchanged", "same_window"]
