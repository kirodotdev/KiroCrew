"""Patterns: sections a person marked as examples for the board to reuse.

A section node carrying ``"pattern": {"name": ..., "description": ...}`` is a
pattern. Its contents are the shapes whose centre lies inside it. The conductor
sees the board's patterns as a list of names and descriptions in the board summary,
and reads one in full on request:

* content the gateway laid out from a ``container`` step still carries its
  ``layout`` records, so it is read back as the ``container`` steps that would draw
  it again: the conductor sends the same steps with its own content;
* content drawn by hand is read back as its shapes, and the ``pattern`` step of
  :mod:`kiro_crew.surfaces.canvas_ops` places a copy of them with new text.

Pattern sections are protected from agents, so a conductor using an example never
rewrites it.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from kiro_crew.surfaces import canvas_layout as L
from kiro_crew.surfaces import canvas_summary as cs

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

#: A pattern's description in the summary is cut to this many characters.
DESCRIPTION_LIMIT = 200


def pattern_of(n: Any) -> dict[str, str] | None:
    """The ``{name, description}`` of a pattern section, or None for any other node."""
    if not isinstance(n, dict) or cs._kind(n) != "section":
        return None
    p = n.get("pattern")
    if not isinstance(p, dict):
        return None
    name = p.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        return None
    desc = p.get("description")
    return {
        "name": name,
        "description": desc if isinstance(desc, str) else "",
        "mode": "copy" if p.get("mode") == "copy" else "follow",
    }


def sections(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The board's pattern sections, the first of each name only."""
    seen: set[str] = set()
    out = []
    for n in nodes:
        p = pattern_of(n)
        if p and p["name"] not in seen:
            seen.add(p["name"])
            out.append(n)
    return out


def inside(n: dict[str, Any], secs: list[dict[str, Any]]) -> bool:
    """Whether *n* is a pattern section or lies inside one."""
    return any(n is s or cs._centre_in(cs._box(n), cs._box(s)) for s in secs)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def find(doc: dict[str, Any], name: str) -> dict[str, Any] | None:
    """Pattern *name*'s section; asking by its title ("Pattern A") finds ``pattern-a`` too."""
    secs = sections([n for n in doc.get("nodes", []) if isinstance(n, dict)])
    want = _slug(name)
    for s in secs:
        if pattern_of(s)["name"] == name:  # type: ignore[index]
            return s
    for s in secs:
        if want and want in (pattern_of(s)["name"], _slug(cs._text(s))):  # type: ignore[index]
            return s
    return None


def contents(doc: dict[str, Any], sec: dict[str, Any]) -> list[dict[str, Any]]:
    """The shapes inside pattern section *sec*, back to front, without the section."""
    box = cs._box(sec)
    return [
        n
        for n in doc.get("nodes", [])
        if isinstance(n, dict)
        and n is not sec
        and n.get("type") in ("text", "group")
        and cs._centre_in(cs._box(n), box)
    ]


def listing(doc: dict[str, Any]) -> list[str]:
    """The summary's ``patterns`` lines, empty when the board has none.

    Each pattern carries a ``style`` line under it, so the conductor sees the person's
    colours, text sizes and shapes without reading the pattern in full, and can carry
    them into everything it draws, not only what copies the pattern.
    """
    board = cs._Board(doc)
    lines = []
    for s in sections(board.nodes):
        p = pattern_of(s)
        assert p is not None
        how = "laid out" if _structures(board, s) else "drawn"
        use = "copy exactly" if p["mode"] == "copy" else "follow the thinking"
        desc = p["description"][:DESCRIPTION_LIMIT]
        lines.append(f"  {p['name']}  {desc} ({how}, {use})".rstrip())
        look = style(contents(doc, s))
        if look:
            lines.append(f"    style  {look}")
    return ["patterns", *lines] if lines else []


