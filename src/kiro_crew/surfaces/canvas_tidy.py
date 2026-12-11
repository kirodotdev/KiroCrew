"""What the open page measured on a diagram board after the agent's write, and its fixes.

The server can only estimate how a board is drawn: text is measured with approximate
font metrics, and a diagram board's lines are routed by the page. So after the board's
agent writes, the open page measures what it really drew and reports it here:

* fixes it can make itself (:func:`clean_report`): a shape whose text does not fit
  grown to fit, and a shape or frame that sits over another moved clear of it.
  They are applied as one more step of the agent's, under the surface's access rules,
  and the frames round them refit and what they run into is pushed clear
  (:func:`apply_fixes`);
* what is still wrong (:data:`GLITCHES`), worst first.

Both wait for the agent's next canvas call (:func:`record` and :func:`take`), which
tells it what was put right and what to fix. Nothing here trusts the page beyond what
a person may already do on their own board: a fix only grows a shape or moves it
clear of another, under the same access rules as any write.
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

#: What the page may report, worst first, with what the agent is told to do about it.
GLITCHES: dict[str, str] = {
    "text-collision": "words are drawn over another shape: move one of them clear",
    "overset": "its text does not fit: make it bigger or say less",
    "frames-overlap": "two frames overlap: arrange them in separate cells",
    "overlap": "two shapes overlap: move one of them clear",
    "line-through": "a line runs through it: move it out of the line's way",
    "title-collision": "a shape covers this frame's title: move the shape down or out",
    "label-crowded": "a line's label covers something: shorten the label or open the gap",
    "lines-merge": "two lines run on one track: move one end so they part",
    "split-word": "a word breaks across two lines: widen it or use a shorter word",
    "truncated": "this frame's title is cut short: shorten it or widen the frame's rows",
    "runt": "its last line is one short word: reword it or widen it a little",
}

#: The most fixes and findings one report carries.
MAX_FIXES = 50
MAX_GLITCHES = 40
#: How many findings the agent is told about, worst first.
TOLD = 12
#: The largest height a fix may grow a shape to.
MAX_HEIGHT = 4000
#: How long a report waits for the agent's next call, in seconds.
KEEP_FOR = 30 * 60
#: How many boards' reports are kept at once.
MAX_BOARDS = 200


class ReportError(ValueError):
    """A report this route does not take, with why."""


def _ident(v: Any) -> str:
    if not isinstance(v, str) or not v or len(v) > 64:
        raise ReportError("each id is a shape id")
    return v


def clean_report(body: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """The fixes and findings of a page's report, checked and bounded.

    A fix is ``{"id": <shape>, "h": <height>}``, grow that shape to that height, or
    ``{"id": <shape>, "clear": <shape>}``, move the first clear of the second. A finding
    is ``{"kind": <one of GLITCHES>, "id": <shape or line>, "text": <what>}``.
    """
    fixes_in = body.get("fixes") or []
    glitches_in = body.get("glitches") or []
    if not isinstance(fixes_in, list) or len(fixes_in) > MAX_FIXES:
        raise ReportError(f"fixes is a list of at most {MAX_FIXES}")
    if not isinstance(glitches_in, list) or len(glitches_in) > MAX_GLITCHES:
        raise ReportError(f"glitches is a list of at most {MAX_GLITCHES}")
    fixes: list[dict[str, Any]] = []
    for f in fixes_in:
        if isinstance(f, dict) and set(f) == {"id", "clear"}:
            fixes.append({"id": _ident(f.get("id")), "clear": _ident(f.get("clear"))})
            continue
        if not isinstance(f, dict) or set(f) - {"id", "h"}:
            raise ReportError("a fix is {id, h} or {id, clear}")
        h = f.get("h")
        if isinstance(h, bool) or not isinstance(h, int) or not 16 <= h <= MAX_HEIGHT:
            raise ReportError(f"a fix's h is a whole number from 16 to {MAX_HEIGHT}")
        fixes.append({"id": _ident(f.get("id")), "h": h})
    glitches: list[dict[str, str]] = []
    for g in glitches_in:
        if not isinstance(g, dict) or g.get("kind") not in GLITCHES:
            raise ReportError(f"a finding's kind is one of {', '.join(GLITCHES)}")
        text = g.get("text", "")
        if not isinstance(text, str) or len(text) > 200:
            raise ReportError("a finding's text is at most 200 characters")
        glitches.append({"kind": str(g["kind"]), "id": _ident(g.get("id")), "text": text})
    order = list(GLITCHES)
    glitches.sort(key=lambda g: order.index(g["kind"]))
    return fixes, glitches


#: What each kind of problem weighs, the page's and the server review's alike, worst
#: highest; a kind not named weighs 1.
WEIGHTS: dict[str, int] = {
    "text-collision": 10,
    "frames-overlap": 9,
    "overset": 8,
    "node-fit": 8,
    "page-fit": 8,
    "overlap": 8,
    "escaped": 5,
    "line-through": 4,
    "title-collision": 4,
    "label-crowded": 3,
    "straddle": 3,
    "trespass": 3,
    "lines-merge": 2,
    "split-word": 2,
    "board-shape": 2,
}
#: How many fixes are tried one by one when the whole batch does not help.
SINGLES = 6


def _score(doc: dict[str, Any], glitches: list[dict[str, str]], done: list[dict[str, Any]]) -> int:
    """How wrong *doc* is: the server review's findings on it, and the page's findings
    that none of the fixes *done* answers, each by its weight."""
    from kiro_crew.surfaces import canvas_review

    answered = {i for f in done for i in (f["id"], f.get("clear")) if i}
    page = sum(WEIGHTS.get(g["kind"], 1) for g in glitches if g["id"] not in answered)
    return page + sum(WEIGHTS.get(f.kind, 1) for f in canvas_review.findings(doc))


def apply_fixes(
    doc: dict[str, Any],
    fixes: list[dict[str, Any]],
    access_default: str = "allow",
    access_rules: list[dict[str, Any]] | None = None,
    keep_still: frozenset[str] = frozenset(),
    glitches: list[dict[str, str]] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """*doc* with the fixes that make it better applied, and what was done, as notes.

    The fixes are tried together first, and kept only if the board then scores lower
    (:func:`_score`: the server review's findings and the page's *glitches* a fix does
    not answer, by :data:`WEIGHTS`). Otherwise up to :data:`SINGLES` of them are tried
    one at a time and the one that lowers the score most is kept; when none does,
    nothing changes. So a fix never leaves the board worse than it found it.
    """
    found = glitches or []
    before = _score(doc, found, [])
    out, notes, done = _apply_all(doc, fixes, access_default, access_rules, keep_still)
    if done and _score(out, found, done) < before:
        return out, notes
    best: tuple[int, dict[str, Any], list[str]] | None = None
    for f in fixes[:SINGLES]:
        one, said, did = _apply_all(doc, [f], access_default, access_rules, keep_still)
        if not did:
            continue
        score = _score(one, found, did)
        if score < before and (best is None or score < best[0]):
            best = (score, one, said)
    return (best[1], best[2]) if best else (doc, [])


def _apply_all(
    doc: dict[str, Any],
    fixes: list[dict[str, Any]],
    access_default: str,
    access_rules: list[dict[str, Any]] | None,
    keep_still: frozenset[str],
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """*doc* with every fix it takes applied, what was done, and the fixes that applied.

    *keep_still* names shapes the person placed lately: no fix moves them.

    Growths go through the step engine with the surface's access rules, so a protected
    shape is never grown: a batch the engine refuses is tried one fix at a time, and a
    fix it still refuses is left out. A grown shape that now runs into another is
    pushed clear, and the frames round it refit. Then each collision is cleared
    (:func:`kiro_crew.surfaces.canvas_compose.clear_collision`), with the shapes agents
    may not change held still.
    """
    from kiro_crew.surfaces import canvas_compose, canvas_ops_diagram, canvas_settle

    out, notes, done = _grow(
        doc, [f for f in fixes if "h" in f], access_default, access_rules, keep_still
    )
    clears = [f for f in fixes if "clear" in f]
    if clears:
        if out is doc:
            out = copy.deepcopy(doc)
        may = writable_on(out, access_default, access_rules)

        def writable(n: dict[str, Any]) -> bool:
            return may(n) and n.get("id") not in keep_still

        moved: set[str] = set()
        with canvas_ops_diagram.held(out, writable):
            for f in clears:
                was = canvas_ops_diagram.boxes(out)
                did = canvas_compose.clear_collision(out, f["id"], f["clear"])
                if did:
                    done.append(f)
                    notes.append(f"moved {f['id']!r} clear of {f['clear']!r}, which it covered")
                    notes += did
                    moved |= {
                        i for i, b in canvas_ops_diagram.boxes(out).items() if was.get(i) != b
                    }
            if moved:
                notes += canvas_settle.settle(out, moved)
    return (out, notes, done) if notes else (doc, [], [])


def _grow(
    doc: dict[str, Any],
    fixes: list[dict[str, Any]],
    access_default: str,
    access_rules: list[dict[str, Any]] | None,
    keep_still: frozenset[str],
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """*doc* with the growths applied through the step engine, what was done, and the
    fixes that applied."""
    from kiro_crew.surfaces import canvas_ops, canvas_ops_diagram, canvas_settle

    def run(base: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any] | None:
        try:
            out, _ = canvas_ops.apply(
                base,
                steps,
                access_default=access_default,
                access_rules=access_rules or [],
                keep_still=keep_still,
            )
        except canvas_ops.CanvasOpError:
            return None
        return out

    heights = {
        str(n.get("id")): n.get("height") for n in doc.get("nodes", []) if isinstance(n, dict)
    }
    wanted = [
        {"op": "move", "id": f["id"], "h": f["h"]}
        for f in fixes
        if f["id"] in heights and f["h"] > (heights[f["id"]] or 0)
    ]
    if not wanted:
        return doc, [], []
    out = run(doc, wanted)
    done = wanted
    if out is None:
        out, done = doc, []
        for f in wanted:
            one = run(out, [f])
            if one is not None:
                out, done = one, [*done, f]
    if not done:
        return doc, [], []
    notes = [f"grew {f['id']!r} to {f['h']} tall so its text fits" for f in done]
    notes += canvas_ops_diagram.take_notes(out)
    may = writable_on(out, access_default, access_rules)
    with canvas_ops_diagram.held(out, lambda n: may(n) and n.get("id") not in keep_still):
        notes += canvas_settle.settle(out, {f["id"] for f in done})
    return out, notes, [{"id": f["id"], "h": f["h"]} for f in done]


def writable_on(
    doc: dict[str, Any],
    access_default: str = "allow",
    access_rules: list[dict[str, Any]] | None = None,
) -> Callable[[dict[str, Any]], bool]:
    """Whether agents may change a shape of *doc*, as the step engine judges it."""
    from kiro_crew.surfaces import canvas_ops, canvas_patterns

    nodes = [n for n in doc.get("nodes", []) if isinstance(n, dict)]
    access = canvas_ops._Access(
        access_default,
        access_rules or [],
        frozenset(str(s.get("id")) for s in canvas_patterns.sections(nodes)),
    )
    return lambda n: access.writable(canvas_ops._box(n), n.get("id"), nodes)


@dataclass
class Report:
    """What the page found on one version of a board, and what was put right."""

    version: int
    fixed: list[str]
    glitches: list[dict[str, str]]
    at: float = field(default_factory=time.monotonic)


_lock = threading.Lock()
_reports: dict[str, Report] = {}


def record(slug: str, report: Report) -> None:
    """Keep *report* for the board's agent's next call, replacing an older one."""
    with _lock:
        _reports.pop(slug, None)
        _reports[slug] = report
        while len(_reports) > MAX_BOARDS:
            _reports.pop(next(iter(_reports)))


def take(slug: str) -> Report | None:
    """The board's report, removed, unless it is older than :data:`KEEP_FOR`."""
    with _lock:
        got = _reports.pop(slug, None)
    if got is None or time.monotonic() - got.at > KEEP_FOR:
        return None
    return got


def told(report: Report) -> list[str]:
    """The findings in words for the agent, worst first, at most :data:`TOLD`."""
    lines = [
        f"{g['id']!r}: {g['text'] + '; ' if g['text'] else ''}{GLITCHES[g['kind']]}"
        for g in report.glitches[:TOLD]
    ]
    if len(report.glitches) > TOLD:
        lines.append(f"{len(report.glitches) - TOLD} more of the same kinds")
    return lines


def in_words(measured: dict[str, Any]) -> str:
    """The page's measure in words for the agent, as lines that follow a reply."""
    fixed = [str(w) for w in measured.get("fixed") or []]
    still = [str(w) for w in measured.get("still") or []]
    out = "\nMeasured on the person's screen after your previous write:"
    if fixed:
        out += "\nPut right on the board; leave these as they are:\n"
        out += "\n".join(f"- {w}" for w in fixed)
    if still:
        out += "\nStill wrong as drawn, unless a later write changed it:\n"
        out += "\n".join(f"- {w}" for w in still)
    return out
