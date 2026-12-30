"""An op whose ref left the page: the element it named is found again, or the page is shown.

A page that draws a part of itself anew drops the elements the agent's refs name, and what
the agent sees has not changed. So an op refused with ``ref_stale`` takes a new snapshot
itself. Where a ref's element is recognised as exactly one element now (``ref_again.js``
says by what), the op runs once more on that one. Where it is not, the refusal carries the
new snapshot, so the next op can use its refs (:func:`run`). Nothing had been sent: an op
refused after its first input is left as it is.

``ops`` calls this module by a call-time import, since it imports ``ops``.
"""

from __future__ import annotations

import functools
import json
import logging
from pathlib import Path
from typing import Any

from kiro_crew.browser_harness import ops as _ops
from kiro_crew.browser_harness.ops_walker import load_script

logger = logging.getLogger(__name__)

SCRIPT_PATH = Path(__file__).with_name("ref_again.js")


@functools.cache
def script() -> str:
    """The page script, read on its first use: a gateway that never browses never reads it."""
    return load_script(SCRIPT_PATH)


#: The ops that look their refs up before they send anything.
#: ``upload`` asks for the files to be named again, and ``fill`` takes a selector.
OPS = frozenset({"click", "drag", "hover", "paste", "read", "scroll", "select_option", "type"})
#: What a refusal takes of the snapshot (``mcp_tools.browser`` prints it as one).
SHOWN = ("snapshot", "url", "title", "note", "partial")


#: Hands a walker's snapshot to the script in the call that made it. Without the script, as is.
NOTED = "(window.__kcNote||(s=>s))"


async def _in_page(ctx: _ops.OpContext, expression: str) -> bool:
    """Whether *expression* answered true. A page that does not run it finds nothing."""
    try:
        return await ctx.helper("js_isolated", expression=expression) is True
    except Exception:  # noqa: BLE001 - the ref is then refused, with the page as it is
        logger.debug("the refs' script did not run", exc_info=True)
        return False


async def ready(ctx: _ops.OpContext) -> None:
    """Put the script in the page, so that the snapshot taken next is noted (:data:`NOTED`)."""
    await _in_page(ctx, f"{script()}()")


async def run(ctx: _ops.OpContext, op: str, args: dict[str, Any], act: Any) -> dict[str, Any]:
    """*act*'s answer for *op*, on the element that the ref of *args* named, wherever it is now.

    A drag is not made again: its other end can be a point, and what is there has moved."""
    result: dict[str, Any] = await act()
    if op not in OPS or result.get("code") != "ref_stale" or "sent" in result or _html(args):
        return result
    shown = await _ops._snapshot(ctx, {})
    if not shown.get("ok"):
        return result
    ref = args.get("ref")
    if ref is not None and op != "drag" and _ops.split_frame_ref(ref) is None:
        if await _in_page(ctx, f"window.__kcAgain({json.dumps(ref)})"):
            result = await act()
            if result.get("code") == "ref_stale":  # drawn anew once more
                shown = await _ops._snapshot(ctx, {})
    if result.get("code") == "ref_stale" and "sent" not in result and shown.get("ok"):
        return _with_page(result, shown)
    return result


async def moved(
    ctx: _ops.OpContext, args: dict[str, Any], refused: dict[str, Any]
) -> dict[str, Any]:
    """*refused*, for an op aimed at the page the tab has left, with the page it is on now."""
    if _html(args):
        return refused
    shown = await _ops.run_op("snapshot", {}, ctx)
    return _with_page(refused, shown) if shown.get("ok") else refused


def _html(args: dict[str, Any]) -> bool:
    """A read of the page's HTML is answered without its words, so its refusal is too."""
    return args.get("format") == "html"


def _with_page(refused: dict[str, Any], shown: dict[str, Any]) -> dict[str, Any]:
    """*refused* with the page as *shown*, an ``ok`` snapshot, so its refs can be used next."""
    return {**refused, **{key: shown[key] for key in SHOWN if key in shown}}
