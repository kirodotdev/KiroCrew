"""A Mermaid ``gantt`` chart drawn as the board's pieces.

Each section is a light lane frame; each task a tinted bar in its lane, as long as
it lasts on a shared time axis, its name on the bar or beside it when the bar is
short. A milestone is a small diamond. Light free lines mark the axis's dates, with
a caption under each.

Read: ``dateFormat YYYY-MM-DD`` (the only date format), ``section``, and tasks
``Name :[tags,] [id,] [start,] end`` where the tags are ``done``, ``active``,
``crit`` and ``milestone``, a start is a date or ``after id [id...]`` (it follows
the task before when left out), and an end is a date or a length (``3d``, ``2w``,
``12h``). Ignored: ``title``, ``axisFormat``, ``excludes``, ``todayMarker``,
``tickInterval``, ``weekday`` and ``%%`` comments.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable

from kiro_crew.surfaces import canvas_metrics as M
from kiro_crew.surfaces.canvas_figures import Drawing, fit, text_step, vline

MAX_TASKS = 60
BAR_H = 36.0
BAR_GAP = 8.0
LANE_BAND = 32.0
LANE_PAD = 12.0
LANE_GAP = 8.0
AXIS_H = 28.0
BAR_PX = 11
TARGET_W = 960.0

#: A task's tint by its tag, from the board's colours.
TINTS = {"done": "smoke", "active": "sky", "crit": "rose", "": "mint"}

_LENGTH = re.compile(r"^(\d+(?:\.\d+)?)\s*([dwh])$")
_IGNORED = (
    "title",
    "axisformat",
    "excludes",
    "todaymarker",
    "tickinterval",
    "weekday",
    "includes",
    "acctitle",
    "accdescr",
    "inclusiveenddates",
    "topaxis",
)


@dataclass
class Task:
    name: str
    section: str
    start: date
    end: date
    tag: str = ""
    milestone: bool = False
    id: str = ""


@dataclass
class Gantt:
    sections: list[str] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)


def _date(s: str, line_no: int) -> date:
    try:
        return date.fromisoformat(s.strip())
    except ValueError:
        raise ValueError(f"line {line_no}: {s.strip()!r} is not a YYYY-MM-DD date") from None


def _length(s: str) -> timedelta | None:
    m = _LENGTH.match(s.strip())
    if m is None:
        return None
    n, unit = float(m.group(1)), m.group(2)
    return timedelta(days=n * (7 if unit == "w" else 1 / 24 if unit == "h" else 1))


def parse(source: str) -> Gantt:
    g = Gantt()
    by_id: dict[str, Task] = {}
    section = ""
    seen = False
    for k, raw in enumerate(source.split("\n"), 1):
        s = raw.split("%%", 1)[0].strip()
        if not s:
            continue
        if not seen:
            if s.split()[0] != "gantt":
                raise ValueError("a gantt chart starts with 'gantt'")
            seen = True
            continue
        word = s.split()[0]
        if word == "dateFormat":
            fmt = s[len(word) :].strip()
            if fmt != "YYYY-MM-DD":
                raise ValueError(f"line {k}: only 'dateFormat YYYY-MM-DD' is read")
            continue
        if word.lower() in _IGNORED:
            continue
        if word == "section":
            section = s[len(word) :].strip() or "Tasks"
            g.sections.append(section)
            continue
        if ":" not in s:
            raise ValueError(f"line {k}: a task is 'Name :start, end'")
        name, meta = s.split(":", 1)
        items = [i.strip() for i in meta.split(",") if i.strip()]
        tag, milestone = "", False
        while items and items[0] in ("done", "active", "crit", "milestone"):
            t = items.pop(0)
            if t == "milestone":
                milestone = True
            elif not tag or t == "crit":
                tag = t
        tid = ""
        if len(items) == 3:
            tid = items.pop(0)
        elif len(items) == 2 and not (
            items[0].startswith("after") or re.match(r"^\d{4}-", items[0])
        ):
            tid = items.pop(0)
            items.insert(0, "")
        if not items:
            raise ValueError(f"line {k}: task {name.strip()!r} needs a length or an end")
        start_s, end_s = (items[0], items[1]) if len(items) == 2 else ("", items[0])
        if start_s.startswith("after"):
            refs = start_s.split()[1:]
            missing = [r for r in refs if r not in by_id]
            if not refs or missing:
                raise ValueError(f"line {k}: 'after' names no task before it ({' '.join(missing)})")
            start = max(by_id[r].end for r in refs)
        elif start_s:
            start = _date(start_s, k)
        elif g.tasks:
            start = g.tasks[-1].end
        else:
            raise ValueError(f"line {k}: the first task needs a start date")
        length = _length(end_s)
        end = start + length if length is not None else _date(end_s, k)
        if end < start:
            raise ValueError(f"line {k}: task {name.strip()!r} ends before it starts")
        if not g.sections:
            g.sections.append("Tasks")
            section = "Tasks"
        task = Task(name.strip(), section, start, end, tag, milestone or end == start, tid)
        g.tasks.append(task)
        if tid:
            by_id[tid] = task
        if len(g.tasks) > MAX_TASKS:
            raise ValueError(f"a gantt chart has at most {MAX_TASKS} tasks")
    if not seen:
        raise ValueError("a gantt chart starts with 'gantt'")
    if not g.tasks:
        raise ValueError("the gantt chart has no tasks")
    return g


def _ticks(first: date, last: date) -> list[date]:
    """Dates for the axis: about six to ten of them, on a day, week or month step."""
    days = max(1, (last - first).days)
    step = next((s for s in (1, 2, 7, 14, 30, 61, 91) if days / s <= 10), 182)
    out = []
    d = first
    while d <= last:
        out.append(d)
        d = d + timedelta(days=step)
    return out


def draw(source: str, sid: Callable[[str], str]) -> Drawing:
    g = parse(source)
    first = min(t.start for t in g.tasks)
    last = max(t.end for t in g.tasks)
    days = max(1.0, (last - first).total_seconds() / 86400)
    day_w = min(60.0, max(8.0, TARGET_W / days))
    left = LANE_PAD

    def x_of(d: date) -> float:
        return left + (d - first).total_seconds() / 86400 * day_w

    chart_w = x_of(last) + LANE_PAD + 120
    steps: list[dict[str, Any]] = []
    lanes: list[dict[str, Any]] = []
    y = 0.0
    for si, name in enumerate(g.sections):
        tasks = [t for t in g.tasks if t.section == name]
        if not tasks:
            continue
        top = y
        y += LANE_BAND
        for ti, t in enumerate(tasks):
            x0 = x_of(t.start)
            if t.milestone:
                steps.append(
                    {
                        "op": "add",
                        "id": sid(f"m{si}-{ti}"),
                        "kind": "diamond",
                        "color": "rose",
                        "x": x0 - 9,
                        "y": y + BAR_H / 2 - 9,
                        "w": 18.0,
                        "h": 18.0,
                    }
                )
                steps.append(text_step(sid(f"t{si}-{ti}"), t.name, x0 + 14, y + 2, BAR_PX))
            else:
                w = max(day_w / 4, x_of(t.end) - x0)
                fits = M.text_width(t.name, BAR_PX) + 16 <= w
                steps.append(
                    {
                        "op": "add",
                        "id": sid(f"b{si}-{ti}"),
                        "kind": "rect",
                        "color": TINTS.get(t.tag, "mint"),
                        "x": x0,
                        "y": y,
                        "w": w,
                        "h": BAR_H,
                        **({"text": t.name, "_px": BAR_PX} if fits else {}),
                    }
                )
                if not fits:
                    steps.append(text_step(sid(f"t{si}-{ti}"), t.name, x0 + w + 6, y + 2, BAR_PX))
            y += BAR_H + BAR_GAP
        y += LANE_PAD - BAR_GAP
        lanes.append(
            {
                "op": "add",
                "kind": "section",
                "id": sid(f"lane{si}"),
                "x": 0.0,
                "y": top,
                "w": chart_w,
                "h": y - top,
                "text": name,
                "color": "white",
                "_heading": {"titleInside": True, "smallTitle": True},
            }
        )
        y += LANE_GAP
    bottom = y - LANE_GAP
    shapes = [s for s in steps if s.get("op") == "add"]
    grid: list[dict[str, Any]] = []
    for k, d in enumerate(_ticks(first, last)):
        x = x_of(d)
        # Gridlines start below each lane's title and stop at every bar they meet.
        grid += vline(x, LANE_BAND, bottom + 6, shapes, faint=True)
        steps.append(text_step(sid(f"d{k}"), d.isoformat(), x - 30, bottom + 8, 10))
    return fit([*lanes, *grid, *steps])
