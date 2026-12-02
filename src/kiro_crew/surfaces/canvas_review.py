"""Review of a diagram board after a write: what a person would say is wrong at a glance.

The checks are cheap and need no browser, so every write to a diagram board carries
them back to the agent instead of waiting for the person to say the board is hard to
read. Each warning names the shapes, says what is wrong and how to fix it. A write is
never refused for a warning; the agent fixes it in its next call.

* a line between two different top-level frames: it crosses the board, and sections
  read in order without one;
* two frames that overlap without one holding the other;
* a node or page whose text needs more room than its box gives it;
* a shape half inside a frame.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_summary as cs

Box = tuple[float, float, float, float]

#: The most warnings one write reports; the first ones are the ones to fix.
MAX_WARNINGS = 12


def _inside(inner: Box, outer: Box) -> bool:
    return (
        inner[0] >= outer[0]
        and inner[1] >= outer[1]
        and inner[0] + inner[2] <= outer[0] + outer[2]
        and inner[1] + inner[3] <= outer[1] + outer[3]
    )


def _overlap(a: Box, b: Box) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _crossed(a: Box, b: Box, others: list[tuple[str, Box]]) -> str | None:
    """The first shape the straight line between *a*'s and *b*'s centres passes through.

    Lines are drawn as elbows, so this is the line's rough path, not its exact one: a
    shape it reports sits squarely between the two ends.
    """
    ax, ay = a[0] + a[2] / 2, a[1] + a[3] / 2
    bx, by = b[0] + b[2] / 2, b[1] + b[3] / 2
    for oid, (x, y, w, h) in others:
        # Shrunk a little, so a line grazing a corner is not counted.
        x0, y0, x1, y1 = x + 8, y + 8, x + w - 8, y + h - 8
        if x1 <= x0 or y1 <= y0:
            continue
        steps = 24
        for k in range(1, steps):
            t = k / steps
            px, py = ax + (bx - ax) * t, ay + (by - ay) * t
            if x0 <= px <= x1 and y0 <= py <= y1:
                return oid
    return None


def review(doc: dict[str, Any]) -> list[str]:
    nodes = [
        n
        for n in doc.get("nodes", [])
        if isinstance(n, dict)
        and n.get("type") in ("text", "group")
        and isinstance(n.get("id"), str)
    ]
    frames = [n for n in nodes if cs._kind(n) == "section"]
    boxes = {n["id"]: cs._box(n) for n in nodes}
    out: list[str] = []

    def top_frame(nid: str) -> str | None:
        """The outermost frame holding *nid*, by its centre."""
        b = boxes[nid]
        # A frame holds what is smaller than it: a section's centre can fall in one of
        # its own figures.
        holders = [
            f
            for f in frames
            if f["id"] != nid
            and cs._centre_in(b, boxes[f["id"]])
            and boxes[f["id"]][2] * boxes[f["id"]][3] > b[2] * b[3]
        ]
        if not holders:
            return None
        return max(holders, key=lambda f: boxes[f["id"]][2] * boxes[f["id"]][3])["id"]

    for i, a in enumerate(frames):
        for b in frames[i + 1 :]:
            ba, bb = boxes[a["id"]], boxes[b["id"]]
            if _overlap(ba, bb) and not _inside(ba, bb) and not _inside(bb, ba):
                out.append(
                    f"frames {a['id']!r} and {b['id']!r} overlap: arrange them in separate cells"
                )
    for e in doc.get("edges", []):
        if not isinstance(e, dict):
            continue
        src, dst = e.get("fromNode"), e.get("toNode")
        if src not in boxes or dst not in boxes:
            continue
        crossed = _crossed(
            boxes[str(src)],
            boxes[str(dst)],
            [
                (n["id"], boxes[n["id"]])
                for n in nodes
                if n["id"] not in (src, dst) and cs._kind(n) not in ("section", "text")
            ],
        )
        if crossed:
            out.append(
                f"line {e.get('id')!r} from {src!r} to {dst!r} runs through {crossed!r}: move "
                f"{crossed!r} out of the way in the frame's rows, or put {src!r} and {dst!r} side "
                "by side"
            )
        fa, fb = top_frame(str(src)), top_frame(str(dst))
        if fa and fb and fa != fb:
            out.append(
                f"line {e.get('id')!r} runs from frame {fa!r} to frame {fb!r}: keep lines inside "
                "a section; the sections' order says how they follow. Unlink it, or put both "
                "ends in one frame"
            )
    for n in nodes:
        kind = cs._kind(n)
        x, y, w, h = boxes[n["id"]]
        text = cs._text(n)
        if not text or kind in ("section", "text"):
            continue
        if n.get("format") == "md":
            need = D.page_size(text, w)[1]
            if need > h + 1:
                out.append(
                    f"page {n['id']!r} needs {need} high and has {int(h)}: "
                    f'{{"op":"move","id":"{n["id"]}","h":{need}}}, or split it into two pages'
                )
            continue
        if n.get("nodeType"):
            need_w, need_h = D.node_size(kind, text)
            if need_h > h + 1 and need_w >= w:
                out.append(
                    f"{n['id']!r} cannot fit its text {text[:40]!r}: shorten it to 1-4 words, or "
                    "put the detail on a page beside it"
                )
        for f in frames:
            if f is n:
                continue
            fbox = boxes[f["id"]]
            own = (x, y, w, h)
            if _overlap(own, fbox) and not _inside(own, fbox) and not cs._centre_in(fbox, own):
                out.append(
                    f"{n['id']!r} sits half inside frame {f['id']!r}: frame it, or arrange it clear"
                )
                break
    if doc.get("mode") == "diagram":
        out.extend(_strays(nodes, boxes, top_frame))
    return out[:MAX_WARNINGS]


#: A section further than this from everything else on the board was left out of its
#: arrange: it reads as a separate board.
STRAY_GAP = 160


def _apart(a: Box, b: Box) -> float:
    dx = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]), 0.0)
    dy = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]), 0.0)
    return max(dx, dy)


def _strays(nodes: list[dict[str, Any]], boxes: dict[str, Box], top_frame: Any) -> list[str]:
    """Warnings for top-level frames that sit apart from the rest of the board."""
    loose = [n for n in nodes if top_frame(n["id"]) is None]
    if len(loose) < 2:
        return []
    out = []
    for n in loose:
        if cs._kind(n) != "section":
            continue
        own = boxes[n["id"]]
        if all(_apart(own, boxes[m["id"]]) > STRAY_GAP for m in loose if m is not n):
            out.append(
                f"frame {n['id']!r} sits apart from the rest of the board: arrange the board "
                "again with it in the rows, in its place in the reading order"
            )
    return out
