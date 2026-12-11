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

A diagram board adds to these: shapes that overlap, with a ready move step to paste; a
member sticking out of its frame and a shape lying on a frame it is not in; several nodes
with no line and no frame; and a stricter board shape.

The worst kinds come first, and a kind that fires on many shapes is described for the
first few and listed by id after that, so a broken board does not fill the agent's
context with one message a shape.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_summary as cs
from kiro_crew.surfaces import canvas_work

Box = tuple[float, float, float, float]

#: The most warnings one write reports; the worst come first.
MAX_WARNINGS = 12
#: Of one kind, this many are described in full and the rest listed by id.
DESCRIBED_PER_KIND = 3

#: A board wider than this many times its height, or taller than this many times its
#: width, and past a size no screen shows at once, reads as a strip or a tower.
MAX_WIDE, MAX_TALL = 3.0, 1.6
STRIP_MIN_W, TOWER_MIN_H = 2400, 1800
#: A diagram wider than this many times its height, or taller than this many times its
#: width, past :data:`DIAGRAM_MIN_SIDE` on its longer side, does not fit a screen.
DIAGRAM_ASPECT = 2.6
DIAGRAM_MIN_SIDE = 900
#: The gap a suggested move leaves between the shape and the one it clears.
GUTTER = 24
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
    """What a person would see is wrong with *doc*, worst first, in words."""
    return _report(findings(doc))


def findings(doc: dict[str, Any]) -> list[Finding]:
    """Every finding on *doc*, each with its kind, in the order the checks ran."""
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

    # A diagram board's page routes each line round the shapes between its ends, and its
    # map draws lines across frames, so those two line checks are for thinking boards.
    routed_lines = D.is_diagram_board(doc)
    for e in edges:
        src, dst = e.get("fromNode"), e.get("toNode")
        if routed_lines or src not in boxes or dst not in boxes:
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
    mode = doc.get("mode")
    if mode in ("thinking", "diagram"):
        diagram = mode == "diagram"
        if diagram:
            found.extend(_overlaps(nodes, boxes))
            found.extend(_frame_members(nodes, frames, boxes, holders, found))
        found.extend(_board_shape(nodes, boxes, diagram))
        found.extend(_strays(nodes, boxes, top_frame))
        found.extend(_unconnected(nodes, edges, near_frame))
        if diagram:
            found.extend(_orphans(nodes, edges, holders))
        found.extend(_frame_titles(nodes, frames, boxes))
        found.extend(_walls(nodes))
        found.extend(_off_scale(nodes, diagram))
    return found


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


def _board_shape(
    nodes: list[dict[str, Any]], boxes: dict[str, Box], diagram: bool = False
) -> list[Finding]:
    """A board that is a strip or a tower, which no screen shows whole."""
    if len(nodes) < (4 if diagram else 6):
        return []
    x0 = min(boxes[n["id"]][0] for n in nodes)
    y0 = min(boxes[n["id"]][1] for n in nodes)
    w = max(boxes[n["id"]][0] + boxes[n["id"]][2] for n in nodes) - x0
    h = max(boxes[n["id"]][1] + boxes[n["id"]][3] for n in nodes) - y0
    if w < 1 or h < 1:
        return []
    if diagram:
        return _diagram_shape(w, h)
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


def _diagram_shape(w: float, h: float) -> list[Finding]:
    """A diagram wider or taller than :data:`DIAGRAM_ASPECT` times its other side."""
    if max(w, h) < DIAGRAM_MIN_SIDE:
        return []
    if w / h > DIAGRAM_ASPECT:
        return [
            Finding(
                "board-shape",
                4,
                f"the board is {w / h:.1f}x wider than tall ({int(w)}x{int(h)}) and will not fit "
                "a screen: put fewer cells in each row of the arrange grid and more rows, or "
                "group related shapes into frames that stack",
            )
        ]
    if h / w > DIAGRAM_ASPECT:
        return [
            Finding(
                "board-shape",
                4,
                f"the board is {h / w:.1f}x taller than wide ({int(w)}x{int(h)}): put more "
                "cells in each row of the arrange grid and fewer rows",
            )
        ]
    return []


def _reading_key(box: Box) -> tuple[int, float]:
    """Top to bottom, then left to right; tops within 8 of each other share a row."""
    return round(box[1] / 8), box[0]


def _clear_step(nid: str, mover: Box, fixed: Box) -> str:
    """A move step that takes *mover* clear of *fixed* by the smaller axis plus a gutter."""
    dx = min(mover[0] + mover[2], fixed[0] + fixed[2]) - max(mover[0], fixed[0])
    dy = min(mover[1] + mover[3], fixed[1] + fixed[3]) - max(mover[1], fixed[1])
    x, y = mover[0], mover[1]
    if dx <= dy:
        x = fixed[0] + fixed[2] + GUTTER if mover[0] >= fixed[0] else fixed[0] - mover[2] - GUTTER
    else:
        y = fixed[1] + fixed[3] + GUTTER if mover[1] >= fixed[1] else fixed[1] - mover[3] - GUTTER
    # Snapped outward to the grid, so the gutter is never eaten.
    if x != mover[0]:
        x = math.ceil(x / 8) * 8 if x > mover[0] else math.floor(x / 8) * 8
    if y != mover[1]:
        y = math.ceil(y / 8) * 8 if y > mover[1] else math.floor(y / 8) * 8
    return json.dumps({"op": "move", "id": nid, "x": int(x), "y": int(y)}, separators=(",", ":"))


