"""The board summary: what the conductor reads instead of the canvas JSON.

It nests containers as they nest on the board, marks each one ``fits layout`` or
``edited``, lists children in their arrangement's order with ids, text and colour,
and describes where top-level things sit in words rather than coordinates. It is a
reading aid, not a format the board round-trips through: every edit names ids.

A container fits layout when its children still sit where its arrangement puts them,
within one grid step, given the sizes they have now. The arrangements are the ones
:mod:`kiro_crew.surfaces.canvas_layout` lays out with, so the two cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kiro_crew.surfaces import canvas_layout as L

#: A shape's text in the summary is cut to this many characters.
TEXT_LIMIT = 120

Box = tuple[float, float, float, float]


def _num(v: Any, d: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else d


def _box(n: dict[str, Any]) -> Box:
    return _num(n.get("x")), _num(n.get("y")), _num(n.get("width"), 200), _num(n.get("height"), 200)


def _kind(n: dict[str, Any]) -> str:
    shape = n.get("shape")
    if isinstance(shape, str):
        return shape
    return "section" if n.get("type") == "group" else "rect"


def _text(n: dict[str, Any]) -> str:
    raw = n.get("label") if _kind(n) == "section" else n.get("text")
    return raw if isinstance(raw, str) else ""


def shown_color(n: dict[str, Any]) -> str:
    """The colour a shape shows. A text box's text is drawn in its ink, the theme's own
    ink when it has none, which a step writes as black; its swatch is not drawn."""
    if _kind(n) == "text":
        ink = n.get("ink")
        return ink if isinstance(ink, str) else "black"
    sw = n.get("swatch")
    return sw if isinstance(sw, str) else "white"


def _cut(s: str) -> str:
    s = " / ".join(part.strip() for part in s.splitlines() if part.strip())
    return s if len(s) <= TEXT_LIMIT else s[: TEXT_LIMIT - 1].rstrip() + "…"


def _union(boxes: list[Box]) -> Box | None:
    if not boxes:
        return None
    x = min(b[0] for b in boxes)
    y = min(b[1] for b in boxes)
    return x, y, max(b[0] + b[2] for b in boxes) - x, max(b[1] + b[3] for b in boxes) - y


def _centre_in(b: Box, s: Box) -> bool:
    cx, cy = b[0] + b[2] / 2, b[1] + b[3] / 2
    return s[0] <= cx <= s[0] + s[2] and s[1] <= cy <= s[1] + s[3]


@dataclass
class _Container:
    id: str
    meta: dict[str, Any]
    frame: dict[str, Any] | None
    cards: list[dict[str, Any]] = field(default_factory=list)
    labels: list[dict[str, Any]] = field(default_factory=list)
    subs: list["_Container"] = field(default_factory=list)
    fits: bool = True


class _Board:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.nodes = [
            n
            for n in doc.get("nodes", [])
            if isinstance(n, dict) and n.get("type") in ("text", "group")
        ]
        self.edges = [e for e in doc.get("edges", []) if isinstance(e, dict)]
        self.by_id = {n["id"]: n for n in self.nodes if isinstance(n.get("id"), str)}
        self.containers: dict[str, _Container] = {}
        reg = doc.get("layouts")
        self.registry: dict[str, Any] = reg if isinstance(reg, dict) else {}
        self._collect()

    def _collect(self) -> None:
        seen: set[tuple[str, int]] = set()
        for n in self.nodes:
            lay = n.get("layout")
            if (
                isinstance(lay, dict)
                and lay.get("frame")
                and _kind(n) == "section"
                and lay.get("in") == n.get("id")
            ):
                self.containers.setdefault(str(n["id"]), _Container(str(n["id"]), lay, n))
        for cid, rec in self.registry.items():
            if isinstance(cid, str) and isinstance(rec, dict) and cid not in self.containers:
                self.containers[cid] = _Container(cid, rec, None)
        for n in self.nodes:
            lay = n.get("layout")
            if not isinstance(lay, dict):
                continue
            c = self.containers.get(str(lay.get("in")))
            if c is None or n is c.frame:
                continue
            if lay.get("label"):
                c.labels.append(n)
                continue
            at = lay.get("at")
            if not isinstance(at, int) or (c.id, at) in seen:
                continue  # a pasted copy: loose
            seen.add((c.id, at))
            c.cards.append(n)
        for c in self.containers.values():
            parent = (
                self.containers.get(str(c.meta.get("parent")))
                if isinstance(c.meta.get("parent"), str)
                else None
            )
            if parent is not None and parent is not c:
                parent.subs.append(c)
        #: A card's caption, by the card's id: laid out as one part with it.
        self.captions: dict[str, dict[str, Any]] = {}
        for c in self.containers.values():
            for n in c.labels:
                if n["layout"].get("label") == "caption" and isinstance(n["layout"].get("on"), str):
                    self.captions[n["layout"]["on"]] = n
        for c in self.containers.values():
            c.cards.sort(key=lambda n: n["layout"]["at"])
            c.subs.sort(key=lambda s: s.meta.get("parent_at", 0))

    def members(self, c: _Container) -> set[str]:
        out = {n["id"] for n in [*c.cards, *c.labels] if isinstance(n.get("id"), str)}
        if c.frame is not None:
            out.add(c.id)
        for s in c.subs:
            out |= self.members(s)
        return out

    def box(self, c: _Container) -> Box:
        if c.frame is not None:
            return _box(c.frame)
        boxes = [_box(n) for n in [*c.cards, *c.labels]] + [self.box(s) for s in c.subs]
        return _union(boxes) or (0.0, 0.0, 0.0, 0.0)

    def anchor(self, c: _Container) -> str:
        if c.frame is not None:
            return c.id
        rows = self.children(c)
        return rows[0][1] if rows else c.id

    def has_frame(self, c: _Container) -> bool:
        """Whether any container inside *c* is drawn as a section."""
        return any(s.frame is not None or self.has_frame(s) for s in c.subs)

    def empty(self, c: _Container) -> bool:
        return (
            c.frame is None and not c.cards and not c.labels and all(self.empty(s) for s in c.subs)
        )

    def card_box(self, n: dict[str, Any]) -> Box:
        """A card's box, with its caption when it has one."""
        cap = self.captions.get(str(n.get("id")))
        return _union([_box(n), _box(cap)]) if cap is not None else _box(n)  # type: ignore[return-value]

    def children(self, c: _Container) -> list[tuple[int, str, Box, Any]]:
        """``(at, anchor id, box, card node or sub-container)`` in arrangement order."""
        rows: list[tuple[int, str, Box, Any]] = [
            (n["layout"]["at"], str(n.get("id")), self.card_box(n), n) for n in c.cards
        ]
        rows += [(int(s.meta.get("parent_at", 0)), self.anchor(s), self.box(s), s) for s in c.subs]
        rows.sort(key=lambda r: r[0])
        return rows

    def judge(self, c: _Container) -> None:
        for s in c.subs:
            self.judge(s)
        rows = self.children(c)
        headed = c.frame is not None and any(n["layout"].get("label") == "head" for n in c.labels)
        if headed:
            # A whiteboard section's callout is a band under its cards, outside their grid.
            rows = [
                r
                for r in rows
                if isinstance(r[3], _Container) or r[3]["layout"].get("role") != "callout"
            ]
        if not rows:
            c.fits = False
            return
        sizes = [(r[2][2], r[2][3]) for r in rows]
        boxes_kids = any(isinstance(r[3], _Container) for r in rows)
        arrange = c.meta.get("arrange")
        if arrange == "grid":
            cols = L.grid_columns(len(rows), boxes_kids, c.meta.get("columns"))
            offs, w, h = L.arrange_grid(sizes, cols, boxes_kids, c.meta.get("gap"))
            dx = (
                (L.ROW_TITLE_W + L.CARD_GAP)
                if any(n["layout"].get("label") == "row" for n in c.labels)
                else 0
            )
            dy = (
                (L.TITLE_BAND + L.CARD_GAP)
                if any(n["layout"].get("label") == "col" for n in c.labels)
                else 0
            )
            offs = [(x + dx, y + dy) for x, y in offs]
            w, h = w + dx, h + dy
        elif arrange == "sequence":
            offs, w, h = L.arrange_sequence(
                sizes, c.meta.get("direction", "right"), c.meta.get("gaps")
            )
        elif arrange == "cluster":
            offs, w, h = L.arrange_cluster(sizes, boxes_kids)
        elif arrange == "tree":
            index = {r[1]: i for i, r in enumerate(rows)}
            under = []
            for r in rows:
                lay = r[3].meta if isinstance(r[3], _Container) else r[3]["layout"]
                under.append(
                    index.get(str(lay.get("under")), -1) if lay.get("under") is not None else -1
                )
            if under.count(-1) != 1:
                c.fits = False
                return
            offs, w, h = L.arrange_tree(sizes, under, c.meta.get("direction", "down"))
        else:
            c.fits = False
            return
        if c.frame is not None:
            fx, fy, fw, fh = _box(c.frame)
            top = L.frame_top(self.has_frame(c))
            if headed:
                # Its header row (heading, badge, note) sits inside, above the cards.
                noted = any(n["layout"].get("label") == "note" for n in c.labels)
                top += L.snap(L.HEADER_H + (L.NOTE_H if noted else 0) + L.CARD_GAP)
            ox, oy = fx + L.PAD, fy + top
            # A section stretched to match its row may be larger than its content, never
            # smaller; a whiteboard section also holds its callout band below the grid.
            fill = c.meta.get("fill")
            dw, dh = fw - (w + 2 * L.PAD), fh - (h + L.PAD + top)
            if (dw < -L.GRID or (dw > L.GRID and fill not in ("width", "both"))) or (
                dh < -L.GRID or (dh > L.GRID and fill not in ("height", "both") and not headed)
            ):
                c.fits = False
                return
        else:
            ox, oy = rows[0][2][0] - offs[0][0], rows[0][2][1] - offs[0][1]
        c.fits = all(
            abs(r[2][0] - (ox + o[0])) <= L.GRID and abs(r[2][1] - (oy + o[1])) <= L.GRID
            for r, o in zip(rows, offs)
        )


