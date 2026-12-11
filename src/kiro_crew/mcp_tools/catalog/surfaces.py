"""Tool declarations of the ``surfaces`` domain of ``kirocrew-core``.

The handlers are in :mod:`kiro_crew.mcp_tools.surfaces`. This module imports none of
them (see the package docstring).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.surfaces import canvas_templates

_ANCHOR = {
    "type": "object",
    "description": (
        "The spot on the surface, in its target's own anchor format: section or shape "
        'ids on a canvas (e.g. {"section": "intro"}, or {"shape": "api"} for one box '
        "on a board in diagram mode), a heading or block on a doc. "
        "Use the anchors surface_state shows."
    ),
}


def schemas() -> list[dict[str, Any]]:
    """Descriptors for the surface tools."""
    return [
        {
            "name": "surface_state",
            "description": (
                "Read the surface this conversation conducts: its target artifact, which "
                "parts agents may not change, and the status shown on it. Works only in a "
                "surface's conductor conversation; anywhere else it answers that this "
                "conversation is not on a surface."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "surface_status_set",
            "description": (
                "Show where your work on one spot of your surface stands, drawn over that "
                "spot for the person. Replaces any status already on that spot. Set it "
                "when you start, change state as you go, and set done or failed when you "
                "finish. On a canvas in diagram (Work) mode, an anchor can name one box, "
                '{"shape": "<id>"}: the board rings it, and the label of the newest '
                "running status is shown beside its spot as what you are doing now, so "
                "set it again with a new label at each step. Acts only on the surface "
                "this conversation works on."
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
                "before changing the board, instead of artifact_get. It ends with the "
                "board's patterns: examples the person drew for you to follow. With "
                "pattern, returns that pattern in full: the container steps that draw it, "
                "or its shapes when it was drawn by hand. With ids, returns those shapes "
                "in full, with their text and positions. With template, returns a "
                "diagram-mode template: a whole example board as steps, to draw yours "
                "the same way."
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
                    "pattern": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "A pattern's name, to return it in full.",
                    },
                    "template": {
                        "type": "string",
                        "enum": sorted(canvas_templates.TEMPLATES),
                        "description": "A template's id, to return it in full.",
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
                        "maxItems": 200,
                        "description": (
                            'A board: {"op":"container","id":"page","arrange":"sequence",'
                            '"direction":"down","arrows":false,"children":['
                            '{"role":"title","text":"Q4 plan"},{"role":"subtitle","text":"Agreed Nov 25"},'
                            '{"role":"rule"},{"id":"areas","arrange":"grid","children":['
                            '{"heading":"Growth","badge":"1","note":"Ideas for Oct-Dec","children":['
                            '{"text":"Referral program","stamp":"👍"},"Black Friday deal"]},'
                            '{"heading":"Retention","badge":"2","children":["Save flow"]}]}]}. '
                            "arrange: grid (columns, column_titles, row_titles), sequence "
                            "(direction right|down, arrows), tree (direction down|right|radial; "
                            "one child, the root card, whose children are the branches), cluster. "
                            "A heading draws a header row (badge, note, pill: true or a colour); a "
                            "title draws a box (a section) instead. Children are cards (a string, or "
                            '{"id","text","color","kind","role","stamp","like","caption"}; like is a shape id '
                            "whose kind, size and look the card copies; caption is text or "
                            '{"text","like"} drawn close under the card; role title|subtitle|rule|'
                            "heading|note|badge|pill|callout|stamp) or containers, nested. "
                            "lines_like names a line whose look the container's lines copy. Leave "
                            "colours out: cards are pale by default. place: right-of|left-of|below|above|near "
                            "<id of a shape or container>, or free (the default). Child ids "
                            "default to the container id plus an index (retro-1). "
                            'Small edits: {"op":"add","id":"c1","text":"Idea","place":"near retro"} '
                            "(or x/y; place also takes under <id>, close under it; like copies a shape's "
                            "kind, size and look; kinds sticky, rect, ellipse, diamond, text, section; "
                            "role, size small|medium|large|xlarge|huge, bold; "
                            '"on":"<card id>" puts it on that card\'s corner, for a stamp); '
                            '{"op":"move","id":"c1","x":348,"y":48,"w":?,"h":?}; '
                            '{"op":"text","id":"c1","text":"New"}; '
                            '{"op":"style","id":"c1","color":"red","kind":"rect","size":"large","bold":true} '
                            "(any of them); "
                            '{"op":"delete","id":"c1"}; {"op":"connect","from":"c1","to":"c2"} '
                            "(like: a line id whose look it copies); "
                            '{"op":"unlink","id":"l1"}; {"op":"pattern","name":"standup",'
                            '"x":0,"y":600,"text":{"<shape id in the pattern>":"New"}} '
                            "places a copy of a drawn pattern at x, y (or at place). Diagram mode: "
                            '{"op":"add","type":"service","text":"API","id":"api"} (no position); '
                            '{"op":"add","type":"page","text":"## Facts\\n- one","id":"facts"} '
                            "(a markdown page, sized to its text; optional w); "
                            '{"op":"frame","id":"core","label":"Core","subtitle":"What it holds",'
                            '"rows":[["api"],["db"]]} (members can be frames; align left, row_gap); '
                            "roles eyebrow, number, caption for a stat; "
                            '{"op":"arrange","rows":[["web","core"]],"above":["title"]} '
                            "(beside and below also take ids); connect takes dash true; "
                            "On a board in diagram mode only: "
                            '{"op":"auto_layout"} lays the lines\' graph out in layers '
                            '("direction" LR, RL, TB or BT; "ids" for part of the board; '
                            '"above" for texts stacked over it in order; '
                            '"spacing"); {"op":"tidy"} straightens hand-placed blocks into '
                            'rows with even gaps ("ids", "gap"); a diagram-mode board also '
                            "tidies what each write touched and fits every frame round its "
                            "members by itself. There, add also takes role number, display, "
                            "title, heading, subheading, lead, body, caption or eyebrow, and "
                            '"badge" (dark or a colour) for a plate behind a text; connect '
                            'takes "weight" (thin, medium, thick) and "dotted". '
                            '{"op":"mode","mode":"thinking"}, "diagram" or "whiteboard"; '
                            '{"op":"embed","artifact":"<slug>"} or {"op":"embed","dashboard":"<bot>"} '
                            "shows an artifact or a Bot's Dashboard live on the board; "
                            '{"op":"mermaid","id":"fig1","label":...,"source":"sequenceDiagram ..."} '
                            "draws a sequence, gantt, event model or branching flowchart; draw a "
                            "chain or a small system from nodes instead. "
                            "Colours: black, dark, red, orange, yellow, "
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
