"""The checks of a tab's frames: how many no one looks inside, and why
(``ops._frame_check``), and whether input may land in one: by focus for the keyboard
(:func:`focused_field`), by a point or a ref for all else (:func:`aim`, :func:`refuse_refs`).

``ops`` calls this module by a call-time import, since it imports ``ops``.
"""

from __future__ import annotations

import math
from collections.abc import Awaitable
from typing import Any

from kiro_crew.browser_harness import ops as _ops
from kiro_crew.browser_harness.frames import split_frame_ref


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
        why = await frames.coverage(
            unchecked, lambda url, frame: _ops._frame_url_allowed(ctx, url, frame)
        )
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
    where = {"ref": top.get("ref")}
    if top.get("frame") or await _focus_is_framed(ctx, frames, top):
        inner = None
        if frames is not None:
            inner = await frames.focused(
                lambda url, frame: _ops._frame_url_allowed(ctx, url, frame)
            )
            where = {"ref": inner.get("ref"), "frame": inner.get("at")} if inner else where
        # The page around a frame inside a secret field says so; the frame cannot. Of what holds
        # a frame in a closed root no page can tell: what is typed there is kept as a length.
        if inner is not None and (top.get("secretish") or top.get("secret")):
            inner = {**inner, "secretish": True, "secret": True}
        elif inner and not top.get("frame") and top.get("tag") not in ("object", "embed"):
            inner = {**inner, "secretish": True}
    # As for a ref: text that comes in moves each page around, to show the caret.
    if inner is None or (ctx.sites and (not where["ref"] or await _refuse_landing(ctx, **where))):
        return {**top, "focused": True, "unreadable": True}
    return inner


async def ref_held(ctx: _ops.OpContext, ref: str) -> bool:
    """Whether *ref* is in a cross-origin frame that a secret field of the page now holds:
    yes, too, when no live view is left to ask."""
    framed, frames = split_frame_ref(ref), ctx.frames()
    if framed is None:
        return False
    return frames is None or bool(await frames.held(frames.frame_of(framed[0])))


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


async def _refuse_landing(
    ctx: _ops.OpContext, judged: dict[str, Any] | None = None, /, **where: Any
) -> dict[str, Any] | None:
    """The refusal of input that lands *where* (``landing_url``'s arguments), or ``None``."""
    urls = await ctx.helper("landing_url", **where)
    if urls is None:
        return _ops.refusal("ref_stale", "that ref is not on the current page; re-snapshot")
    if await _all_allowed(ctx, urls):
        if judged is not None:
            judged["judged"] = urls[0]
        return None
    return _ops.refusal(
        "site_not_allowed",
        "that lands in, passes over or would scroll a frame of a site this session may not "
        "use, or a place where no page in view can be told, so nothing was sent; act on the "
        "page in view, outside that frame",
    )


async def _all_allowed(ctx: _ops.OpContext, urls: Any) -> bool:
    if not isinstance(urls, list) or not urls:
        return False
    seen: set[tuple[str, str, str]] = set()
    for row in urls:
        if (
            not isinstance(row, list)
            or len(row) != 3
            or not all(isinstance(v, str) and v for v in row)
        ):
            return False
        url, frame, loader = row
        if (url, frame, loader) not in seen:
            if not await _ops.landing_passes(ctx, url, "", frame, loader):
                return False
            seen.add((url, frame, loader))
    return True


def _where(ctx: _ops.OpContext, ref: str) -> dict[str, str] | None:
    """*ref* as ``landing_url`` takes it; ``None``: stale, no frame has it."""
    if (framed := split_frame_ref(ref)) is None:
        return {"ref": ref}
    frames = ctx.frames()
    frame = frames.frame_of(framed[0]) if frames else ""
    return {"ref": framed[1], "frame": frame} if frame else None


async def refuse_refs(ctx: _ops.OpContext, *refs: Any) -> dict[str, Any] | None:
    """The refusal of an action on one of *refs* in an app's session, or ``None``: the page
    the element stands in or shows, or one around it, is one the app may not use. Any such
    action can scroll all of them, so this comes first; it takes no geometry and moves nothing."""
    for ref in refs if ctx.sites else ():
        # Else none is given, or the op refuses it.
        where = _where(ctx, ref) if _ops._is_ref(ref) else None
        if where and (refused := await _refuse_landing(ctx, **where)):
            return refused
    return None


async def aim(ctx: _ops.OpContext, *points: tuple[float, float], scrolls: bool = False) -> Any:
    """*points* as they may be sent to the browser, or the refusal: one of them lands in a
    page the app may not use, whatever was aimed at. In an app's session they are whole
    pixels, as the browser's own hit test takes them, so input lands where it was judged. One
    that *scrolls* can move each page around as well, so all of them are judged."""
    if not ctx.sites:
        return points
    whole = [(math.floor(x), math.floor(y)) for x, y in points]  # -0.5 is out of view, not 0
    more = {"scrolls": True} if scrolls else {}
    return await _refuse_landing(ctx, points=whole, **more) or whole


async def chooser_address_refusal(
    ctx: _ops.OpContext, address: Any, frame: Any, loader: Any
) -> dict[str, Any] | None:
    """The refusal of files for the document *loader* of *frame*, at *address*, whose file
    picker opened, or ``None``."""
    if await _all_allowed(ctx, [[address, frame, loader]]):
        return None
    return _ops.refusal(
        "site_not_allowed",
        "the click opened a file picker of a frame of a site this session may not use, so no "
        "file was given to it",
    )


async def closed_secrets(ctx: _ops.OpContext, active: Any) -> int | None:
    """``ops._closed_secrets`` of the tab and of the frame that holds focus (*active*), where it
    is in another process: the tab's own document ends at that frame."""
    count, frames = await _ops._closed_secrets(ctx), ctx.frames()
    at = active.get("at") if isinstance(active, dict) else None
    if count != 0 or not at or frames is None:
        return count
    try:
        return int(await frames.closed_secrets(at))
    except Exception:  # noqa: BLE001 - no count: the caller fails closed
        return None