def _overlaps(nodes: list[dict[str, Any]], boxes: dict[str, Box]) -> list[Finding]:
    """Pairs of shapes, neither a frame, whose boxes intersect."""
    flat = [n["id"] for n in nodes if cs._kind(n) != "section"]
    out = []
    for i, a in enumerate(flat):
        for b in flat[i + 1 :]:
            if not _overlap(boxes[a], boxes[b]):
                continue
            first, later = sorted((a, b), key=lambda k: _reading_key(boxes[k]))
            step = _clear_step(later, boxes[later], boxes[first])
            out.append(
                Finding(
                    "overlap",
                    1,
                    f"{first!r} and {later!r} overlap: move {later!r} clear, paste {step}",
                    (later,),
                )
            )
    return out


def _frame_members(
    nodes: list[dict[str, Any]],
    frames: list[dict[str, Any]],
    boxes: dict[str, Box],
    holders: Any,
    found: list[Finding],
) -> list[Finding]:
    """Members sticking out of their frame, and shapes lying on a frame not theirs."""
    out = []
    straddlers = {i for f in found if f.kind == "straddle" for i in f.ids}
    for n in nodes:
        if cs._kind(n) == "section":
            continue
        own = boxes[n["id"]]
        held = {f["id"] for f in holders(n["id"])}
        for f in frames:
            fbox = boxes[f["id"]]
            if f["id"] in held:
                loose = (
                    own[0] < fbox[0] - 1
                    or own[1] < fbox[1] - 1
                    or own[0] + own[2] > fbox[0] + fbox[2] + 1
                    or own[1] + own[3] > fbox[1] + fbox[3] + 1
                )
                if loose:
                    out.append(
                        Finding(
                            "escaped",
                            3,
                            f"{n['id']!r} sticks out of frame {f['id']!r}: move it inside, or "
                            "arrange the board again so the frame is sized around its contents",
                            (n["id"],),
                        )
                    )
            elif n["id"] not in straddlers and _overlap(own, fbox):
                out.append(
                    Finding(
                        "trespass",
                        3,
                        f"{n['id']!r} sits on frame {f['id']!r}, which it is not in: frame it "
                        "there, or move it out",
                        (n["id"],),
                    )
                )
    return out


def _orphans(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]], holders: Any
) -> list[Finding]:
    """Typed nodes with no line and no frame; one alone is fine, several float."""
    linked = {str(e.get(k)) for e in edges for k in ("fromNode", "toNode")}
    loose = [
        n["id"]
        for n in nodes
        if n.get("nodeType")
        and n.get("nodeType") != "note"
        and n.get("format") != "md"
        and n["id"] not in linked
        and not holders(n["id"])
    ]
    if len(loose) < 2:
        return []
    return [
        Finding(
            "orphans",
            6,
            f"{len(loose)} nodes have no line and no frame ({', '.join(map(repr, loose[:4]))}): "
            "connect them or put them in a frame so they do not float",
            tuple(loose),
        )
    ]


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


def _off_scale(nodes: list[dict[str, Any]], diagram: bool = False) -> list[Finding]:
    """Text set at a size the diagram's type scale does not have.

    A diagram also checks the text of typed nodes that carry a size, against the roles'
    sizes and the node text size.
    """
    scale = sorted({px for px, _bold, _w in D.ROLE_PX.values()})
    roles = {px: role for role, (px, _b, _w) in D.ROLE_PX.items()}
    if diagram:
        # A Work board's own nine-step scale, with its node and sticky text sizes.
        scale = sorted(canvas_work.scale_sizes())
        roles = canvas_work.role_for_size()
    out = []
    for n in nodes:
        if n.get("format") == "md" or not cs._text(n).strip():
            continue
        raw = n.get("fontSize")
        num = None if isinstance(raw, bool) or not isinstance(raw, (int, float)) else raw
        sized = num is not None
        if cs._kind(n) == "section" or (cs._kind(n) != "text" and not (diagram and sized)):
            continue
        size = 20 if num is None else (float(num) if diagram else int(num))
        if any(abs(size - s) <= (0.5 if diagram else 0) for s in scale):
            continue
        near = min(scale, key=lambda s: abs(s - size))
        out.append(
            Finding(
                "text-size",
                8,
                (
                    f"text {n['id']!r} is set at {size:g}, which the type scale does not have: draw "
                    f"it with role {roles[near]!r} ({near}), or the role that fits what it is"
                    if cs._kind(n) == "text"
                    else f"{n['id']!r} is set at {size:g}, which the type scale does not have: use "
                    f"{near} ({roles[near]}), or leave the size to the node"
                ),
                (n["id"],),
            )
        )
    return out