def style(shapes: list[dict[str, Any]]) -> str:
    """A one-line digest of how *shapes* look: fills, text colours, sizes, kinds."""
    fills: Counter[str] = Counter()
    inks: Counter[str] = Counter()
    sizes: Counter[int] = Counter()
    kinds: Counter[str] = Counter()
    for n in shapes:
        kind = cs._kind(n)
        if kind == "section":
            continue
        kinds[kind] += 1
        if kind == "text":
            inks[cs.shown_color(n)] += 1
        else:
            fills[cs.shown_color(n)] += 1
        size = n.get("fontSize")
        if isinstance(size, (int, float)) and not isinstance(size, bool) and cs._text(n):
            sizes[int(size)] += 1

    def top(c: Counter[Any]) -> str:
        return ", ".join(str(k) for k, _ in c.most_common(5))

    parts = []
    if fills:
        parts.append(f"fills {top(fills)}")
    if inks:
        parts.append(f"text {top(inks)}")
    if sizes:
        parts.append(f"sizes {', '.join(str(s) for s in sorted(sizes, reverse=True))}")
    if kinds:
        parts.append(f"shapes {top(kinds)}")
    return "; ".join(parts)


def detail(doc: dict[str, Any], name: str) -> dict[str, Any] | None:
    """Pattern *name* in full: its steps when laid out, else its shapes."""
    sec = find(doc, name)
    if sec is None:
        return None
    p = pattern_of(sec)
    assert p is not None
    board = cs._Board(doc)
    tops = _structures(board, sec)
    out: dict[str, Any] = {**p}
    copy_it = p["mode"] == "copy"
    if tops:
        stamps = _stamps(board)
        out["steps"] = [{"op": "container", **_step(board, c, stamps)} for c in tops]
        out["use"] = (
            "Send these container steps with your own content in place of the example's, "
            "keeping their arrangement, headings, roles, colours and stamps, and add place. "
            + (
                "Keep the example's number of cards and groups: this pattern is copied exactly."
                if copy_it
                else "The example's numbers are only an example: use as many cards and groups "
                "as your content needs, and leave out parts it does not need."
            )
        )
        return out
    shapes = contents(doc, sec)
    box = cs._union([cs._box(n) for n in shapes]) or (0.0, 0.0, 0.0, 0.0)
    out["size"] = {"w": int(box[2]), "h": int(box[3])}
    if not copy_it:
        out.update(anatomy(doc, shapes))
        out["shapes"] = [_flat(n, box) for n in shapes]
        out["use"] = (
            "This pattern is a way of thinking, drawn with these parts. Do not copy the "
            "example or its counts. Work out how your content breaks into the same parts "
            "and connections, as many of each as it needs, and draw it: a container laid "
            "out the way the connections run (a tree with direction right for branching "
            "left to right, a sequence for steps), each card with "
            '"like":"<the part\'s like id>", "caption":{"text":...,"like":"<id>"} for a '
            'part that sits under another, and "lines_like":"<the connection\'s like id>" '
            "for its lines. Add a part that sits beside others (a note pointing at "
            'something) with {"op":"add","like":"<id>","place":"near <id>"} and '
            '{"op":"connect","from":...,"to":...,"like":"<line id>"}.'
        )
        return out
    out["shapes"] = [_flat(n, box) for n in shapes]
    out["use"] = (
        'Place a copy with {"op":"pattern","name":"' + p["name"] + '","x":...,"y":...,'
        '"text":{"<shape id>":"new text"}} (or "place" instead of x and y); shapes you give '
        "no text keep the example's. size is the copy's width and height."
    )
    return out


# ---- reading a drawn pattern as parts and connections ----------------------------

#: How far under a shape a text may start and still be that shape's caption.
CAPTION_REACH = 48

#: Placeholder text names a part only when it is this short.
PART_NAME_LIMIT = 24


def _look_key(n: dict[str, Any]) -> tuple[Any, ...]:
    return (
        cs._kind(n),
        cs.shown_color(n),
        n.get("fontSize"),
        bool(n.get("bold")),
        n.get("fill"),
        n.get("border"),
    )


def _describe(n: dict[str, Any]) -> str:
    kind = cs._kind(n)
    color = cs.shown_color(n)
    _x, _y, w, h = cs._box(n)
    size = n.get("fontSize")
    bits = [f"{color} text" if kind == "text" else f"{color} {kind}"]
    if size:
        bits.append(f"size {size}")
    if n.get("bold"):
        bits.append("bold")
    if n.get("border") == "none":
        bits.append("no outline")
    bits.append(f"{int(w)}x{int(h)}")
    return ", ".join(bits)


