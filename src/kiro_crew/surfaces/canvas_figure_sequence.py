"""A Mermaid ``sequenceDiagram`` drawn as the board's pieces.

Participants sit in columns, a node at the top of each with a free line (its
lifeline) down from it. Each message is a labelled free line across, one row per
message, dashed for a reply. An activation is a thin box on the lifeline, a note a
note node beside or over the lifelines, and a ``loop``/``alt``/``opt``/``par``
block a light frame round its rows, with a dashed line at each ``else``/``and``.

Read: ``participant`` and ``actor`` (``as`` names them), messages (``->>``,
``-->>``, ``->``, ``-->``, ``-x``, ``--x``, ``-)``, ``--)``, ``<<->>``) with ``+``
and ``-`` activations, ``activate``/``deactivate``, ``Note left of|right of|over``,
blocks (``loop``, ``alt``/``else``, ``opt``, ``par``/``and``, ``critical``/
``option``, ``break``, ``rect``) and ``autonumber``. Ignored: ``title``, ``box``,
``create``/``destroy`` words and ``%%`` comments.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from kiro_crew.surfaces import canvas_diagram
from kiro_crew.surfaces.canvas_figures import Drawing, fit, text_step, vline

MAX_PARTICIPANTS = 12
MAX_ROWS = 80
ROW = 44
HEAD_GAP = 32
LABEL_PX = 11

_MSG = re.compile(
    r"^(?P<a>[^\s<>+:-][^<>:]*?)\s*(?P<arrow><<-->>|<<->>|-->>|->>|--x|-x|--\)|-\)|-->|->)"
    r"\s*(?P<act>[+-]?)\s*(?P<b>[^:+-][^:]*?)\s*(?::\s*(?P<text>.*))?$"
)
_NOTE = re.compile(
    r"^note\s+(?P<pos>left of|right of|over)\s+(?P<who>[^:]+?)\s*:\s*(?P<text>.*)$", re.I
)
_BLOCKS = ("loop", "alt", "opt", "par", "critical", "break", "rect")
_SEPARATORS = ("else", "and", "option")


@dataclass
class Participant:
    id: str
    label: str
    actor: bool = False


@dataclass
class Event:
    kind: str
    a: str = ""
    b: str = ""
    text: str = ""
    dashed: bool = False
    arrows: str = "end"
    act: str = ""


@dataclass
class Sequence:
    participants: dict[str, Participant] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    numbered: bool = False


def _label(raw: str) -> str:
    return re.sub(r"<br\s*/?>", "\n", raw.strip(), flags=re.I)


def parse(source: str) -> Sequence:
    seq = Sequence()
    stack: list[str] = []
    seen_header = False

    def who(name: str, line_no: int) -> str:
        name = name.strip()
        if not name:
            raise ValueError(f"line {line_no}: a message needs two participants")
        if name not in seq.participants:
            if len(seq.participants) >= MAX_PARTICIPANTS:
                raise ValueError(f"a sequence has at most {MAX_PARTICIPANTS} participants")
            seq.participants[name] = Participant(name, name)
        return name

    for k, raw in enumerate(source.split("\n"), 1):
        s = raw.split("%%", 1)[0].strip()
        if not s:
            continue
        if not seen_header:
            if s.split()[0] != "sequenceDiagram":
                raise ValueError("a sequence diagram starts with 'sequenceDiagram'")
            seen_header = True
            continue
        word = s.split()[0].lower()
        if word in ("create", "destroy"):
            s = s.split(None, 1)[1] if len(s.split(None, 1)) > 1 else ""
            word = s.split()[0].lower() if s else ""
            if word not in ("participant", "actor"):
                continue
        if word in ("title", "accTitle".lower(), "acctitle", "accdescr"):
            continue
        if word == "autonumber":
            seq.numbered = True
            continue
        if word in ("participant", "actor"):
            rest = s.split(None, 1)[1] if len(s.split(None, 1)) > 1 else ""
            m = re.match(r"^(\S+)(?:\s+as\s+(.+))?$", rest)
            if m is None:
                raise ValueError(f"line {k}: {word} needs a name")
            pid = m.group(1)
            who(pid, k)
            seq.participants[pid].label = _label(m.group(2) or pid)
            seq.participants[pid].actor = word == "actor"
            continue
        if word == "box":
            stack.append("box")
            continue
        if word in ("activate", "deactivate"):
            seq.events.append(Event(word, a=who(s.split(None, 1)[1], k)))
            continue
        nm = _NOTE.match(s)
        if nm is not None:
            ids = [who(w, k) for w in nm.group("who").split(",")]
            seq.events.append(
                Event(
                    "note", ids[0], ids[-1], _label(nm.group("text")), act=nm.group("pos").lower()
                )
            )
            continue
        if word in _BLOCKS:
            stack.append(word)
            seq.events.append(Event("block", text=_label(f"{word} {s[len(word):].strip()}")))
            continue
        if word in _SEPARATORS:
            seq.events.append(Event("split", text=_label(f"{word} {s[len(word):].strip()}")))
            continue
        if word == "end":
            if not stack:
                raise ValueError(f"line {k}: 'end' with nothing open")
            if stack.pop() != "box":
                seq.events.append(Event("end"))
            continue
        mm = _MSG.match(s)
        if mm is None:
            raise ValueError(f"line {k}: cannot read {s[:40]!r}")
        arrow = mm.group("arrow")
        a, b = who(mm.group("a"), k), who(mm.group("b"), k)
        seq.events.append(
            Event(
                "msg",
                a,
                b,
                _label(mm.group("text") or ""),
                dashed=arrow.startswith("--") or arrow == "<<-->>",
                arrows=(
                    "both"
                    if arrow.startswith("<<")
                    else "none" if arrow in ("->", "-->") else "end"
                ),
                act=mm.group("act"),
            )
        )
    if not seen_header:
        raise ValueError("a sequence diagram starts with 'sequenceDiagram'")
    if not seq.participants:
        raise ValueError("the sequence has no participants")
    if sum(1 for e in seq.events if e.kind in ("msg", "note")) > MAX_ROWS:
        raise ValueError(f"a sequence has at most {MAX_ROWS} messages and notes")
    return seq


def draw(source: str, sid: Callable[[str], str]) -> Drawing:
    seq = parse(source)
    parts = list(seq.participants.values())
    heads = {p.id: canvas_diagram.node("user" if p.actor else "service", p.label) for p in parts}
    head_w = max(float(h["w"]) for h in heads.values())
    head_h = max(float(h["h"]) for h in heads.values())
    index = {p.id: i for i, p in enumerate(parts)}
    # Columns far enough apart for the longest message between two neighbours.
    col = head_w + 48
    for e in seq.events:
        if e.kind == "msg" and e.text and abs(index[e.a] - index[e.b]) >= 1:
            span = abs(index[e.a] - index[e.b])
            need = (len(e.text.split("\n")[0]) * LABEL_PX * 0.6 + 12 + 48) / span
            col = max(col, need)
    col = min(col, 480.0)
    left = head_w / 2 + 24
    xs = {p.id: left + i * col for i, p in enumerate(parts)}
    steps: list[dict[str, Any]] = []
    for p in parts:
        h = heads[p.id]
        steps.append(
            {
                "op": "add",
                "id": sid(f"p-{p.id}"),
                "type": "user" if p.actor else "service",
                "text": p.label,
                "x": xs[p.id] - float(h["w"]) / 2,
                "y": 0.0,
                "w": float(h["w"]),
                "h": float(h["h"]),
            }
        )
    y = head_h + HEAD_GAP
    open_acts: dict[str, list[float]] = {}
    blocks: list[tuple[float, str]] = []
    splits: list[tuple[float, str]] = []
    frames: list[dict[str, Any]] = []
    later: list[dict[str, Any]] = []
    number = 0
    lo_x, hi_x = xs[parts[0].id] - head_w / 2, xs[parts[-1].id] + head_w / 2
    k = 0

    def act(pid: str, on: bool, at: float) -> None:
        stack = open_acts.setdefault(pid, [])
        if on:
            stack.append(at)
        elif stack:
            start = stack.pop()
            depth = len(stack)
            later.append(
                {
                    "op": "add",
                    "id": sid(f"a{len(later)}-{pid}"),
                    "kind": "rect",
                    "color": "smoke",
                    "x": xs[pid] - 5 + depth * 4,
                    "y": start - 10,
                    "w": 10.0,
                    "h": max(20.0, at - start + 20),
                }
            )

    for e in seq.events:
        k += 1
        if e.kind == "msg":
            text = e.text
            if seq.numbered:
                number += 1
                text = f"{number}. {text}" if text else f"{number}."
            look = {
                **({"dash": True} if e.dashed else {}),
                "arrows": e.arrows,
                **({"label": text[:120]} if text else {}),
            }
            xa, xb = xs[e.a], xs[e.b]
            if e.a == e.b:
                # A message to itself: out to the right, down a little and back.
                steps.append(
                    {
                        "op": "connect",
                        "from_point": {"x": xa, "y": y},
                        "to_point": {"x": xa + 48, "y": y},
                        "arrows": "none",
                        **({"label": text[:120]} if text else {}),
                    }
                )
                steps.append(
                    {
                        "op": "connect",
                        "from_point": {"x": xa + 48, "y": y},
                        "to_point": {"x": xa + 48, "y": y + 16},
                        "arrows": "none",
                    }
                )
                steps.append(
                    {
                        "op": "connect",
                        "from_point": {"x": xa + 48, "y": y + 16},
                        "to_point": {"x": xa + 6, "y": y + 16},
                        **({"dash": True} if e.dashed else {}),
                    }
                )
                hi_x = max(hi_x, xa + 48 + len(text) * LABEL_PX * 0.3)
                if e.act == "+":
                    act(e.b, True, y)
                elif e.act == "-":
                    act(e.a, False, y)
                y += ROW + 16
                continue
            # A line ends at the edge of an activation box rather than its middle.
            gap = 6 if open_acts.get(e.b) else 0
            tip = xb - gap if xb > xa else xb + gap
            steps.append(
                {
                    "op": "connect",
                    "from_point": {"x": xa, "y": y},
                    "to_point": {"x": tip, "y": y},
                    **look,
                }
            )
            if e.act == "+":
                act(e.b, True, y)
            elif e.act == "-":
                act(e.a, False, y)
            y += ROW
        elif e.kind in ("activate", "deactivate"):
            act(e.a, e.kind == "activate", y - ROW / 2)
        elif e.kind == "note":
            note = canvas_diagram.node("note", e.text)
            nw, nh = float(note["w"]), float(note["h"])
            xa, xb = xs[e.a], xs[e.b]
            if e.act == "right of":
                nx = xa + 16
            elif e.act == "left of":
                nx = xa - 16 - nw
            else:
                nw = max(nw, abs(xb - xa) + 48)
                nx = (xa + xb) / 2 - nw / 2
            later.append(
                {
                    "op": "add",
                    "id": sid(f"n{k}"),
                    "type": "note",
                    "text": e.text,
                    "x": nx,
                    "y": y - 8,
                    "w": nw,
                    "h": nh,
                }
            )
            lo_x, hi_x = min(lo_x, nx), max(hi_x, nx + nw)
            y += nh + 8
        elif e.kind == "block":
            blocks.append((y, e.text))
            y += 32
        elif e.kind == "split":
            splits.append((y, e.text))
            y += 32
        elif e.kind == "end" and blocks:
            top, label = blocks.pop()
            depth = len(blocks)
            frames.append(
                {
                    "op": "add",
                    "kind": "section",
                    "id": sid(f"b{len(frames)}"),
                    "x": lo_x - 16 + depth * 8,
                    "y": top - 8,
                    "w": hi_x - lo_x + 32 - depth * 16,
                    "h": y - top + 8,
                    "text": label,
                    "color": "white",
                    "_heading": {"titleInside": True, "smallTitle": True},
                }
            )
            for sy, stext in [sp for sp in splits if top < sp[0] < y]:
                later.append(
                    {
                        "op": "connect",
                        "from_point": {"x": lo_x - 8 + depth * 8, "y": sy},
                        "to_point": {"x": hi_x + 8 - depth * 8, "y": sy},
                        "arrows": "none",
                        "dash": True,
                        "faint": True,
                    }
                )
                later.append(text_step(sid(f"s{int(sy)}"), stext, lo_x + depth * 8, sy + 4))
            splits = [sp for sp in splits if not top < sp[0] < y]
            y += 16
    for pid in list(open_acts):
        while open_acts[pid]:
            act(pid, False, y - ROW / 2)
    bottom = y
    covers = [s for s in later if s.get("op") == "add"]
    for p in parts:
        # A lifeline runs behind its activations and any note over it.
        steps += vline(xs[p.id], head_h, bottom, covers, faint=True)
    # Frames go under everything; activations and notes over the lifelines.
    return fit([*frames, *steps, *later])
