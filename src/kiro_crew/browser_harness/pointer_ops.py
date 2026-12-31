"""The ops that act at a point of the page: ``click``, ``hover``, ``drag`` and ``scroll``.

``ops`` reaches this module by a call-time import, since it imports ``ops``.
"""

from __future__ import annotations

import importlib
from typing import Any

from kiro_crew.browser_harness import ops as _ops

_MOUSE_BUTTONS = frozenset({"left", "middle", "right", "back", "forward"})
SCROLL_DEFAULT_PX = 300
#: How many moves a drag is judged and sent in, in an app's session.
DRAG_STEPS = 8


def _checks() -> Any:
    """``browser_harness.frame_check``, resolved at call time: it imports ``ops`` too."""
    return importlib.import_module("kiro_crew.browser_harness.frame_check")


async def point(
    ctx: _ops.OpContext, args: dict[str, Any], ref_key: str, x_key: str, y_key: str
) -> Any:
    """A ref OR a coordinate pair -> ``(x, y)``, or a refusal dict."""
    ref = args.get(ref_key)
    if ref is not None:
        resolved = await _ops._resolve(ctx, ref)
        if not resolved["ok"]:
            return resolved
        return resolved["x"], resolved["y"]
    x, y = _ops._number(args.get(x_key)), _ops._number(args.get(y_key))
    if x is None or y is None or x < 0 or y < 0:
        return _ops.refusal(
            "bad_target",
            f"give either `{ref_key}` from a snapshot or non-negative `{x_key}`,`{y_key}` pixels",
        )
    return x, y


async def click(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    at = await point(ctx, args, "ref", "x", "y")
    if isinstance(at, dict):
        return at
    button = args.get("button", "left")
    if button not in _MOUSE_BUTTONS:
        return _ops.refusal("bad_button", f"button must be one of {sorted(_MOUSE_BUTTONS)}")
    clicks = args.get("clicks", 2 if args.get("doubleClick") else 1)
    if clicks not in (1, 2, 3) or isinstance(clicks, bool):
        return _ops.refusal("bad_clicks", "clicks must be 1, 2 or 3")
    aimed = await _checks().aim(ctx, at)
    if isinstance(aimed, dict):
        return aimed
    ((x, y),) = aimed
    await _ops._step(ctx, f"Click {args.get('ref') or f'({x:.0f}, {y:.0f})'}")
    await ctx.helper("click", x=x, y=y, button=button, clicks=clicks)
    return {"ok": True, "x": x, "y": y, "button": button, "clicks": clicks, "ref": args.get("ref")}


async def hover(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    at = await point(ctx, args, "ref", "x", "y")
    if isinstance(at, dict):
        return at
    aimed = await _checks().aim(ctx, at)
    if isinstance(aimed, dict):
        return aimed
    ((x, y),) = aimed
    await _ops._step(ctx, f"Hover {args.get('ref') or f'({x:.0f}, {y:.0f})'}")
    await ctx.helper("mouse_move", x=x, y=y)
    return {"ok": True, "x": x, "y": y, "ref": args.get("ref")}


async def drag(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    if refused := await _checks().refuse_refs(ctx, args.get("ref"), args.get("to_ref")):
        return refused
    start = await point(ctx, args, "ref", "x", "y")
    if isinstance(start, dict):
        return start
    end = await point(ctx, args, "to_ref", "to_x", "to_y")
    if isinstance(end, dict):
        return end
    if args.get("ref") is not None and args.get("to_ref") is not None:
        # The second scroll moved what the first had measured.
        ends = [await _ops._page(ctx, "resolve", args[key], False) for key in ("ref", "to_ref")]
        view = await ctx.helper("page_info") or {}
        if not all(isinstance(end, dict) and end.get("ok") for end in ends):
            return _ops.refusal("ref_stale", "an end of the drag left the page; re-snapshot")
        start, end = [(float(at["x"]), float(at["y"])) for at in ends]
        # A scroll box around an end can hide it, and show something else in its place.
        if not all(at.get("own") for at in ends) or not all(
            0 <= x < view.get("w", 0) and 0 <= y < view.get("h", 0) for x, y in (start, end)
        ):
            return _ops.refusal(
                "bad_target",
                "the two ends of the drag are not in view together, or something lies over one; "
                "use points",
            )
    path: dict[str, Any] = {}
    if ctx.sites:
        # The pointer passes over what lies between, so every point it is sent to is judged.
        steps = [
            tuple(a + (b - a) * i / DRAG_STEPS for a, b in zip(start, end))
            for i in range(DRAG_STEPS + 1)
        ]
        aimed = await _checks().aim(ctx, *steps)
        if isinstance(aimed, dict):
            return aimed
        start, end, path = aimed[0], aimed[-1], {"path": aimed[1:]}
    await _ops._step(ctx, "Drag")
    await ctx.helper("drag", x=start[0], y=start[1], to_x=end[0], to_y=end[1], **path)
    return {"ok": True, "from": list(start), "to": list(end)}


async def scroll(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    dx = _ops._number(args.get("dx")) or 0.0
    dy = _ops._number(args.get("dy"))
    if dy is None:
        dy = float(SCROLL_DEFAULT_PX)
    if args.get("ref") is not None or args.get("x") is not None or args.get("y") is not None:
        at = await point(ctx, args, "ref", "x", "y")
        if isinstance(at, dict):
            return at
    else:
        info = await ctx.helper("page_info")
        if not isinstance(info, dict) or "w" not in info:
            return _ops.refusal("page_error", "could not read the viewport size")
        at = float(info["w"]) / 2, float(info["h"]) / 2
        if ctx.sites:  # a pinch can leave less than that in view, and only that is judged
            half = "[visualViewport.width / 2, visualViewport.height / 2]"
            at = await ctx.helper("js_isolated", expression=half)
    aimed = await _checks().aim(ctx, at, scrolls=True)
    if isinstance(aimed, dict):
        return aimed
    ((x, y),) = aimed
    await _ops._step(ctx, "Scroll")
    await ctx.helper("scroll", x=x, y=y, dy=dy, dx=dx)
    return {"ok": True, "x": x, "y": y, "dx": dx, "dy": dy}