def _caption_of(n: dict[str, Any], shapes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The shape a text sits close under, its left edge inside that shape's width."""
    if cs._kind(n) != "text":
        return None
    x, y, _w, _h = cs._box(n)
    best = None
    for m in shapes:
        if m is n or cs._kind(m) in ("text", "section"):
            continue
        mx, my, mw, mh = cs._box(m)
        gap = y - (my + mh)
        if 0 <= gap <= CAPTION_REACH and mx - GRID_SLACK <= x <= mx + mw:
            if best is None or gap < best[0]:
                best = (gap, m)
    return best[1] if best else None


GRID_SLACK = 24


def anatomy(doc: dict[str, Any], shapes: list[dict[str, Any]]) -> dict[str, Any]:
    """A drawn pattern's ``parts`` (shapes that look alike, named by their placeholder
    text when it names them), the ``connections`` between parts, and which way they run.

    Each part and connection carries ``like``, the id of one example, for drawing new
    content that looks the same.
    """
    ids = {str(n.get("id")): n for n in shapes}
    under = {str(n.get("id")): _caption_of(n, shapes) for n in shapes}
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for n in shapes:
        key = (*_look_key(n), "caption" if under[str(n.get("id"))] is not None else "")
        groups.setdefault(key, []).append(n)
    part_of: dict[str, str] = {}
    used: set[str] = set()
    named: list[tuple[str, list[dict[str, Any]]]] = []
    for members in groups.values():
        texts = {cs._text(n).strip().lower() for n in members}
        first = members[0]
        kind = cs._kind(first)
        name = ""
        if len(texts) == 1:
            only = next(iter(texts))
            if only and len(only) <= PART_NAME_LIMIT and not only.startswith("lorem"):
                name = re.sub(r"[^a-z0-9]+", "-", only).strip("-")
        if not name:
            if under[str(first.get("id"))] is not None:
                name = "detail"
            elif kind == "sticky":
                name = "note"
            else:
                name = kind
        base, k = name, 1
        while name in used:
            k += 1
            name = f"{base}-{k}"
        used.add(name)
        for n in members:
            part_of[str(n.get("id"))] = name
        named.append((name, members))
    parts = []
    for name, members in named:
        first = members[0]
        entry: dict[str, Any] = {
            "part": name,
            "like": first.get("id"),
            "count": len(members),
            "look": _describe(first),
        }
        host = under[str(first.get("id"))]
        if host is not None:
            entry["under"] = part_of[str(host.get("id"))]
        parts.append(entry)
    links: dict[tuple[str, str], dict[str, Any]] = {}
    dx = dy = 0.0
    for e in doc.get("edges", []):
        if not isinstance(e, dict):
            continue
        a, b = str(e.get("fromNode")), str(e.get("toNode"))
        if a not in ids or b not in ids:
            continue
        ax, ay, aw, ah = cs._box(ids[a])
        bx, by, bw, bh = cs._box(ids[b])
        dx += (bx + bw / 2) - (ax + aw / 2)
        dy += (by + bh / 2) - (ay + ah / 2)
        pair = (part_of[a], part_of[b])
        if pair in links:
            links[pair]["count"] += 1
            continue
        color = e.get("swatch") if isinstance(e.get("swatch"), str) else "default"
        links[pair] = {
            "from": pair[0],
            "to": pair[1],
            "like": e.get("id"),
            "count": 1,
            "look": f"{color} {e.get('line', 'elbow')} line"
            + (", dashed" if e.get("dashed") else ""),
        }
    out: dict[str, Any] = {"parts": parts, "connections": list(links.values())}
    if links:
        out["runs"] = (
            ("left to right" if dx >= 0 else "right to left")
            if abs(dx) >= abs(dy)
            else ("top down" if dy >= 0 else "bottom up")
        )
    return out


# ---- reading laid-out content back as steps --------------------------------------


def _structures(board: cs._Board, sec: dict[str, Any]) -> list[cs._Container]:
    """The top-level containers inside *sec*, or the one *sec* is the frame of."""
    sec_id = sec.get("id")
    own = board.containers.get(str(sec_id))
    if own is not None and own.frame is sec:
        return [own]
    box = cs._box(sec)
    out = []
    for c in board.containers.values():
        parent = c.meta.get("parent")
        if isinstance(parent, str) and parent in board.containers:
            continue
        if board.empty(c):
            continue
        cb = board.box(c)
        if cs._centre_in(cb, box):
            out.append(c)
    out.sort(key=lambda c: (board.box(c)[1], board.box(c)[0]))
    return out


def _stamps(board: cs._Board) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in board.nodes:
        lay = n.get("layout")
        if isinstance(lay, dict) and lay.get("label") == "stamp" and isinstance(lay.get("on"), str):
            out.setdefault(lay["on"], cs._text(n))
    return out


_color = cs.shown_color


def _card(n: dict[str, Any], stamps: dict[str, str], card_color: str | None) -> Any:
    raw = n.get("layout")
    lay: dict[str, Any] = raw if isinstance(raw, dict) else {}
    role = lay.get("role") if isinstance(lay.get("role"), str) else None
    text = cs._text(n)
    spec: dict[str, Any] = {}
    if role:
        spec["role"] = role
        if role != "rule":
            spec["text"] = text
        default = L.ROLES[role][3] if role in L.ROLES else ""
        if default and _color(n) != default:
            spec["color"] = _color(n)
    else:
        spec["text"] = text
        kind = cs._kind(n)
        if kind != "sticky":
            spec["kind"] = kind
        if _color(n) != card_color:
            spec["color"] = _color(n)
    stamp = stamps.get(str(n.get("id")))
    if stamp:
        spec["stamp"] = stamp
    return text if set(spec) == {"text"} else spec


def _step(board: cs._Board, c: cs._Container, stamps: dict[str, str]) -> dict[str, Any]:
    meta = c.meta
    step: dict[str, Any] = {"arrange": meta.get("arrange", "grid")}
    for key in ("direction", "columns"):
        if key in meta:
            step[key] = meta[key]
    if "gaps" in meta:
        step["arrows"] = False
    if c.frame is not None:
        # A group drawn as a box round its own heading has no title of its own.
        if not c.frame.get("titleInside") or cs._text(c.frame):
            step["title"] = cs._text(c.frame)
        sw = c.frame.get("swatch")
        if isinstance(sw, str):
            step["color"] = sw
    labels = {str(n["layout"].get("label")): n for n in c.labels}
    head = labels.get("head")
    if head is not None:
        step["heading"] = cs._text(head)
        if cs._kind(head) == "rect":
            step["pill"] = _color(head)
    if "badge" in labels:
        step["badge"] = cs._text(labels["badge"])
    if "note" in labels:
        step["note"] = cs._text(labels["note"])
    for which, key in (("col", "column_titles"), ("row", "row_titles")):
        titles = sorted(
            (n for n in c.labels if n["layout"].get("label") == which),
            key=lambda n: n["layout"].get("at", 0),
        )
        if titles:
            step[key] = [cs._text(n) for n in titles]
    plain = [n for n in c.cards if not n["layout"].get("role")]
    colours = Counter(_color(n) for n in plain)
    card_color = colours.most_common(1)[0][0] if colours else None
    if card_color and card_color != L.DEFAULT_CARD:
        step["card_color"] = card_color
    elif not card_color:
        card_color = L.DEFAULT_CARD
    rows = board.children(c)
    if meta.get("arrange") == "tree":
        by_parent: dict[Any, list[tuple[str, Any]]] = {}
        for _at, anchor, _b, item in rows:
            lay = item.meta if isinstance(item, cs._Container) else item["layout"]
            by_parent.setdefault(lay.get("under"), []).append((anchor, item))

        def node(anchor: str, item: Any) -> Any:
            if isinstance(item, cs._Container):
                return _step(board, item, stamps)
            spec = _card(item, stamps, card_color)
            kids = [node(a, i) for a, i in by_parent.get(anchor, [])]
            if kids:
                spec = {"text": spec} if isinstance(spec, str) else spec
                spec["children"] = kids
            return spec

        step["children"] = [node(a, i) for a, i in by_parent.get(None, [])]
    else:
        step["children"] = [
            (
                _step(board, item, stamps)
                if isinstance(item, cs._Container)
                else _card(item, stamps, card_color)
            )
            for _at, _anchor, _b, item in rows
        ]
    return step


def _flat(n: dict[str, Any], origin: cs.Box) -> dict[str, Any]:
    x, y, w, h = cs._box(n)
    out: dict[str, Any] = {
        "id": n.get("id"),
        "kind": cs._kind(n),
        "text": cs._text(n),
        "x": int(x - origin[0]),
        "y": int(y - origin[1]),
        "w": int(w),
        "h": int(h),
        "color": _color(n),
    }
    for key in ("fontSize", "bold"):
        if key in n:
            out[key] = n[key]
    return out