def _where(b: Box, ref: Box, ref_name: str) -> str:
    cx, cy = b[0] + b[2] / 2, b[1] + b[3] / 2
    rx, ry = ref[0] + ref[2] / 2, ref[1] + ref[3] / 2
    dx, dy = cx - rx, cy - ry
    if abs(dx) < (b[2] + ref[2]) / 2 and abs(dy) < (b[3] + ref[3]) / 2:
        return f"near {ref_name}"
    if abs(dx) >= abs(dy):
        return f"{'right-of' if dx > 0 else 'left-of'} {ref_name}"
    return f"{'below' if dy > 0 else 'above'} {ref_name}"


def _protected_sections(
    nodes: list[dict[str, Any]], default: str, rules: list[dict[str, Any]]
) -> set[str]:
    wanted = "allow" if default == "deny" else "deny"
    listed = {
        r["anchor"]["section"]
        for r in rules
        if r.get("rule") == wanted
        and isinstance(r.get("anchor"), dict)
        and isinstance(r["anchor"].get("section"), str)
    }
    sections = {n["id"] for n in nodes if _kind(n) == "section" and isinstance(n.get("id"), str)}
    return sections - listed if default == "deny" else sections & listed


def summarize(
    doc: dict[str, Any],
    *,
    access_default: str = "allow",
    access_rules: list[dict[str, Any]] | None = None,
) -> str:
    """The board summary text for a JSON Canvas document."""
    board = _Board(doc)
    for c in board.containers.values():
        if (
            not isinstance(c.meta.get("parent"), str)
            or c.meta.get("parent") not in board.containers
        ):
            board.judge(c)
    from kiro_crew.surfaces import canvas_patterns

    protected = _protected_sections(board.nodes, access_default, access_rules or [])
    tracked: set[str] = set()
    for c in board.containers.values():
        tracked |= board.members(c)
    # Pattern sections are examples, listed by name at the end, not board content.
    pattern_secs = canvas_patterns.sections(board.nodes)
    in_patterns = {str(n.get("id")) for n in board.nodes if canvas_patterns.inside(n, pattern_secs)}
    tracked |= in_patterns

    stamps: dict[str, list[str]] = {}
    for n in board.nodes:
        lay = n.get("layout")
        if isinstance(lay, dict) and lay.get("label") == "stamp":
            stamps.setdefault(str(lay.get("on")), []).append(_text(n))

    def card_line(n: dict[str, Any]) -> str:
        kind = _kind(n)
        typed = n.get("nodeType")
        label = f"{typed} " if isinstance(typed, str) else "" if kind == "sticky" else f"{kind} "
        marks = stamps.get(str(n.get("id")))
        stamp = f" stamped {' '.join(marks)}" if marks else ""
        return f"{n.get('id')} {label}\"{_cut(_text(n))}\" ({shown_color(n)}){stamp}"

    lines: list[str] = []

    def container_lines(c: _Container, depth: int, where: str = "") -> None:
        pad = "  " * depth
        arr = c.meta.get("arrange", "?")
        opts = []
        if arr == "grid":
            opts.append(f"{c.meta.get('columns', '?')} cols")
        if "direction" in c.meta:
            opts.append(str(c.meta["direction"]))
        state = "fits layout" if c.fits else "edited"
        header = next((n for n in c.labels if n["layout"].get("label") == "head"), None)
        if header is not None:
            # A group named by its header row, boxed in a tinted section or not.
            tint = f" ({c.frame.get('swatch', 'smoke')})" if c.frame is not None else ""
            head = f'group {c.id} heading "{_cut(_text(header))}"{tint}'
        elif c.frame is not None:
            head = f"group {c.id} \"{_cut(_text(c.frame))}\" ({c.frame.get('swatch', 'smoke')})"
        else:
            head = f"container {c.id}"
        prot = " (protected)" if c.id in protected else ""
        shape = " ".join([str(arr), *opts])
        lines.append(f"{pad}{head}{prot} {shape}, {state}{where}")
        rows = board.children(c)
        if arr == "tree":
            # Each node under its parent, so the branches read as a tree.
            by_parent: dict[Any, list[tuple[str, Any]]] = {}
            for _at, anchor, _b, item in rows:
                lay = item.meta if isinstance(item, _Container) else item["layout"]
                by_parent.setdefault(lay.get("under"), []).append((anchor, item))

            def walk(parent: Any, d: int) -> None:
                for anchor, item in by_parent.get(parent, []):
                    if isinstance(item, _Container):
                        container_lines(item, d)
                    else:
                        lines.append(f"{'  ' * d}{card_line(item)}")
                    walk(anchor, d + 1)

            walk(None, depth + 1)
        else:
            for _at, _anchor, _b, item in rows:
                if isinstance(item, _Container):
                    container_lines(item, depth + 1)
                else:
                    lines.append(f"{pad}  {card_line(item)}")
        if c.frame is not None:
            fb = _box(c.frame)
            extra = [
                n
                for n in board.nodes
                if n.get("id") not in tracked and _kind(n) != "section" and _centre_in(_box(n), fb)
            ]
            for n in extra:
                tracked.add(str(n.get("id")))
                lines.append(f"{pad}  {card_line(n)} (added by hand)")

    tops: list[tuple[Box, str, Any]] = []
    for c in board.containers.values():
        parent = c.meta.get("parent")
        if (not isinstance(parent, str) or parent not in board.containers) and not board.empty(c):
            if board.members(c) <= in_patterns:
                continue
            tops.append((board.box(c), c.id, c))
    plain_sections = [
        n for n in board.nodes if _kind(n) == "section" and n.get("id") not in tracked
    ]
    for s in plain_sections:
        tops.append((_box(s), str(s.get("id")), s))
        tracked.add(str(s.get("id")))
    tops.sort(key=lambda t: (t[0][1], t[0][0]))

    total = len(board.nodes)
    every = _union([_box(n) for n in board.nodes])
    if every is None:
        drawn = doc.get("mode") if doc.get("mode") in ("thinking", "diagram") else ""
        return f"board is empty ({drawn} mode)\n" if drawn else "board is empty\n"
    patterns = canvas_patterns.listing(doc)
    mode = f" ({doc['mode']} mode)" if doc.get("mode") in ("thinking", "diagram") else ""
    if not mode and doc.get("look") in L.LOOKS:
        # The look every new group on this whiteboard is drawn in.
        mode = f", look {doc['look']}"
    lines.append(f"board {int(every[2])} x {int(every[3])}, {total} shapes{mode}")
    for i, (b, name, item) in enumerate(tops):
        where = ""
        if i > 0:
            ref = min(tops[:i], key=lambda t: abs(t[0][0] - b[0]) + abs(t[0][1] - b[1]))
            where = ", " + _where(b, ref[0], ref[1])
        if isinstance(item, _Container):
            container_lines(item, 0, where)
        else:
            prot = " (protected)" if name in protected else ""
            lines.append(
                f"group {name} \"{_cut(_text(item))}\" ({item.get('swatch', 'smoke')}){prot} edited{where}"
            )
            sb = _box(item)
            for n in board.nodes:
                if n.get("id") not in tracked and _kind(n) != "section" and _centre_in(_box(n), sb):
                    tracked.add(str(n.get("id")))
                    lines.append(f"  {card_line(n)}")
    loose = [n for n in board.nodes if n.get("id") not in tracked]
    if loose:
        lines.append("loose")
        refs = [(t[0], t[1]) for t in tops]
        for n in loose:
            b = _box(n)
            near = (
                min(refs, key=lambda r: abs(r[0][0] - b[0]) + abs(r[0][1] - b[1])) if refs else None
            )
            lines.append(f"  {card_line(n)}" + (f" {_where(b, near[0], near[1])}" if near else ""))
    drawn = [
        e
        for e in board.edges
        if not isinstance(e.get("layout"), dict) and str(e.get("fromNode")) not in in_patterns
    ]
    if drawn:
        lines.append(
            "lines  "
            + "  ".join(
                f"{e.get('id')}:{e.get('fromNode')}->{e.get('toNode')}"
                + (f' "{_cut(str(e["label"]))}"' if e.get("label") else "")
                for e in drawn
            )
        )
    lines.extend(patterns)
    return "\n".join(lines) + "\n"


def shapes_in_full(doc: dict[str, Any], ids: list[str]) -> list[dict[str, Any]]:
    """The named shapes with their whole text and boxes."""
    want = set(ids)
    out = []
    for n in doc.get("nodes", []):
        if isinstance(n, dict) and n.get("id") in want:
            x, y, w, h = _box(n)
            out.append(
                {
                    "id": n.get("id"),
                    "kind": _kind(n),
                    "x": x,
                    "y": y,
                    "w": w,
                    "h": h,
                    "text": _text(n),
                    "color": shown_color(n),
                    **{k: n[k] for k in ("fontSize", "bold") if k in n},
                    **({"layout": n["layout"]} if isinstance(n.get("layout"), dict) else {}),
                }
            )
    return out
