"""Small edits to a canvas surface's target, applied as a list of steps.

The agent's ``canvas_apply`` tool sends a list of steps instead of rewriting the
whole canvas, so a write carries only what changes and the agent has far less to
generate before anything lands on the board.

A canvas is stored as a JSON Canvas document, ``{"kirocanvas": 1, "nodes": [...],
"edges": [...]}`` (see ``website/src/components/canvas/jsonCanvas.ts``). Every step
edits that document in place and keeps every node, edge and field it does not
touch, including ones this module has no word for.

Steps, each a JSON object with an ``op``:

* ``add``     ``{kind, x, y, w?, h?, text?, color?, size?, bold?, role?, id?}`` a new
  shape; ``role`` (heading, callout, note) picks its kind, size and weight
* ``move``    ``{id, x?, y?, w?, h?}``                    place or size
* ``text``    ``{id, text}``                               a shape's text, a section's title
* ``style``   ``{id, color?, kind?, size?, bold?}``        a shape's colour, kind or text
* ``delete``  ``{id}``                                     a shape and its lines
* ``connect`` ``{from, to, id?, line?}``                   a line between two shapes
* ``unlink``  ``{id}``                                     a line
* ``container`` ``{arrange, title?, children, place?, ...}``  a laid-out container
  (:mod:`kiro_crew.surfaces.canvas_layout`), expanded into ``add`` and ``connect``;
  ``add`` also takes ``place`` in place of ``x``/``y``.
* ``pattern`` ``{name, place?, text?, id?}``              a copy of a pattern's shapes
  (:mod:`kiro_crew.surfaces.canvas_patterns`), with ``text`` mapping a shape id in the
  pattern to its new text.

Shapes in a pattern section are the person's examples: no step may change them.

A batch applies whole or not at all: the first step that cannot apply refuses the
batch with its index and why, and nothing is written.

Protection comes from the surface's access rules: a shape whose centre lies inside
a section agents may not change, or that section itself, refuses every step that
would change it, and a new shape cannot be placed inside one.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
from typing import Any

from kiro_crew.surfaces import canvas_layout, canvas_patterns

FORMAT_MARK = "kirocanvas"

KINDS = ("sticky", "rect", "ellipse", "diamond", "text", "section")

#: The size a shape takes when the step gives none, as the editor's tools draw it.
DEFAULT_SIZE: dict[str, tuple[int, int]] = {
    "sticky": (200, 200),
    "rect": (220, 130),
    "ellipse": (180, 130),
    "diamond": (170, 150),
    "text": (220, 40),
    "section": (300, 360),
}

#: The colour a shape takes when the step gives none.
DEFAULT_COLOR: dict[str, str] = {"sticky": "yellow", "section": "smoke"}

COLORS = frozenset(
    {
        "black",
        "dark",
        "red",
        "orange",
        "yellow",
        "green",
        "teal",
        "blue",
        "violet",
        "magenta",
        "white",
        "silver",
        "smoke",
        "rose",
        "peach",
        "cream",
        "mint",
        "ice",
        "sky",
        "lavender",
        "blush",
    }
)

LINES = frozenset({"elbow", "straight", "curve"})

#: The fields that make up a line's look, copied from the line one is ``like``.
LINE_LOOK = ("color", "swatch", "line", "dashed", "fromEnd", "toEnd")

SIDES = ("top", "right", "bottom", "left")


def _facing(a: Any, b: Any) -> dict[str, str]:
    """The sides two boxes face each other on, for a line a layout draws between them."""
    if a is None or b is None:
        return {}
    dx = (b[0] + b[2] / 2) - (a[0] + a[2] / 2)
    dy = (b[1] + b[3] / 2) - (a[1] + a[3] / 2)
    if abs(dx) * (a[3] + b[3]) >= abs(dy) * (a[2] + b[2]):
        return (
            {"from_side": "right", "to_side": "left"}
            if dx > 0
            else {"from_side": "left", "to_side": "right"}
        )
    return (
        {"from_side": "bottom", "to_side": "top"}
        if dy > 0
        else {"from_side": "top", "to_side": "bottom"}
    )


#: The most steps one call applies; a bigger change goes in several calls.
MAX_STEPS = 60

#: The most shapes one call may add, counting what its containers expand into.
MAX_NEW_SHAPES = 400


def _drawable(n: Any) -> bool:
    return isinstance(n, dict) and n.get("type") in ("text", "group")


def _occupied(nodes: list[dict[str, Any]]) -> list[tuple[float, float, float, float]]:
    """The boxes of every shape on the board, which new content must stay clear of."""
    return [_box(n) for n in nodes if _drawable(n)]


def _container_box(
    nodes: list[dict[str, Any]], cid: str, registry: dict[str, Any] | None = None
) -> tuple[float, float, float, float] | None:
    """The box round container *cid*: its own shapes and those of the containers in it."""
    ids = {cid}
    reg = registry or {}
    grew = True
    while grew:
        grew = False
        for n in nodes:
            lay = n.get("layout") if _drawable(n) else None
            if (
                isinstance(lay, dict)
                and lay.get("parent") in ids
                and isinstance(lay.get("in"), str)
                and lay["in"] not in ids
            ):
                ids.add(lay["in"])
                grew = True
        for sub, rec in reg.items():
            if isinstance(rec, dict) and rec.get("parent") in ids and sub not in ids:
                ids.add(sub)
                grew = True
    boxes = [
        _box(n)
        for n in nodes
        if _drawable(n) and isinstance(n.get("layout"), dict) and n["layout"].get("in") in ids
    ]
    if not boxes:
        return None
    x = min(b[0] for b in boxes)
    y = min(b[1] for b in boxes)
    return (
        x,
        y,
        max(b[0] + b[2] for b in boxes) - x,
        max(b[1] + b[3] for b in boxes) - y,
    )


def _anchor_box(
    nodes: list[dict[str, Any]], ref: str, registry: dict[str, Any] | None = None
) -> tuple[float, float, float, float] | None:
    """The box a ``place`` names: a shape's, else a container's."""
    for n in nodes:
        if _drawable(n) and n.get("id") == ref:
            return _box(n)
    return _container_box(nodes, ref, registry)


def _prune_layouts(doc: dict[str, Any]) -> None:
    """Drop entries of the ``layouts`` map for containers with no shapes left on the board."""
    reg = doc.get("layouts")
    if not isinstance(reg, dict):
        return
    for cid in list(reg):
        if _container_box(doc["nodes"], cid, reg) is None:
            del reg[cid]
    if not reg:
        doc.pop("layouts", None)


def _inside(
    inner: tuple[float, float, float, float], outer: tuple[float, float, float, float]
) -> bool:
    return (
        inner[0] >= outer[0]
        and inner[1] >= outer[1]
        and inner[0] + inner[2] <= outer[0] + outer[2]
        and inner[1] + inner[3] <= outer[1] + outer[3]
    )


def _stamped(stamp: dict[str, Any], card: dict[str, Any]) -> bool:
    """Whether *stamp* is a layout's stamp, which sits on the corner of *card*."""
    lay = stamp.get("layout")
    return isinstance(lay, dict) and lay.get("label") == "stamp" and lay.get("on") == card.get("id")


