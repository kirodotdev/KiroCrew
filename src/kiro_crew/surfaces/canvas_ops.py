"""Small edits to a canvas surface's target, applied as a list of steps.

The agent's ``canvas_apply`` tool sends a list of steps instead of rewriting the
whole canvas, so a write carries only what changes and the agent has far less to
generate before anything lands on the board.

A canvas is stored as a JSON Canvas document, ``{"kirocanvas": 1, "nodes": [...],
"edges": [...]}`` (see ``website/src/components/canvas/jsonCanvas.ts``). Every step
edits that document in place and keeps every node, edge and field it does not
touch, including ones this module has no word for.

Steps, each a JSON object with an ``op``:

* ``add``     ``{kind, x, y, w?, h?, text?, color?, id?}`` a new shape
* ``move``    ``{id, x?, y?, w?, h?}``                    place or size
* ``text``    ``{id, text}``                               a shape's text, a section's title
* ``style``   ``{id, color}``                              a shape's colour
* ``delete``  ``{id}``                                     a shape and its lines
* ``connect`` ``{from, to, id?, line?}``                   a line between two shapes
* ``unlink``  ``{id}``                                     a line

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

#: The most steps one call applies; a bigger change goes in several calls.
MAX_STEPS = 60

MAX_TEXT = 4000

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

    def __init__(self, default: str, rules: list[dict[str, Any]]) -> None:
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
        listed = self._listed(box, node_id, nodes)
        return listed if self.deny_all else not listed


def _coord(index: int, step: dict[str, Any], key: str, *, size: bool = False) -> float | None:
    if key not in step:
        return None
    v = step[key]
    if not isinstance(v, (int, float)) or isinstance(v, bool) or abs(v) > _COORD_LIMIT:
        raise CanvasOpError(index, f"{key} must be a number")
    if size and v < 24:
        raise CanvasOpError(index, f"{key} must be at least 24")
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
    access = _Access(access_default, access_rules or [])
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

    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise CanvasOpError(index, "each step must be an object")
        op = step.get("op")
        if op == "add":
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
            if color is None:
                raise CanvasOpError(index, "style needs color")
            n["swatch"] = color
            # A written colour or custom hex would win over the swatch when read.
            n.pop("color", None)
            n.pop("hex", None)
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
            eid = _new_id(index, step, taken, "c")
            edges.append(
                {
                    "id": eid,
                    "fromNode": a["id"],
                    "fromEnd": "none",
                    "toNode": b["id"],
                    "toEnd": "arrow",
                    **({"line": line} if line else {}),
                }
            )
            taken.add(eid)
            made.append(eid)
        elif op == "unlink":
            line_id = step.get("id")
            found = next((e for e in edges if isinstance(e, dict) and e.get("id") == line_id), None)
            if found is None:
                raise CanvasOpError(index, f"there is no line {line_id!r} on the canvas")
            edges.remove(found)
        else:
            raise CanvasOpError(
                index, "op must be one of add, move, text, style, delete, connect, unlink"
            )
    return out, made
