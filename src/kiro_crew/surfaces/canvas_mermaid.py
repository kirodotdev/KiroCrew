"""A figure written as a Mermaid flowchart, read into the board's own pieces.

An agent may write a Diagram-mode figure as Mermaid instead of node and line steps.
:func:`parse` reads the flowchart subset of the syntax into nodes, lines and
subgraphs; canvas_ops draws them as typed nodes, lines and frames, laid out by
:mod:`kiro_crew.surfaces.canvas_layered`. Nothing of Mermaid stays on the board:
the figure is ordinary shapes a person edits as any other.

Read: ``flowchart``/``graph`` with a direction; node shapes (``[]``, ``()``,
``([])``, ``[[]]``, ``[()]``, ``(())``, ``{}``, ``{{}}``, ``>]``, ``[//]``);
chains and ``&`` groups of links (``-->``, ``---``, ``-.->``, ``==>`` and the rest,
with ``|label|`` or ``-- label -->`` text); ``subgraph`` ... ``end``; ``:::class``
and ``class a,b name``, where a class named after a node type gives that type.
Ignored: ``classDef``, ``style``, ``linkStyle``, ``click``, ``direction`` and ``%%``
comments. Anything else is refused with the line it is on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: The most nodes one figure may have, so a figure stays a figure.
MAX_NODES = 60

#: A node shape's brackets, longest first, and the node type each gives.
SHAPES: tuple[tuple[str, str, str], ...] = (
    ("(((", ")))", "end"),
    ("([", "])", "step"),
    ("[[", "]]", "step"),
    ("[(", ")]", "database"),
    ("((", "))", "start"),
    ("{{", "}}", "step"),
    ("[/", "/]", "step"),
    ("[\\", "\\]", "step"),
    ("[/", "\\]", "step"),
    ("[\\", "/]", "step"),
    ("(", ")", "step"),
    ("[", "]", "step"),
    ("{", "}", "decision"),
    (">", "]", "step"),
)

_DIRECTIONS = {"LR": "LR", "RL": "RL", "TB": "TB", "TD": "TB", "BT": "BT"}
_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_CLASS = re.compile(r":::([A-Za-z0-9_-]+)")
#: A link with its text between the dashes: ``-- yes -->``, ``-. maybe .->``, ``== go ==>``.
_TEXT_LINK = re.compile(
    r"\s*<?(?P<open>--|==|-\.)\s+(?P<text>[^\n]*?)\s+(?P<body>-{2,}|={2,}|\.-+)(?P<head>[>ox]?)\s*"
)
#: A plain link, with optional ``|text|`` after it.
_LINK = re.compile(
    r"\s*<?(?P<body>-{2,}|={2,}|-\.+-)(?P<head>[>ox]?)\s*(?:\|(?P<text>[^|]*)\|)?\s*"
)


class MermaidError(ValueError):
    """Mermaid source that cannot be read, and why."""


@dataclass
class Node:
    id: str
    text: str
    type: str = "step"
    #: The subgraph it was first named in, or None.
    group: str | None = None


@dataclass
class Line:
    source: str
    target: str
    dashed: bool = False
    text: str = ""


@dataclass
class Group:
    id: str
    label: str
    parent: str | None = None


@dataclass
class Flow:
    direction: str = "TB"
    nodes: dict[str, Node] = field(default_factory=dict)
    lines: list[Line] = field(default_factory=list)
    groups: dict[str, Group] = field(default_factory=dict)


def _text(raw: str) -> str:
    t = raw.strip()
    if len(t) >= 2 and t[0] == t[-1] == '"':
        t = t[1:-1]
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.IGNORECASE)
    t = re.sub(r"</?[a-zA-Z][^>]*>", "", t)
    return t.replace("&quot;", '"').replace("&amp;", "&").strip()


class _Reader:
    def __init__(self, flow: Flow, node_types: frozenset[str]) -> None:
        self.flow = flow
        self.types = node_types
        self.groups: list[str] = []

    def node(self, s: str, at: int, line_no: int) -> tuple[str, int]:
        """Read one node reference at *at*; its id and where reading carries on."""
        m = _ID.match(s, at)
        if m is None:
            raise MermaidError(f"line {line_no}: expected a node at {s[at:at + 20]!r}")
        nid, at = m.group(0), m.end()
        text: str | None = None
        kind: str | None = None
        for open_, close, shape in SHAPES:
            if s.startswith(open_, at):
                start = at + len(open_)
                if s.startswith('"', start):
                    q = s.find('"', start + 1)
                    end = s.find(close, q + 1) if q >= 0 else -1
                else:
                    end = s.find(close, start)
                if end < 0:
                    raise MermaidError(f"line {line_no}: node {nid!r} has no closing {close!r}")
                text, kind, at = _text(s[start:end]), shape, end + len(close)
                break
        cm = _CLASS.match(s, at)
        cls = None
        if cm is not None:
            cls, at = cm.group(1), cm.end()
        n = self.flow.nodes.get(nid)
        if n is None:
            if len(self.flow.nodes) >= MAX_NODES:
                raise MermaidError(f"a figure has at most {MAX_NODES} nodes")
            n = self.flow.nodes[nid] = Node(
                nid, nid, group=self.groups[-1] if self.groups else None
            )
        if n.group is None and self.groups:
            # A node named inside a subgraph belongs to it, as in Mermaid.
            n.group = self.groups[-1]
        if text is not None:
            n.text = text or nid
        if kind is not None and n.type == "step":
            n.type = kind
        if cls in self.types:
            n.type = cls
        return nid, at

    def group(self, s: str, at: int, line_no: int) -> tuple[list[str], int]:
        ids = []
        while True:
            nid, at = self.node(s, at, line_no)
            ids.append(nid)
            m = re.compile(r"\s*&\s*").match(s, at)
            if m is None:
                return ids, at
            at = m.end()

    def statement(self, s: str, line_no: int) -> None:
        left, at = self.group(s, 0, line_no)
        while at < len(s):
            m = _TEXT_LINK.match(s, at) or _LINK.match(s, at)
            if m is None:
                raise MermaidError(f"line {line_no}: cannot read {s[at:at + 30]!r}")
            body = m.group("body") + (m.groupdict().get("open") or "")
            dashed = "." in body
            text = _text(m.group("text") or "")
            right, at = self.group(s, m.end(), line_no)
            for a in left:
                for b in right:
                    self.flow.lines.append(Line(a, b, dashed, text))
            left = right


def parse(source: str, node_types: frozenset[str]) -> Flow:
    """The flowchart in *source*. *node_types* are the board's node types, which a
    class of the same name gives a node."""
    if not isinstance(source, str) or not source.strip():
        raise MermaidError("source is the text of a Mermaid flowchart")
    flow = Flow()
    reader = _Reader(flow, node_types)
    lines = [ln for raw in source.split("\n") for ln in raw.split(";")]
    seen_header = False
    for k, raw in enumerate(lines, 1):
        s = raw.split("%%", 1)[0].strip()
        if not s:
            continue
        word = s.split()[0]
        if not seen_header:
            if word not in ("flowchart", "graph"):
                raise MermaidError(
                    "only flowcharts are drawn: start with 'flowchart LR' or 'flowchart TB'"
                )
            parts = s.split()
            if len(parts) > 1:
                d = _DIRECTIONS.get(parts[1].upper())
                if d is None:
                    raise MermaidError(f"line {k}: direction is LR, RL, TB, TD or BT")
                flow.direction = d
            seen_header = True
            continue
        if word in ("classDef", "style", "linkStyle", "click", "direction"):
            continue
        if word == "class":
            parts = s.split()
            if len(parts) >= 3 and parts[-1] in node_types:
                for nid in " ".join(parts[1:-1]).replace(" ", "").split(","):
                    if nid in flow.nodes:
                        flow.nodes[nid].type = parts[-1]
            continue
        if word == "subgraph":
            rest = s[len("subgraph") :].strip()
            m = re.match(r"^([A-Za-z0-9_-]+)\s*\[(.*)\]\s*$", rest)
            if m is not None:
                gid, label = m.group(1), _text(m.group(2))
            elif rest.startswith('"'):
                label = _text(rest)
                gid = (
                    re.sub(r"[^A-Za-z0-9_-]+", "-", label).strip("-")[:30] or f"g{len(flow.groups)}"
                )
            else:
                gid = rest.split()[0] if rest else f"g{len(flow.groups)}"
                label = _text(rest[len(gid) :]) or gid
            if gid in flow.groups:
                raise MermaidError(f"line {k}: subgraph {gid!r} is named twice")
            flow.groups[gid] = Group(gid, label, reader.groups[-1] if reader.groups else None)
            reader.groups.append(gid)
            continue
        if word == "end" and s == "end":
            if not reader.groups:
                raise MermaidError(f"line {k}: 'end' with no subgraph open")
            reader.groups.pop()
            continue
        reader.statement(s, k)
    if not seen_header:
        raise MermaidError("source is the text of a Mermaid flowchart")
    if reader.groups:
        raise MermaidError(f"subgraph {reader.groups[-1]!r} has no 'end'")
    # A line to a subgraph's id runs to the subgraph's frame, not to a node of that name.
    for gid in flow.groups:
        flow.nodes.pop(gid, None)
    if not flow.nodes:
        raise MermaidError("the flowchart has no nodes")
    return flow
