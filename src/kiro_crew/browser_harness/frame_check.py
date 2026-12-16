"""How many frames on a tab no one looks inside, and why (``ops._frame_check``).

``ops`` calls this module by a call-time import, since it imports ``ops``.
"""

from __future__ import annotations

from kiro_crew.browser_harness import ops as _ops


async def frame_check(ctx: _ops.OpContext) -> tuple[int | None, str]:
    """``(frames no one looks inside, why)``: the count is ``None`` when it cannot
    be told, and *why* names what is unchecked when the count is not 0.

    Every frame whose document the top page's walk cannot read counts
    (``unreadableFrames``). Every ``object`` and ``embed`` counts too, since no
    field count walks their documents. The walk cannot reach a frame in a closed
    shadow root, so the browser's own count of frame owners
    (``frame_owner_count``) is compared with the ones the walk reached
    (``framesSeen``): any it missed count as well.

    With a live stream on the tab, its frame inspector attaches every
    out-of-process frame, nested ones included, and reads each same-site frame
    directly under the tab through the tab's own session; those frames count as
    checked once :meth:`~kiro_crew.browser_harness.frames.FrameOps.coverage` proves
    each unreadable frame, at every depth, is one of them and sits on a URL the
    browse gate allows (:func:`~kiro_crew.browser_harness.ops._frame_url_allowed`).
    The secret-field counts then reach inside them
    (:func:`~kiro_crew.browser_harness.ops._guard_count`). Anything short of that
    proof leaves the whole count standing, so the guards refuse as before.
    """
    unreadable = await _ops._isolated_count(ctx, "unreadableFrames")
    seen = await _ops._isolated_count(ctx, "framesSeen")
    try:
        owners = await ctx.helper("frame_owner_count")
    except Exception:  # noqa: BLE001 - no tree: the caller fails closed
        return None, "the frame tree could not be read"
    if unreadable is None or seen is None:
        return None, "the page's frames could not be counted"
    if not isinstance(owners, int) or isinstance(owners, bool) or owners < 0:
        return None, "the frame tree could not be read"
    if seen > owners:
        # The walk reached more frames than the browser holds: the page changed
        # between the two reads (frames added for one, gone for the other), so
        # neither can be trusted to account for the other.
        return None, "the page changed while its frames were counted"
    unchecked = unreadable + (owners - seen)
    if unchecked == 0:
        return 0, ""
    frames = ctx.frames()
    if frames is None:
        return unchecked, "no live view holds the tab, so nothing can look inside its frames"
    try:
        why = await frames.coverage(unchecked, lambda url: _ops._frame_url_allowed(ctx, url))
    except Exception:  # noqa: BLE001 - no proof: the frames stay unchecked
        return unchecked, "the frames could not be checked"
    if not isinstance(why, str):
        return unchecked, "the frames could not be checked"
    if why:
        return unchecked, why
    return 0, ""