def _check_layout(
    index: int, before: list[dict[str, Any]], nodes: list[dict[str, Any]], new_ids: set[str]
) -> None:
    """Refuse a container whose expansion overlaps the board or leaves the grid.

    Placement and the arrangements are meant never to produce either; this is the
    guard that a layout bug lands as a refusal rather than a scrambled board.
    """
    new = [n for n in nodes if _drawable(n) and n.get("id") in new_ids]
    others = [n for n in before if _drawable(n)]
    grid = canvas_layout.GRID
    for n in new:
        x, y, _w, _h = _box(n)
        if x % grid or y % grid:
            raise CanvasOpError(
                index, f"layout put {n.get('id')!r} off the grid; nothing was applied"
            )
    for i, a in enumerate(new):
        ba = _box(a)
        for b in [*others, *new[i + 1 :]]:
            bb = _box(b)
            if not canvas_layout._overlap(ba, bb):
                continue
            if (_is_section(a) and _inside(bb, ba)) or (_is_section(b) and _inside(ba, bb)):
                continue
            if _stamped(a, b) or _stamped(b, a):
                continue
            raise CanvasOpError(
                index,
                f"layout put {a.get('id')!r} over {b.get('id')!r}; nothing was applied",
            )


MAX_TEXT = 4000

#: The smallest edge a shape may have: a rule drawn as a divider is this thin.
MIN_SIZE = 8

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

#: Canvas coordinates beyond this are refused as a mistake rather than drawn far off.
_COORD_LIMIT = 1_000_000


