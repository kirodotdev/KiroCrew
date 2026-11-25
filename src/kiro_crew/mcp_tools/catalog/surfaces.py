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
            "name": "canvas_summary",
            "description": (
                "Read the canvas this conversation's surface works on as a short summary: "
                "its containers (each with its arrangement and whether it still fits its "
                "layout or a person has edited it), their cards in order with ids, text "
                "and colour, loose shapes, lines, and where things sit in words. Read it "
                "before changing the board, instead of artifact_get. With ids, returns "
                "those shapes in full, with their text and positions."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 50,
                        "description": "Shapes to return in full instead of the summary.",
                    },
                },
            },
        },
        {
            "name": "canvas_apply",
            "description": (
                "Change the canvas this conversation's surface works on. Describe new "
                "content with container steps and the gateway lays it out: you say what "
                "goes where, never coordinates. Use add, move, text, style, delete, connect "
                "and unlink for small edits by id. Send the whole change in one call, in a "
                "natural order. It applies whole or not at all, and the person sees it "
                "play on the board. Shapes in a protected section cannot be changed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "maxItems": 60,
                        "description": (
                            'A container: {"op":"container","id":"retro","arrange":"grid",'
                            '"title":"Retro","place":"right-of center","children":['
                            '{"title":"Went well","color":"mint","children":["Shipped search"]},'
                            '{"title":"To improve","color":"rose","children":["Late reviews"]}]}. '
                            "arrange: grid (columns, column_titles, row_titles), sequence "
                            "(direction right|down, arrows), tree (direction down|right|radial; "
                            "one child, the root card, whose children are the branches), cluster. "
                            "A title draws it as a section; children are cards (a string, or "
                            '{"id","text","color","kind"}) or containers, nested. card_color '
                            "sets its cards' default colour. place: right-of|left-of|below|above|near "
                            "<id of a shape or container>, or free (the default). Child ids "
                            "default to the container id plus an index (retro-1). "
                            'Small edits: {"op":"add","id":"c1","text":"Idea","place":"near retro"} '
                            "(or x/y; kinds sticky, rect, ellipse, diamond, text, section); "
                            '{"op":"move","id":"c1","x":348,"y":48,"w":?,"h":?}; '
                            '{"op":"text","id":"c1","text":"New"}; {"op":"style","id":"c1","color":"red"}; '
                            '{"op":"delete","id":"c1"}; {"op":"connect","from":"c1","to":"c2"}; '
                            '{"op":"unlink","id":"l1"}. Colours: black, dark, red, orange, yellow, '
                            "green, teal, blue, violet, magenta, white, silver, smoke, rose, peach, "
                            "cream, mint, ice, sky, lavender, blush."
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
