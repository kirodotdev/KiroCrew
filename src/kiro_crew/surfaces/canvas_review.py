"""Review of a diagram board after a write: what a person would say is wrong at a glance.

The checks are cheap and need no browser, so every write to a diagram board carries
them back to the agent instead of waiting for the person to say the board is hard to
read. Each warning names the shapes, says what is wrong and how to fix it. A write is
never refused for a warning; the agent fixes it in its next call.

What it looks for:

* two frames that overlap without one holding the other;
* a line that runs through a shape it does not join, or between two sections;
* a node or page whose text needs more room than its box gives it;
* a shape half inside a frame;
* a board far wider or taller than a screen;
* a section left out of the board's arrange;
* a node in a figure that nothing is connected to;
* a frame with no label, or a loose text standing in as its heading;
* a page that is a wall of paragraphs with no heading;
* text set at a size off the diagram's type scale.

The worst kinds come first, and a kind that fires on many shapes is described for the
first few and listed by id after that, so a broken board does not fill the agent's
context with one message a shape.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_summary as cs

Box = tuple[float, float, float, float]

#: The most warnings one write reports; the worst come first.
MAX_WARNINGS = 12
#: Of one kind, this many are described in full and the rest listed by id.
DESCRIBED_PER_KIND = 3

#: A board wider than this many times its height, or taller than this many times its
#: width, and past a size no screen shows at once, reads as a strip or a tower.
MAX_WIDE, MAX_TALL = 3.0, 1.6
STRIP_MIN_W, TOWER_MIN_H = 2400, 1800
#: A section further than this from everything else on the board was left out of its
#: arrange: it reads as a separate board.
STRAY_GAP = 160
#: A loose text this close above the top of an unlabelled frame reads as its title.
HEADING_REACH = 96
#: This many plain paragraphs in a row on a page, with no heading between, is a wall.
WALL = 4


@dataclass
class Finding:
    kind: str
    rank: int
    text: str
    ids: tuple[str, ...] = ()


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


def _apart(a: Box, b: Box) -> float:
    dx = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]), 0.0)
    dy = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]), 0.0)
    return max(dx, dy)


def review(doc: dict[str, Any]) -> list[str]:
    nodes = [
        n
        for n in doc.get("nodes", [])
        if isinstance(n, dict)
        and n.get("type") in ("text", "group")
        and isinstance(n.get("id"), str)
    ]
    edges = [e for e in doc.get("edges", []) if isinstance(e, dict)]
    frames = [n for n in nodes if cs._kind(n) == "section"]
    boxes = {n["id"]: cs._box(n) for n in nodes}
    found: list[Finding] = []

    def holders(nid: str) -> list[dict[str, Any]]:
        """The frames that hold *nid* by its centre, each bigger than it."""
        b = boxes[nid]
        return [
            f
            for f in frames
            if f["id"] != nid
            and cs._centre_in(b, boxes[f["id"]])
            and boxes[f["id"]][2] * boxes[f["id"]][3] > b[2] * b[3]
        ]

    def top_frame(nid: str) -> str | None:
        """The outermost frame holding *nid*."""
        held = holders(nid)
        if not held:
            return None
        return max(held, key=lambda f: boxes[f["id"]][2] * boxes[f["id"]][3])["id"]

    def near_frame(nid: str) -> str | None:
        """The innermost frame holding *nid*."""
        held = holders(nid)
        if not held:
            return None
        return min(held, key=lambda f: boxes[f["id"]][2] * boxes[f["id"]][3])["id"]

    for i, a in enumerate(frames):
        for b in frames[i + 1 :]:
            ba, bb = boxes[a["id"]], boxes[b["id"]]
            if _overlap(ba, bb) and not _inside(ba, bb) and not _inside(bb, ba):
                found.append(
                    Finding(
                        "frames-overlap",
                        0,
                        f"frames {a['id']!r} and {b['id']!r} overlap: arrange them in "
                        "separate cells",
                        (a["id"], b["id"]),
                    )
                )

    def drawn_from_mermaid(nid: str) -> bool:
        """Whether *nid* sits in a figure the board laid out from Mermaid, whose lines
        were routed along their flow and need no telling apart from a straight path."""
        return any(isinstance(f.get("mermaid"), str) for f in holders(nid))

    for e in edges:
        src, dst = e.get("fromNode"), e.get("toNode")
        if src not in boxes or dst not in boxes:
            continue
        if drawn_from_mermaid(str(src)) and drawn_from_mermaid(str(dst)):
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
            found.append(
                Finding(
                    "line-through",
                    1,
                    f"line {e.get('id')!r} from {src!r} to {dst!r} runs through {crossed!r}: "
                    f"move {crossed!r} out of the way in the frame's rows, or put {src!r} and "
                    f"{dst!r} side by side",
                    (str(e.get("id")),),
                )
            )
        fa, fb = top_frame(str(src)), top_frame(str(dst))
        if fa and fb and fa != fb:
            found.append(
                Finding(
                    "line-between-sections",
                    5,
                    f"line {e.get('id')!r} runs from frame {fa!r} to frame {fb!r}: keep lines "
                    "inside a section; the sections' order says how they follow. Unlink it, or "
                    "put both ends in one frame",
                    (str(e.get("id")),),
                )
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
                found.append(
                    Finding(
                        "page-fit",
                        2,
                        f"page {n['id']!r} needs {need} high and has {int(h)}: "
                        f'{{"op":"move","id":"{n["id"]}","h":{need}}}, or split it into two pages',
                        (n["id"],),
                    )
                )
            continue
        if n.get("nodeType"):
            need_w, need_h = D.node_size(kind, text)
            if need_h > h + 1 and need_w >= w:
                found.append(
                    Finding(
                        "node-fit",
                        2,
                        f"{n['id']!r} cannot fit its text {text[:40]!r}: shorten it to 1-4 "
                        "words, or put the detail on a page beside it",
                        (n["id"],),
                    )
                )
        for f in frames:
            if f is n:
                continue
            fbox = boxes[f["id"]]
            own = (x, y, w, h)
            if _overlap(own, fbox) and not _inside(own, fbox) and not cs._centre_in(fbox, own):
                found.append(
                    Finding(
                        "straddle",
                        3,
                        f"{n['id']!r} sits half inside frame {f['id']!r}: frame it, or arrange "
                        "it clear",
                        (n["id"],),
                    )
                )
                break
    if doc.get("mode") in ("thinking", "diagram"):
        found.extend(_board_shape(nodes, boxes))
        found.extend(_strays(nodes, boxes, top_frame))
        found.extend(_unconnected(nodes, edges, near_frame))
        found.extend(_frame_titles(nodes, frames, boxes))
        found.extend(_walls(nodes))
        found.extend(_off_scale(nodes))
    return _report(found)


def _report(found: list[Finding]) -> list[str]:
    """The findings worst first, a kind that fires often described for its first few."""
    by_kind: dict[str, list[Finding]] = {}
    for f in sorted(found, key=lambda f: f.rank):
        by_kind.setdefault(f.kind, []).append(f)
    out: list[str] = []
    for items in by_kind.values():
        out.extend(f.text for f in items[:DESCRIBED_PER_KIND])
        rest = [i for f in items[DESCRIBED_PER_KIND:] for i in f.ids]
        if rest:
            out.append(
                f"{len(items) - DESCRIBED_PER_KIND} more of the same kind, fixed the same way: "
                + ", ".join(repr(i) for i in rest)
            )
    return out[:MAX_WARNINGS]


def _board_shape(nodes: list[dict[str, Any]], boxes: dict[str, Box]) -> list[Finding]:
    """A board that is a strip or a tower, which no screen shows whole."""
    if len(nodes) < 6:
        return []
    x0 = min(boxes[n["id"]][0] for n in nodes)
    y0 = min(boxes[n["id"]][1] for n in nodes)
    w = max(boxes[n["id"]][0] + boxes[n["id"]][2] for n in nodes) - x0
    h = max(boxes[n["id"]][1] + boxes[n["id"]][3] for n in nodes) - y0
    if w < 1 or h < 1:
        return []
    if w / h > MAX_WIDE and w > STRIP_MIN_W:
        return [
            Finding(
                "board-shape",
                4,
                f"the board is {w / h:.1f}x wider than tall ({int(w)}x{int(h)}) and will not fit "
                "a screen: move whole groups that sit beside the main row under it instead. "
                "Keep a row of stretches of time or of options in one row",
            )
        ]
    if h / w > MAX_TALL and h > TOWER_MIN_H:
        return [
            Finding(
                "board-shape",
                4,
                f"the board is {h / w:.1f}x taller than wide ({int(w)}x{int(h)}): put more "
                "cells in each row of the arrange grid and fewer rows",
            )
        ]
    return []


def _strays(nodes: list[dict[str, Any]], boxes: dict[str, Box], top_frame: Any) -> list[Finding]:
    """Findings for top-level frames that sit apart from the rest of the board."""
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
                Finding(
                    "stray",
                    5,
                    f"frame {n['id']!r} sits apart from the rest of the board: arrange the "
                    "board again with it in the rows, in its place in the reading order",
                    (n["id"],),
                )
            )
    return out


def _unconnected(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]], near_frame: Any
) -> list[Finding]:
    """Typed nodes in a figure that has lines but none to them."""
    linked = {str(e.get(k)) for e in edges for k in ("fromNode", "toNode")}
    figures: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        if not n.get("nodeType") or n.get("nodeType") == "note" or n.get("format") == "md":
            continue
        home = near_frame(n["id"])
        if home:
            figures.setdefault(home, []).append(n)
    out = []
    for home, members in figures.items():
        ids = {m["id"] for m in members}
        if len(members) < 2 or not any(
            str(e.get("fromNode")) in ids and str(e.get("toNode")) in ids for e in edges
        ):
            continue
        for m in members:
            if m["id"] not in linked:
                out.append(
                    Finding(
                        "unconnected",
                        6,
                        f"{m['id']!r} in {home!r} has no line to or from it while its "
                        "neighbours do: connect it, or take it out of the figure",
                        (m["id"],),
                    )
                )
    return out


def _frame_titles(
    nodes: list[dict[str, Any]], frames: list[dict[str, Any]], boxes: dict[str, Box]
) -> list[Finding]:
    """Frames with no label, and loose text just above one that reads as its heading."""
    out = []
    texts = [n for n in nodes if cs._kind(n) == "text" and n.get("format") != "md"]
    for f in frames:
        if cs._text(f).strip():
            continue
        out.append(
            Finding(
                "frame-title",
                6,
                f"frame {f['id']!r} has no label: give it one, which the board draws inside "
                "its top",
                (f["id"],),
            )
        )
        fx, fy = boxes[f["id"]][0], boxes[f["id"]][1]
        for t in texts:
            tx, ty, _tw, th = boxes[t["id"]]
            if 0 <= fy - (ty + th) <= HEADING_REACH and abs(tx - fx) <= 48:
                out.append(
                    Finding(
                        "frame-title",
                        6,
                        f"text {t['id']!r} stands in as the heading of frame {f['id']!r}: put "
                        "its words in the frame's label and delete the text",
                        (t["id"],),
                    )
                )
    return out


#: A line that is a paragraph: not a heading, quote, table row, code fence or list item.
_PLAIN = re.compile(r"^(?![#>|`]|[-*] |\d+[.)] )")


def _walls(nodes: list[dict[str, Any]]) -> list[Finding]:
    """Pages that run several plain paragraphs together with no heading between them."""
    out = []
    for n in nodes:
        if n.get("format") != "md":
            continue
        run = longest = bold = 0
        for raw in cs._text(n).split("\n"):
            line = raw.strip()
            if not line:
                continue
            if line.startswith("#"):
                run = 0
            elif _PLAIN.match(line):
                run += 1
                longest = max(longest, run)
                bold += line.startswith("**")
            else:
                run = 0
        if longest >= WALL:
            hint = (
                f" Its {bold} paragraphs that open with a bold phrase are headings written "
                "inline: make each a ### heading over its paragraph."
                if bold >= 2
                else " Put a ## heading over each part."
            )
            out.append(
                Finding(
                    "page-wall",
                    7,
                    f"page {n['id']!r} runs {longest} paragraphs without a heading.{hint}",
                    (n["id"],),
                )
            )
    return out


def _off_scale(nodes: list[dict[str, Any]]) -> list[Finding]:
    """Loose text set at a size the diagram's type scale does not have."""
    scale = sorted({px for px, _bold, _w in D.ROLE_PX.values()})
    roles = {px: role for role, (px, _b, _w) in D.ROLE_PX.items()}
    out = []
    for n in nodes:
        if cs._kind(n) != "text" or n.get("format") == "md" or not cs._text(n).strip():
            continue
        raw = n.get("fontSize")
        size = int(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 20
        if size in scale:
            continue
        near = min(scale, key=lambda s: abs(s - size))
        out.append(
            Finding(
                "text-size",
                8,
                f"text {n['id']!r} is set at {size}, which the type scale does not have: draw "
                f"it with role {roles[near]!r} ({near}), or the role that fits what it is",
                (n["id"],),
            )
        )
    return out
