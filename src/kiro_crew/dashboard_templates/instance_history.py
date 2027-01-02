"""The page history fold's pure steps: its empty state, one row, and one step.

A sibling of :mod:`kiro_crew.dashboard_templates.instance`, which owns the store, the
savepoint and the crew-log repair path and calls these from them; kept out of the store
module for its size alone. It imports nothing from the store, so the store's own numbers
(the schema, the row cap) arrive as arguments.
"""

from __future__ import annotations

from typing import Any, Mapping

from kiro_crew.crew_log.entry_types import DASHBOARD_INSTANCE_ACTIONS

__all__ = ["row", "start", "step"]


def start(schema: int) -> dict[str, Any]:
    """The fold's empty state: the retained rows, and how far each unit was folded."""
    return {"schema": schema, "rows": [], "seen": {}}


def row(data: Mapping[str, Any]) -> dict[str, Any]:
    """One entry's contribution, clamped on the way in.

    Clamped HERE as well as at the writer: these bytes come off a file this process
    does not control, so a planted or damaged line is exactly the input the writer's
    own rule never saw.
    """
    action = str(data.get("action") or "")
    return {
        "instance_version": int(data.get("instance_version") or 0),
        "action": action if action in DASHBOARD_INSTANCE_ACTIONS else "",
        "template_id": str(data.get("template_id") or "")[:64],
        "template_version": int(data.get("template_version") or 0),
        "from_version": int(data.get("from_version") or 0),
        "fields": int(data.get("fields") or 0),
        "html_bytes": int(data.get("html_bytes") or 0),
        "at_ms": int(data.get("at_ms") or 0),
    }


def step(state: dict[str, Any], data: Mapping[str, Any], keep: int) -> None:
    """Fold ONE entry in. Keeps the newest *keep* rows, newest last."""
    rows = state["rows"]
    rows.append(row(data))
    if len(rows) > keep:
        del rows[: len(rows) - keep]
