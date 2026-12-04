"""A Mermaid ``eventmodeling`` diagram drawn as the board's pieces.

Three lanes stack as rows, named in the left margin and split by faint lines: what
people see and automations (``ui``, ``pcr``), commands and read models (``cmd``,
``rmo``), and events (``evt``). Each time frame (``tf``) is a node in its lane's
row, in its own column right of the one before, so the model reads left to right.
A line leaves each frame on its right and turns once into the next. A read model
that names the frames it reads (``rmo CartView ->> 03``) is fed by those instead.

Read: ``tf <number> <kind> <name> [->> <number> ...]`` lines. Ignored: ``%%``
comments and anything else Mermaid allows on these diagrams (data blocks).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from kiro_crew.surfaces import canvas_diagram
from kiro_crew.surfaces.canvas_figures import Drawing, fit, text_step

MAX_FRAMES = 60
LANES = (
    ("UI and automation", ("ui", "pcr", "aut")),
    ("Commands and read models", ("cmd", "rmo")),
    ("Events", ("evt",)),
)
#: A frame's node type by its kind, for the board's tints.
TYPES = {
    "ui": "client",
    "pcr": "worker",
    "aut": "worker",
    "cmd": "api",
    "rmo": "database",
    "evt": "cache",
}
ROW_GAP = 48.0
COLUMN_GAP = 24.0
MARGIN = 32.0
LABEL_PX = 11

_TF = re.compile(r"^tf\s+(\d+)\s+(\w+)\s+(\S+)(?:\s*->>\s*(.+))?$")


@dataclass
class Frame:
    number: str
    kind: str
    name: str
    reads: list[str] = field(default_factory=list)


def parse(source: str) -> list[Frame]:
    frames: list[Frame] = []
    seen = False
    for k, raw in enumerate(source.split("\n"), 1):
        s = raw.split("%%", 1)[0].strip()
        if not s:
            continue
        if not seen:
            if s.split()[0] != "eventmodeling":
                raise ValueError("an event model starts with 'eventmodeling'")
            seen = True
            continue
        if not s.startswith("tf "):
            continue
        m = _TF.match(s)
        if m is None:
            raise ValueError(f"line {k}: a time frame is 'tf <number> <kind> <name>'")
        kind = m.group(2).lower()
        if kind not in TYPES:
            raise ValueError(f"line {k}: kind is one of {', '.join(TYPES)}")
        reads = re.findall(r"\d+", m.group(4) or "")
        frames.append(Frame(m.group(1), kind, m.group(3), reads))
        if len(frames) > MAX_FRAMES:
            raise ValueError(f"an event model has at most {MAX_FRAMES} time frames")
    if not seen:
        raise ValueError("an event model starts with 'eventmodeling'")
    if not frames:
        raise ValueError("the event model has no time frames")
    return frames


def _line(src: str, dst: str, rows: dict[str, int], sid: Callable[[str], str]) -> dict:
    """A line that leaves *src* on its right and enters *dst* from the side facing
    it, so the eye only ever moves right along the model."""
    below = rows[dst] > rows[src]
    same = rows[dst] == rows[src]
    return {
        "op": "connect",
        "from": sid(f"tf{src}"),
        "to": sid(f"tf{dst}"),
        "line": "straight" if same else "elbow",
        "from_side": "right",
        "to_side": "left" if same else ("top" if below else "bottom"),
    }


def draw(source: str, sid: Callable[[str], str]) -> Drawing:
    frames = parse(source)
    lane_of = {kind: i for i, (_n, kinds) in enumerate(LANES) for kind in kinds}
    sizes = {f.number: canvas_diagram.node(TYPES[f.kind], f.name) for f in frames}
    widest = max(float(s["w"]) for s in sizes.values())
    tallest = max(float(s["h"]) for s in sizes.values())
    used = sorted({lane_of[f.kind] for f in frames})
    row_of = {li: r for r, li in enumerate(used)}
    row_y = {r: r * (tallest + ROW_GAP) for r in range(len(used))}
    labels = [
        text_step(sid(f"lane{li}"), LANES[li][0], 0.0, 0.0, LABEL_PX, bold=True) for li in used
    ]
    left = max(float(t["w"]) for t in labels) + MARGIN
    for t, li in zip(labels, used):
        t["y"] = row_y[row_of[li]] + (tallest - float(t["h"])) / 2
    # One time frame per column, left to right, in its lane's row.
    rows = {f.number: row_of[lane_of[f.kind]] for f in frames}
    steps: list[dict[str, Any]] = []
    for i, f in enumerate(frames):
        h = float(sizes[f.number]["h"])
        steps.append(
            {
                "op": "add",
                "id": sid(f"tf{f.number}"),
                "type": TYPES[f.kind],
                "text": f.name,
                "x": left + i * (widest + COLUMN_GAP),
                "y": row_y[rows[f.number]] + (tallest - h) / 2,
                "w": widest,
                "h": h,
            }
        )
    right = left + len(frames) * (widest + COLUMN_GAP) - COLUMN_GAP
    # Faint dividers between the lanes stand in for lane frames.
    dividers = [
        {
            "op": "connect",
            "from_point": {"x": 0.0, "y": row_y[r] - ROW_GAP / 2},
            "to_point": {"x": right, "y": row_y[r] - ROW_GAP / 2},
            "arrows": "none",
            "faint": True,
        }
        for r in range(1, len(used))
    ]
    numbers = {f.number for f in frames}
    lines: list[dict[str, Any]] = []
    for k, f in enumerate(frames):
        if f.kind == "rmo" and f.reads:
            sources = [r for r in f.reads if r in numbers and r != f.number]
        else:
            sources = [frames[k - 1].number] if k else []
        lines += [_line(src, f.number, rows, sid) for src in sources]
    return fit([*dividers, *labels, *steps, *lines])
