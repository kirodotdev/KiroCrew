"""Diagram mode's own steps, and the cleanup every write to a diagram board gets.

Only a board in diagram mode (:func:`kiro_crew.surfaces.canvas_diagram.is_diagram_board`)
reaches this module; thinking and whiteboard boards keep their own behavior.

* ``auto_layout`` lays the board's connector graph out as layered layout
  (:mod:`kiro_crew.surfaces.canvas_autolayout`), and ``tidy`` straightens hand-placed
  blocks without reordering them (:mod:`kiro_crew.surfaces.canvas_compose`).
* A shape added with no position lands where it belongs: a node right of the drawing,
  a sticky or page in the row under it (:func:`default_spot`).
* After the steps, :func:`finish` runs the composition pass over what the write's hand
  steps touched: grid snap, level rows, gutters, frames fitted round their members.
  Shapes a layout step placed (:data:`LAID_OUT`) are already laid out and left be.

Shapes the surface's access rules protect are held still by all of it: they are
marked locked for the length of a pass, the same way a locked shape is.

What moved is collected under :data:`NOTES_KEY` on the document and taken off with
:func:`take_notes` before the board is saved.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from kiro_crew.surfaces import canvas_autolayout, canvas_compose, canvas_diagram

#: Where the notes of this call's layout passes wait until :func:`take_notes`.
NOTES_KEY = "_layout_notes"

#: The directions ``auto_layout`` takes.
DIRECTIONS = ("LR", "RL", "TB", "BT")

#: The steps whose own engine lays their shapes out; the cleanup pass leaves those shapes be.
LAID_OUT = frozenset(
    {"container", "pattern", "frame", "arrange", "mermaid", "auto_layout", "tidy", "mode"}
)

#: The bounds on a step's own spacing or gutter.
MIN_GAP, MAX_GAP = 16, 240

Box = tuple[float, float, float, float]


class StepError(ValueError):
    """A diagram step that cannot apply, with the reason the agent is told."""


def _box(n: dict[str, Any]) -> Box:
    return (
        float(n.get("x", 0)),
        float(n.get("y", 0)),
        float(n.get("width", 0)),
        float(n.get("height", 0)),
    )


def _note(doc: dict[str, Any], notes: list[str]) -> None:
    if notes:
        doc.setdefault(NOTES_KEY, []).extend(notes)


def take_notes(doc: dict[str, Any]) -> list[str]:
    """The notes this call's layout passes left on *doc*, removed from it."""
    notes = doc.pop(NOTES_KEY, None)
    return [str(n) for n in notes] if isinstance(notes, list) else []


@contextmanager
def held(doc: dict[str, Any], writable: Callable[[dict[str, Any]], bool]) -> Iterator[None]:
    """Mark every shape agents may not change as locked while the block runs."""
    marked: list[dict[str, Any]] = []
    for n in doc.get("nodes", []):
        if isinstance(n, dict) and n.get("locked") is not True and not writable(n):
            n["locked"] = True
            marked.append(n)
    try:
        yield
    finally:
        for n in marked:
            n.pop("locked", None)


def _ids(step: dict[str, Any], key: str = "ids") -> list[str] | None:
    ids = step.get(key)
    if ids is None:
        return None
    if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
        raise StepError(f"{key} must be a list of shape ids")
    return list(ids)


def _gap(step: dict[str, Any], key: str) -> int | None:
    value = step.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StepError(f"{key} must be a number")
    if not MIN_GAP <= value <= MAX_GAP:
        raise StepError(f"{key} must be between {MIN_GAP} and {MAX_GAP}")
    return int(value)


def run(
    op: str, step: dict[str, Any], doc: dict[str, Any], writable: Callable[[dict[str, Any]], bool]
) -> None:
    """Apply an ``auto_layout`` or ``tidy`` step to *doc* in place."""
    ids = _ids(step)
    if op == "auto_layout":
        direction = step.get("direction")
        if direction is not None and direction not in DIRECTIONS:
            raise StepError(f"direction must be one of {', '.join(DIRECTIONS)}, or left out")
        spacing = _gap(step, "spacing") or 48
        above = _ids(step, "above")
        with held(doc, writable):
            _note(doc, canvas_autolayout.auto_layout(doc, ids, direction, spacing, above))
    elif op == "tidy":
        with held(doc, writable):
            _note(doc, canvas_compose.tidy(doc, ids, _gap(step, "gap")))
    else:
        raise StepError(f"unknown diagram step {op!r}")


def default_spot(
    doc: dict[str, Any], step: dict[str, Any], size: tuple[float, float]
) -> dict[str, int]:
    """Where an ``add`` with no position goes on a diagram board, as ``x`` and ``y``.

    A sticky or a page joins the row of notes under the drawing; anything else goes
    right of the drawing, level with its top.
    """
    w, h = size
    kind = "page" if step.get("type") == "page" else str(step.get("kind", "sticky"))
    if kind in ("sticky", "page"):
        x, y = canvas_autolayout.annotation_spot(doc, w, h, kind)
    else:
        x, y = canvas_autolayout.free_spot(doc, w, h)
    return {"x": x, "y": y}


def boxes(doc: dict[str, Any]) -> dict[str, Box]:
    """Each shape's box by id, to tell which shapes a step placed."""
    return {
        str(n["id"]): _box(n)
        for n in doc.get("nodes", [])
        if isinstance(n, dict) and isinstance(n.get("id"), str)
    }


def track(
    by_hand: set[str],
    grown: dict[str, Box],
    op: str,
    before: dict[str, Box],
    doc: dict[str, Any],
) -> None:
    """Update *by_hand* with the shapes one step placed, given the boxes from before it.

    A layout step (:data:`LAID_OUT`) leaves its shapes where its own engine put them, so
    they leave the set; any other step's shapes join it, and a shape it made taller
    joins *grown* with its box from before. Only a diagram board is tracked.
    """
    if not canvas_diagram.is_diagram_board(doc):
        return
    now = boxes(doc)
    changed = {i for i, b in now.items() if before.get(i) != b}
    if op in LAID_OUT:
        by_hand -= changed
        return
    by_hand |= changed
    for i in changed:
        if i in before and now[i][3] > before[i][3]:
            grown.setdefault(i, before[i])


def finish(
    by_hand: set[str],
    grown: dict[str, Box],
    doc: dict[str, Any],
    made: list[str],
    writable: Callable[[dict[str, Any]], bool],
) -> None:
    """The composition pass over the shapes this write's hand steps added, moved or resized.

    First, what sits under a shape the write made taller moves down to make room
    (:func:`kiro_crew.surfaces.canvas_compose.push_below`).
    """
    present = {i for i in by_hand if i in boxes(doc)}
    if not present:
        return
    created = {i for i in made if i in present}
    with held(doc, writable):
        if grown:
            was = boxes(doc)
            _note(doc, canvas_compose.push_below(doc, grown))
            present |= {i for i, b in boxes(doc).items() if was.get(i) != b}
        _note(doc, canvas_compose.compose(doc, present, created))
