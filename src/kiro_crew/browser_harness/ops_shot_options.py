"""The optional ``screenshot`` arguments: which are valid, a note for each left out, and the
capture they ask for.

``ops`` reaches this module by a call-time import.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from kiro_crew.browser_harness import ops as _ops


def shot_options(args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The valid optional ``screenshot`` arguments (``full``, ``max_dim``, ``ref``, ``region``)
    and a note for each one that is left out.

    No option makes a screenshot fail: an option that is not valid is left out, and
    when more than one of ``full``, ``ref`` and ``region`` is given, all of them are
    left out. The screenshot is then taken as without them, the visible page by
    default, and the notes go back to the agent as the result's ``warning``.
    """
    out: dict[str, Any] = {}
    notes: list[str] = []
    full = args.get("full")
    if full is not None:
        if isinstance(full, bool):
            out["full"] = full
        else:
            notes.append("`full` ignored: it must be true or false")
    max_dim = args.get("max_dim")
    if max_dim is not None:
        size = _ops._number(max_dim)
        if size is not None and _ops.SHOT_MIN_DIM <= size <= _ops.SHOT_MAX_DIM:
            out["max_dim"] = int(size)
        else:
            notes.append(
                f"`max_dim` ignored: it must be {_ops.SHOT_MIN_DIM} to {_ops.SHOT_MAX_DIM} pixels"
            )
    ref = args.get("ref")
    if ref is not None:
        if _ops._is_ref(ref):
            out["ref"] = ref
        else:
            notes.append("`ref` ignored: it is not a ref from a snapshot")
    region = args.get("region")
    if region is not None:
        box = region_box(region)
        if box is not None:
            out["region"] = box
        else:
            notes.append(
                "`region` ignored: it needs [x, y, width, height] with x, y >= 0 and "
                "width, height > 0, in the same page pixels as click x,y"
            )
    chosen = [k for k in ("full", "ref", "region") if k in out and out[k] is not False]
    if len(chosen) > 1:
        for key in chosen:
            del out[key]
        names = ", ".join(f"`{k}`" for k in chosen)
        notes.append(f"{names} ignored: give only one of `full`, `ref` and `region`")
    return out, notes


def region_box(region: Any) -> list[float] | None:
    """``[x, y, width, height]`` as four numbers, or ``None`` if not a box.

    A list, not an object: the ``browser`` tool passes only scalars and lists of
    them (``_args_are_scalar``), so an object-valued ``region`` never gets here.
    """
    if not isinstance(region, list) or len(region) != 4:
        return None
    x, y, width, height = (_ops._number(value) for value in region)
    if x is None or y is None or width is None or height is None:
        return None
    if x < 0 or y < 0 or width <= 0 or height <= 0:
        return None
    return [x, y, width, height]


async def capture(
    ctx: _ops.OpContext, staged: Path, clip: list[float] | None, options: dict[str, Any]
) -> None:
    """Have the browser write the image to *staged*: the page, or its *clip*."""
    if clip is None:
        # Only what was asked for is passed: no argument leaves today's call as it was.
        extra = {k: options[k] for k in ("full", "max_dim") if k in options}
        await ctx.helper("screenshot", path=str(staged), **extra)
        return
    x, y, width, height = clip
    zoomed = "region" in options
    await ctx.helper(
        "screenshot_clip",
        path=str(staged),
        x=x,
        y=y,
        width=width,
        height=height,
        max_dim=options.get("max_dim", _ops.SHOT_ZOOM_DIM if zoomed else _ops.SHOT_MAX_DIM),
        magnify=_ops.SHOT_ZOOM_MAGNIFY if zoomed else 1.0,
    )
