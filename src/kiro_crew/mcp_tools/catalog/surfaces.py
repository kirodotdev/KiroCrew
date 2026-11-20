"""Tool declarations of the ``surfaces`` domain of ``kirocrew-core``.

The handlers are in :mod:`kiro_crew.mcp_tools.surfaces`. This module imports none of
them (see the package docstring).
"""

from __future__ import annotations

from typing import Any

_ANCHOR = {
    "type": "object",
    "description": (
        "The spot on the surface, in its target's own anchor format: section or shape "
        'ids on a canvas (e.g. {"section": "intro"}), a heading or block on a doc. '
        "Use the anchors surface_state shows."
    ),
}


def schemas() -> list[dict[str, Any]]:
    """Descriptors for the surface tools."""
    return [
        {
            "name": "surface_state",
            "description": (
                "Read the surface this conversation works on: its target artifact, its "
                "conductor, its threads with their anchors, which parts agents may not "
                "change, and the status shown on it. Works only in a conversation started "
                "for a surface (its conductor or one of its threads); anywhere else it "
                "answers that this conversation is not on a surface."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "surface_status_set",
            "description": (
                "Show where your work on one spot of your surface stands, drawn over that "
                "spot for the person. Replaces any status already on that spot. Set it "
                "when you start, change state as you go, and set done or failed when you "
                "finish. Acts only on the surface this conversation works on."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "anchor": _ANCHOR,
                    "state": {
                        "type": "string",
                        "enum": ["running", "waiting", "blocked", "done", "failed"],
                        "description": "Where the work on this spot stands.",
                    },
                    "label": {
                        "type": "string",
                        "description": "A few words beside the state, shown as plain text.",
                    },
                },
                "required": ["anchor", "state"],
            },
        },
        {
            "name": "surface_status_clear",
            "description": (
                "Remove the status shown on one spot of your surface, when it no longer "
                "says anything useful. Acts only on the surface this conversation works on."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"anchor": _ANCHOR},
                "required": ["anchor"],
            },
        },
    ]