class CanvasOpError(ValueError):
    """A step that cannot apply; *index* is its place in the batch."""

    def __init__(self, index: int, message: str) -> None:
        super().__init__(f"step {index}: {message}")
        self.index = index


def parse(content: str | None) -> dict[str, Any]:
    """The canvas document in *content*; an empty artifact is an empty canvas."""
    text = (content or "").strip()
    if not text:
        return {FORMAT_MARK: 1, "nodes": [], "edges": []}
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ValueError(
            "the canvas is not readable JSON, so it cannot be edited by steps"
        ) from exc
    if not isinstance(doc, dict):
        raise ValueError("the canvas is not a JSON Canvas document")
    for key in ("nodes", "edges"):
        if key in doc and not isinstance(doc[key], list):
            raise ValueError(f"the canvas's {key!r} is not a list")
    doc.setdefault("nodes", [])
    doc.setdefault("edges", [])
    return doc


def serialize(doc: dict[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=2)


def _num(v: Any, default: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def _box(n: dict[str, Any]) -> tuple[float, float, float, float]:
    shape = n.get("shape")
    kind: str = (
        shape
        if isinstance(shape, str) and shape in DEFAULT_SIZE
        else ("section" if n.get("type") == "group" else "rect")
    )
    dw, dh = DEFAULT_SIZE[kind]
    return _num(n.get("x")), _num(n.get("y")), _num(n.get("width"), dw), _num(n.get("height"), dh)


def _is_section(n: dict[str, Any]) -> bool:
    return n.get("shape") == "section" or (n.get("type") == "group" and "shape" not in n)


def _centre_in(box: tuple[float, float, float, float], sec: dict[str, Any]) -> bool:
    x, y, w, h = box
    sx, sy, sw, sh = _box(sec)
    cx, cy = x + w / 2, y + h / 2
    return sx <= cx <= sx + sw and sy <= cy <= sy + sh


class _Access:
    """Which shapes agents may change, from the surface's access rules."""

    def __init__(
        self, default: str, rules: list[dict[str, Any]], patterns: frozenset[str] = frozenset()
    ) -> None:
        self.patterns = patterns
        self.deny_all = default == "deny"
        wanted = "allow" if self.deny_all else "deny"
        self.sections = {
            r["anchor"]["section"]
            for r in rules
            if r.get("rule") == wanted
            and isinstance(r.get("anchor"), dict)
            and isinstance(r["anchor"].get("section"), str)
        }

    def _listed(
        self,
        box: tuple[float, float, float, float],
        node_id: str | None,
        nodes: list[dict[str, Any]],
    ) -> bool:
        if node_id is not None and node_id in self.sections:
            return True
        return any(
            isinstance(n, dict)
            and n.get("id") in self.sections
            and _is_section(n)
            and _centre_in(box, n)
            for n in nodes
        )

    def writable(
        self,
        box: tuple[float, float, float, float],
        node_id: str | None,
        nodes: list[dict[str, Any]],
    ) -> bool:
        # A pattern is the person's example: agents read it and copy it, never change it.
        if node_id is not None and node_id in self.patterns:
            return False
        if any(
            isinstance(n, dict) and n.get("id") in self.patterns and _centre_in(box, n)
            for n in nodes
        ):
            return False
        listed = self._listed(box, node_id, nodes)
        return listed if self.deny_all else not listed


def _coord(index: int, step: dict[str, Any], key: str, *, size: bool = False) -> float | None:
    if key not in step:
        return None
    v = step[key]
    if not isinstance(v, (int, float)) or isinstance(v, bool) or abs(v) > _COORD_LIMIT:
        raise CanvasOpError(index, f"{key} must be a number")
    if size and v < MIN_SIZE:
        raise CanvasOpError(index, f"{key} must be at least {MIN_SIZE}")
    return float(v)


def _text(index: int, step: dict[str, Any]) -> str | None:
    if "text" not in step:
        return None
    v = step["text"]
    if not isinstance(v, str) or len(v) > MAX_TEXT:
        raise CanvasOpError(index, f"text must be a string of at most {MAX_TEXT} characters")
    return v


def _color(index: int, step: dict[str, Any]) -> str | None:
    if "color" not in step:
        return None
    v = step["color"]
    if v not in COLORS:
        raise CanvasOpError(index, f"color must be one of {', '.join(sorted(COLORS))}")
    return str(v)


def _ink(kind: str, color: str | None) -> dict[str, str]:
    """A text box's colour is its ink, which the editor reads apart from the swatch.
    Black is left to the theme's own ink, so plain text stays readable in dark mode."""
    if kind != "text" or color is None or color == "black":
        return {}
    return {"ink": color}


def _text_look(index: int, step: dict[str, Any]) -> dict[str, Any]:
    """The ``fontSize`` and ``bold`` fields a step's ``size`` and ``bold`` ask for."""
    out: dict[str, Any] = {}
    if "size" in step:
        size = step["size"]
        if size not in canvas_layout.TEXT_SIZES:
            raise CanvasOpError(index, f"size must be one of {', '.join(canvas_layout.TEXT_SIZES)}")
        out["fontSize"] = canvas_layout.TEXT_SIZES[size]
    if "bold" in step:
        if not isinstance(step["bold"], bool):
            raise CanvasOpError(index, "bold must be true or false")
        out["bold"] = step["bold"]
    return out


def _role(index: int, step: dict[str, Any]) -> dict[str, Any]:
    """*step* with its ``role`` turned into the kind, size and weight it stands for."""
    role = step.get("role")
    if role is None:
        return step
    if role not in canvas_layout.ROLES:
        raise CanvasOpError(index, f"role must be one of {', '.join(canvas_layout.ROLES)}")
    kind, px, bold, color = canvas_layout.ROLES[role]
    w, h = canvas_layout.role_size(role, step.get("text") or "")
    out: dict[str, Any] = {"kind": kind, "w": w, "h": h, "bold": bold, **step}
    if px is not None:
        out.setdefault("size", _size_name(px))
    if color:
        out.setdefault("color", color)
    out.pop("role")
    return out


def _size_name(px: int) -> str:
    return next(k for k, v in canvas_layout.TEXT_SIZES.items() if v == px)


#: The fields each small step reads; any other is refused, so a field the step does
#: not know (``kind`` on ``move``, say) fails loudly instead of being dropped.
STEP_FIELDS: dict[str, frozenset[str]] = {
    "add": frozenset(
        {
            "op",
            "id",
            "kind",
            "x",
            "y",
            "w",
            "h",
            "text",
            "color",
            "place",
            "size",
            "bold",
            "role",
            "on",
            "like",
        }
    ),
    "move": frozenset({"op", "id", "x", "y", "w", "h"}),
    "text": frozenset({"op", "id", "text"}),
    "style": frozenset({"op", "id", "color", "kind", "size", "bold"}),
    "delete": frozenset({"op", "id"}),
    "connect": frozenset({"op", "id", "from", "to", "line", "from_side", "to_side", "aim", "like"}),
    "unlink": frozenset({"op", "id"}),
    "pattern": frozenset({"op", "name", "place", "text", "id", "x", "y"}),
}


def _new_id(index: int, step: dict[str, Any], taken: set[str], prefix: str) -> str:
    want = step.get("id")
    if want is not None:
        if not isinstance(want, str) or not _ID_RE.match(want):
            raise CanvasOpError(index, "id must be 1-40 letters, digits, '-' or '_'")
        if want in taken:
            raise CanvasOpError(index, f"id {want!r} is already used on this canvas")
        return want
    while True:
        made = f"{prefix}{secrets.token_hex(3)}"
        if made not in taken:
            return made


def _round(v: float) -> int | float:
    return int(v) if float(v).is_integer() else round(v, 2)


def apply(
    doc: dict[str, Any],
    steps: list[Any],
    *,
    access_default: str = "allow",
    access_rules: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """*doc* after *steps*, and the ids of the shapes and lines the steps made.

    *doc* itself is left as it was. Raises :class:`CanvasOpError` for the first step
    that cannot apply.
    """
    if not isinstance(steps, list) or not steps:
        raise CanvasOpError(0, "steps must be a non-empty list")
    if len(steps) > MAX_STEPS:
        raise CanvasOpError(
            MAX_STEPS, f"at most {MAX_STEPS} steps in one call; send the rest in another call"
        )
    out = copy.deepcopy(doc)
    nodes: list[dict[str, Any]] = out["nodes"]
    edges: list[dict[str, Any]] = out["edges"]
    access = _Access(
        access_default,
        access_rules or [],
        frozenset(str(s.get("id")) for s in canvas_patterns.sections(nodes)),
    )
    taken: set[str] = {
        o["id"] for o in [*nodes, *edges] if isinstance(o, dict) and isinstance(o.get("id"), str)
    }
    made: list[str] = []

    def node(index: int, step: dict[str, Any]) -> dict[str, Any]:
        nid = step.get("id")
        for n in nodes:
            if isinstance(n, dict) and n.get("id") == nid and n.get("type") in ("text", "group"):
                return n
        raise CanvasOpError(index, f"there is no shape {nid!r} on the canvas")

    def guard(index: int, n: dict[str, Any]) -> None:
        if not access.writable(_box(n), n.get("id"), nodes):
            raise CanvasOpError(
                index, f"shape {n.get('id')!r} is in a protected section; agents may not change it"
            )

    def registry() -> dict[str, Any]:
        reg = out.get("layouts")
        return reg if isinstance(reg, dict) else {}

    def do(index: int, step: dict[str, Any]) -> None:
        op = step.get("op")
        if op == "add":
            step = _role(index, step)
        if op == "add" and "like" in step:
            step = liked(index, step)
        if op == "add" and "on" in step:
            # On a card's lower right corner, as a stamp sits on a sticky.
            tx, ty, tw, th = _box(node(index, {"id": step["on"]}))
            kind = step.get("kind", "sticky")
            w = _coord(index, step, "w", size=True) or DEFAULT_SIZE.get(kind, (200, 200))[0]
            h = _coord(index, step, "h", size=True) or DEFAULT_SIZE.get(kind, (200, 200))[1]
            step = {
                **{k: v for k, v in step.items() if k != "on"},
                "x": tx + tw - w,
                "y": ty + th - h,
            }
        if op == "add" and "place" in step:
            step = {**step, **_placed(index, step)}
        if op == "add":
            # A size the step asks for wins over the look's own.
            if "_look" in step and ("size" in step or "bold" in step):
                step = {
                    **step,
                    "_look": {
                        k: v for k, v in step["_look"].items() if k not in ("fontSize", "bold")
                    },
                }
            kind = step.get("kind", "sticky")
            if kind not in KINDS:
                raise CanvasOpError(index, f"kind must be one of {', '.join(KINDS)}")
            x, y = _coord(index, step, "x"), _coord(index, step, "y")
            if x is None or y is None:
                raise CanvasOpError(index, "add needs x and y")
            dw, dh = DEFAULT_SIZE[kind]
            w = _coord(index, step, "w", size=True) or dw
            h = _coord(index, step, "h", size=True) or dh
            if not access.writable((x, y, w, h), None, nodes):
                raise CanvasOpError(
                    index, "that spot is inside a protected section; agents may not add there"
                )
            nid = _new_id(index, step, taken, "s")
            text = _text(index, step) or ""
            section = kind == "section"
            new = {
                "id": nid,
                "type": "group" if section else "text",
                "x": _round(x),
                "y": _round(y),
                "width": _round(w),
                "height": _round(h),
                **({"label": text} if section else {"text": text}),
                "shape": kind,
                "swatch": _color(index, step) or DEFAULT_COLOR.get(kind, "white"),
                # A shape drawn like another carries that one's ink, or none for the theme's.
                **({} if "_look" in step else _ink(kind, _color(index, step))),
                **(step.get("_look") or {}),
                **(
                    {}
                    if section
                    else {k: v for k, v in _text_look(index, step).items() if v is not False}
                ),
                **({"layout": step["_layout"]} if "_layout" in step else {}),
            }
            if section:
                # Back to front: a section goes under the shapes already there.
                at = next(
                    (i for i, n in enumerate(nodes) if isinstance(n, dict) and not _is_section(n)),
                    len(nodes),
                )
                nodes.insert(at, new)
            else:
                nodes.append(new)
            taken.add(nid)
            made.append(nid)
        elif op == "move":
            n = node(index, step)
            guard(index, n)
            for key, field, size in (
                ("x", "x", False),
                ("y", "y", False),
                ("w", "width", True),
                ("h", "height", True),
            ):
                v = _coord(index, step, key, size=size)
                if v is not None:
                    n[field] = _round(v)
            guard(index, n)
        elif op == "text":
            n = node(index, step)
            guard(index, n)
            new_text = _text(index, step)
            if new_text is None:
                raise CanvasOpError(index, "text needs text")
            n["label" if _is_section(n) else "text"] = new_text
        elif op == "style":
            n = node(index, step)
            guard(index, n)
            color = _color(index, step)
            look = _text_look(index, step)
            kind = step.get("kind")
            if color is None and not look and kind is None:
                raise CanvasOpError(index, "style needs color, kind, size or bold")
            if kind is not None:
                shapes = [k for k in KINDS if k != "section"]
                if kind not in shapes or _is_section(n):
                    raise CanvasOpError(
                        index,
                        f"style changes a card's kind to one of {', '.join(shapes)}; "
                        "a section stays a section",
                    )
                n["shape"] = kind
            if look and _is_section(n):
                raise CanvasOpError(index, "a section's title has one size")
            for key, v in look.items():
                if v is False:
                    n.pop(key, None)
                else:
                    n[key] = v
            if color is not None:
                n["swatch"] = color
                # A written colour or custom hex would win over the swatch when read.
                n.pop("color", None)
                n.pop("hex", None)
                n.pop("ink", None)
                n.pop("inkHex", None)
                n.update(_ink(str(n.get("shape")), color))
        elif op == "delete":
            n = node(index, step)
            guard(index, n)
            nodes.remove(n)
            gone = n.get("id")
            edges[:] = [
                e
                for e in edges
                if not (isinstance(e, dict) and gone in (e.get("fromNode"), e.get("toNode")))
            ]
        elif op == "connect":
            a = node(index, {"id": step.get("from")})
            b = node(index, {"id": step.get("to")})
            if a is b:
                raise CanvasOpError(index, "a line needs two different shapes")
            line = step.get("line")
            if line is not None and line not in LINES:
                raise CanvasOpError(index, f"line must be one of {', '.join(sorted(LINES))}")
            sides = {}
            for key, field in (("from_side", "fromSide"), ("to_side", "toSide")):
                side = step.get(key)
                if side is not None:
                    if side not in SIDES:
                        raise CanvasOpError(index, f"{key} must be one of {', '.join(SIDES)}")
                    sides[field] = side
            aim = step.get("aim")
            if aim is not None and aim != "center":
                raise CanvasOpError(index, "aim must be 'center'")
            eid = _new_id(index, step, taken, "c")
            edges.append(
                {
                    "id": eid,
                    "fromNode": a["id"],
                    **({"fromSide": sides["fromSide"]} if "fromSide" in sides else {}),
                    "fromEnd": "none",
                    "toNode": b["id"],
                    **({"toSide": sides["toSide"]} if "toSide" in sides else {}),
                    **({"aim": "center"} if aim else {}),
                    "toEnd": "arrow",
                    **({"line": line} if line else {}),
                    **({"layout": step["_layout"]} if "_layout" in step else {}),
                }
            )
            like = step.get("like", step.get("_like"))
            if like is not None:
                ref = next((e for e in edges if isinstance(e, dict) and e.get("id") == like), None)
                if ref is None:
                    raise CanvasOpError(index, f"like names {like!r}, which is not a line")
                for key in LINE_LOOK:
                    if key in ref and not (key == "line" and "line" in step):
                        edges[-1][key] = copy.deepcopy(ref[key])
            taken.add(eid)
            made.append(eid)
        elif op == "unlink":
            line_id = step.get("id")
            found = next((e for e in edges if isinstance(e, dict) and e.get("id") == line_id), None)
            if found is None:
                raise CanvasOpError(index, f"there is no line {line_id!r} on the canvas")
            edges.remove(found)
        elif op == "pattern":
            place_pattern(index, step)
        else:
            raise CanvasOpError(
                index,
                "op must be one of container, pattern, add, move, text, style, delete, "
                "connect, unlink",
            )

    def liked(index: int, step: dict[str, Any]) -> dict[str, Any]:
        """An ``add`` step drawn like a shape on the board: that shape's kind, size and
        look, under whatever the step sets itself."""
        ref = node(index, {"id": step["like"]})
        kind = ref.get("shape")
        if kind not in KINDS or _is_section(ref):
            raise CanvasOpError(index, "like names a card, not a section")
        look = {k: ref[k] for k in canvas_layout.LOOK_FIELDS if k in ref}
        if kind == "text" and "color" in step:
            look = {**look, **_ink(str(kind), _color(index, step))}
            look.pop("inkHex", None)
        out = {
            "kind": kind,
            "w": _num(ref.get("width"), 200),
            "h": _num(ref.get("height"), 120),
            **({"color": ref["swatch"]} if isinstance(ref.get("swatch"), str) else {}),
            **{k: v for k, v in step.items() if k != "like"},
            "_look": look,
        }
        return out

    def place_pattern(index: int, step: dict[str, Any]) -> None:
        """A copy of a pattern's shapes and lines, placed clear of the board, with new text."""
        name = step.get("name")
        sec = canvas_patterns.find(out, name) if isinstance(name, str) else None
        if sec is None:
            raise CanvasOpError(index, f"there is no pattern {name!r} on this board")
        shapes = canvas_patterns.contents(out, sec)
        if not shapes:
            raise CanvasOpError(index, f"pattern {name!r} is empty")
        texts = step.get("text", {})
        if not isinstance(texts, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and len(v) <= MAX_TEXT
            for k, v in texts.items()
        ):
            raise CanvasOpError(index, "text maps a shape id in the pattern to its new text")
        unknown = sorted(set(texts) - {str(n.get("id")) for n in shapes})
        if unknown:
            raise CanvasOpError(
                index, f"pattern {name!r} has no shape {', '.join(map(repr, unknown))}"
            )
        prefix = step.get("id", name)
        if not isinstance(prefix, str) or not _ID_RE.match(prefix) or len(prefix) > 30:
            raise CanvasOpError(index, "id is a prefix of 1-30 letters, digits, '-' or '_'")
        boxes = [_box(n) for n in shapes]
        x0 = min(b[0] for b in boxes)
        y0 = min(b[1] for b in boxes)
        w = max(b[0] + b[2] for b in boxes) - x0
        h = max(b[1] + b[3] for b in boxes) - y0
        at_x, at_y = _coord(index, step, "x"), _coord(index, step, "y")
        if (at_x is None) != (at_y is None):
            raise CanvasOpError(index, "a pattern takes both x and y, or place")
        if at_x is not None and at_y is not None:
            if "place" in step:
                raise CanvasOpError(index, "a pattern takes x and y, or place, not both")
            px, py = at_x, at_y
        else:
            try:
                side, anchor = canvas_layout.parse_place(step.get("place"))
                box = _anchor_box(nodes, anchor, registry()) if anchor else None
                if anchor and box is None:
                    raise canvas_layout.LayoutError(
                        f"place names {anchor!r}, which is not on the canvas"
                    )
                px, py = canvas_layout.find_place(_occupied(nodes), w, h, side, box)
            except canvas_layout.LayoutError as exc:
                raise CanvasOpError(index, str(exc)) from exc
        renamed: dict[str, str] = {}
        k = 0
        for n in shapes:
            k += 1
            made_id = f"{prefix}-{k}"
            while made_id in taken:
                k += 1
                made_id = f"{prefix}-{k}"
            renamed[str(n.get("id"))] = made_id
            taken.add(made_id)
        for n in shapes:
            new = copy.deepcopy(n)
            new.pop("layout", None)
            new.pop("pattern", None)
            new.pop("locked", None)
            old = str(n.get("id"))
            new["id"] = renamed[old]
            new["x"] = _round(px + _num(n.get("x")) - x0)
            new["y"] = _round(py + _num(n.get("y")) - y0)
            if old in texts:
                new["label" if _is_section(new) else "text"] = texts[old]
            if not access.writable(_box(new), None, nodes):
                raise CanvasOpError(
                    index, "that spot is inside a protected section; agents may not add there"
                )
            if _is_section(new):
                at = next(
                    (i for i, m in enumerate(nodes) if isinstance(m, dict) and not _is_section(m)),
                    len(nodes),
                )
                nodes.insert(at, new)
            else:
                nodes.append(new)
            made.append(new["id"])
        for e in list(edges):
            if not isinstance(e, dict):
                continue
            a, b = e.get("fromNode"), e.get("toNode")
            if a in renamed and b in renamed:
                line = copy.deepcopy(e)
                line.pop("layout", None)
                line["fromNode"], line["toNode"] = renamed[str(a)], renamed[str(b)]
                line["id"] = _new_id(index, {}, taken, "c")
                taken.add(line["id"])
                edges.append(line)
                made.append(line["id"])

    def _placed(index: int, step: dict[str, Any]) -> dict[str, Any]:
        kind = step.get("kind", "sticky")
        w = _coord(index, step, "w", size=True) or DEFAULT_SIZE.get(kind, (200, 200))[0]
        h = _coord(index, step, "h", size=True) or DEFAULT_SIZE.get(kind, (200, 200))[1]
        try:
            side, anchor = canvas_layout.parse_place(step.get("place"))
            box = _anchor_box(nodes, anchor, registry()) if anchor else None
            if anchor and box is None:
                raise canvas_layout.LayoutError(
                    f"place names {anchor!r}, which is not on the canvas"
                )
            x, y = canvas_layout.find_place(_occupied(nodes), w, h, side, box)
        except canvas_layout.LayoutError as exc:
            raise CanvasOpError(index, str(exc)) from exc
        return {"x": x, "y": y}

    def container(index: int, step: dict[str, Any]) -> None:
        before = [n for n in nodes if isinstance(n, dict)]
        try:
            side, anchor = canvas_layout.parse_place(step.get("place"))
            box = _anchor_box(nodes, anchor, registry()) if anchor else None
            if anchor and box is None:
                raise canvas_layout.LayoutError(
                    f"place names {anchor!r}, which is not on the canvas"
                )
            cid = step.get("id")
            if isinstance(cid, str) and (
                cid in taken
                or cid in registry()
                or _container_box(nodes, cid, registry()) is not None
            ):
                raise canvas_layout.LayoutError(
                    f"container {cid!r} is already on the canvas; adding to an existing container "
                    "is not supported yet, so give the new content its own id"
                )
            looks = {
                str(n["id"]): n for n in nodes if _drawable(n) and isinstance(n.get("id"), str)
            }
            cid, laid = canvas_layout.build(
                step, set(taken) | set(registry()), COLORS, KINDS, looks
            )
            x0, y0 = canvas_layout.find_place(_occupied(nodes), laid.w, laid.h, side, box)
        except canvas_layout.LayoutError as exc:
            raise CanvasOpError(index, str(exc)) from exc
        for it in laid.items:
            do(
                index,
                {
                    "op": "add",
                    "id": it.id,
                    "kind": it.kind,
                    "x": x0 + it.x,
                    "y": y0 + it.y,
                    "w": it.w,
                    "h": it.h,
                    "text": it.text,
                    "color": it.color,
                    **(
                        {
                            "size": next(
                                k for k, v in canvas_layout.TEXT_SIZES.items() if v == it.size
                            ),
                            "bold": it.bold,
                        }
                        if it.size
                        else {}
                    ),
                    **({"_look": it.look} if it.look else {}),
                    "_layout": it.layout,
                },
            )
        placed = {it.id: (x0 + it.x, y0 + it.y, it.w, it.h) for it in laid.items}
        for a, b, lay, line in laid.edges:
            lay = dict(lay)
            like_line = lay.pop("like", None)
            sides = lay.pop("sides", None)
            do(
                index,
                {
                    "op": "connect",
                    "from": a,
                    "to": b,
                    "_layout": lay,
                    **({"_like": like_line} if like_line else {}),
                    **(
                        {"line": "straight", "aim": "center"}
                        if line == "spoke"
                        else {
                            **({"line": line} if line else {}),
                            **(
                                {"from_side": sides[0], "to_side": sides[1]}
                                if sides
                                else _facing(placed.get(a), placed.get(b))
                            ),
                        }
                    ),
                },
            )
        if laid.registry:
            reg = out.get("layouts")
            if not isinstance(reg, dict):
                reg = out["layouts"] = {}
            reg.update(copy.deepcopy(laid.registry))
        _check_layout(index, before, nodes, {it.id for it in laid.items})

    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise CanvasOpError(index, "each step must be an object")
        # Layout fields are the gateway's own; a step from outside never sets them.
        step = {k: v for k, v in step.items() if not k.startswith("_")}
        if step.get("op") == "container":
            container(index, step)
        else:
            known = STEP_FIELDS.get(str(step.get("op")))
            unknown = sorted(set(step) - known) if known is not None else []
            if known is not None and unknown:
                raise CanvasOpError(
                    index,
                    f"{step['op']} does not take {', '.join(unknown)}; "
                    f"it takes {', '.join(sorted(known - {'op'}))}",
                )
            do(index, step)
        if len(nodes) - len(doc["nodes"]) > MAX_NEW_SHAPES:
            raise CanvasOpError(index, f"one call may add at most {MAX_NEW_SHAPES} shapes")
    _prune_layouts(out)
    return out, made
