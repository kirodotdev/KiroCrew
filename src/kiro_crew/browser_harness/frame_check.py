"""The checks of a tab's cross-origin frames: how many no one looks inside, and why
(``ops._frame_check``), and whether input may land in one.

``ops`` calls this module by a call-time import, since it imports ``ops``.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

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


#: The plain elements that can have a shadow root, besides any whose name has a dash.
SHADOW_HOSTS = frozenset(
    "article aside blockquote body div footer h1 h2 h3 h4 h5 h6 header main nav p section span".split()
)


async def _focus_is_framed(ctx: _ops.OpContext, frames: Any, top: dict[str, Any]) -> bool:
    """Whether focus may be inside a frame that the page's own ``activeField`` cannot tell
    of: *top* names an ``object`` or ``embed``, or what can hide one in a closed shadow
    root (no element is the body). Unknown is yes. With no inspector, an ``object`` counts
    unless it shows no page, and any frame the page's walk does not reach may be the one."""
    tag = str(top.get("tag") or "")
    if tag in ("object", "embed"):
        if frames is None:
            return not top.get("pageless")
    elif tag and "-" not in tag and tag not in SHADOW_HOSTS:
        return False
    try:
        if frames is not None:
            return bool(await frames.focus_frame())
        return await ctx.helper("frame_owner_count") != await _ops._isolated_count(
            ctx, "framesSeen"
        )
    except Exception:  # noqa: BLE001 - it could not be told
        return True


async def focused_field(ctx: _ops.OpContext, top: dict[str, Any]) -> dict[str, Any]:
    """What holds focus, given *top*, the page's own ``activeField``.

    Inside a cross-origin frame it is what that frame says, ``focused: False`` where its page
    holds focus and no field does. It is *top* marked ``unreadable`` when that frame cannot
    be read or its URL now does not pass the browse gate. In a session bound to an app's own
    sites the browser is asked whether focus is in a frame that *top* does not know of."""
    frames = ctx.frames()
    inner: dict[str, Any] | None = top
    if top.get("frame") or await _focus_is_framed(ctx, frames, top):
        inner = None
        if frames is not None:
            inner = await frames.focused(lambda url: _ops._frame_url_allowed(ctx, url))
        # The page around a frame inside a secret field says so; the frame cannot. Of what holds
        # a frame in a closed root no page can tell: what is typed there is kept as a length.
        if inner is not None and top.get("secretish"):
            inner = {**inner, "secretish": True, "secret": True}
        elif inner and not top.get("frame") and top.get("tag") not in ("object", "embed"):
            inner = {**inner, "secretish": True}
    # A frame of its page's own origin is read as part of that page, and has its own address.
    if inner is None or not await _document_allowed(ctx, inner):
        return {**top, "focused": True, "unreadable": True}
    return inner


async def _document_allowed(ctx: _ops.OpContext, found: dict[str, Any]) -> bool:
    """Whether input may land in the document that *found*, a walker's answer about an
    element, was found in: in an app's session, one at an address its sites name."""
    url = found.get("url")
    return not ctx.sites or not url or await _ops._frame_url_allowed(ctx, str(url))


async def after_input(check: Awaitable[Any], done: str) -> Any:
    """What *check* answers once input was sent. A refusal, returned or raised, also says what
    was *done* by then."""
    try:
        found = await check
    except _ops._PageRefused as exc:
        found = exc.result
    if found is None or found.get("ok"):
        return found
    return {**found, "error": f"{found['error']} ({done})"}


async def refuse_named_key(ctx: _ops.OpContext, key: str) -> dict[str, Any] | None:
    """The refusal of a named key in an app's session, or ``None``: focus is in a frame that
    cannot be read or that the app may not use. Tab and Escape leave a field and pass."""
    if not ctx.sites or key in ("Tab", "Escape"):
        return None
    active = await _ops._page(ctx, "activeField")
    unread = isinstance(active, dict) and active.get("unreadable")
    return _ops._frame_focus_refusal() if unread else None
