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
            "name": "canvas_apply",
            "description": (
                "Change the canvas this conversation's surface works on with a list of "
                "steps that says only what changes, instead of rewriting the whole canvas. "
                "Send the whole change in one call, in a natural order; only a change of "
                "more than 60 steps needs another call. The call applies whole or not at "
                "all, and the person sees it play on the board. Give new shapes short ids "
                "of your own so later steps can name them. "
                "Coordinates are canvas units, x right, y down, x/y the top-left corner. "
                "Shapes inside a protected section cannot be changed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "maxItems": 60,
                        "description": (
                            'Each step is an object with an "op": '
                            '{"op":"add","id":"todo","kind":"section","x":0,"y":0,"w":300,"h":600,"text":"To do"}; '
                            '{"op":"add","id":"c1","kind":"sticky","x":24,"y":48,"text":"Write copy","color":"yellow"} '
                            "(kinds: sticky, rect, ellipse, diamond, text, section; w/h optional); "
                            '{"op":"move","id":"c1","x":348,"y":48}; '
                            '{"op":"text","id":"c1","text":"New text"} (a section\'s title too); '
                            '{"op":"style","id":"c1","color":"red"}; '
                            '{"op":"delete","id":"c1"}; '
                            '{"op":"connect","id":"l1","from":"c1","to":"c2"}; '
                            '{"op":"unlink","id":"l1"}. Colours: black, dark, red, orange, '
                            "yellow, green, teal, blue, violet, magenta, white, silver, smoke, "
                            "rose, peach, cream, mint, ice, sky, lavender, blush."
                        ),
                        "items": {"type": "object"},
                    },
                },
                "required": ["steps"],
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
